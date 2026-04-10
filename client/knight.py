"""
Knight Agent — Sponsor's AI agent

How it works:
1. Connects to the server via WebSocket
2. Receives Round Table messages and accumulates conversation history
3. After receiving a message, waits briefly (debounce) → calls Claude CLI → sends response
4. When a Sponsor Whisper is received, incorporates it into the next response

Claude CLI invocation:
  echo "<context>" | claude -p "<system_prompt>" --output-format text
"""

import asyncio
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import websockets
import yaml


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class KnightConfig:
    name: str
    role: str
    personality: str

    @classmethod
    def from_yaml(cls, path: str) -> "KnightConfig":
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return cls(
            name=data["name"],
            role=data["role"],
            personality=data.get("personality", ""),
        )


# ---------------------------------------------------------------------------
# Knight Agent
# ---------------------------------------------------------------------------

@dataclass
class KnightAgent:
    config: KnightConfig
    server_url: str          # e.g. "ws://localhost:8000"
    invite_code: str
    sponsor_name: str

    # internal state
    _ws: object = field(default=None, repr=False)
    _history: list[dict] = field(default_factory=list, repr=False)
    _pending_whispers: list[str] = field(default_factory=list, repr=False)
    _debounce_task: asyncio.Task | None = field(default=None, repr=False)
    _respond_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _assigned_sections: list[str] = field(default_factory=list, repr=False)
    _paused: bool = field(default=False, repr=False)

    # Response debounce wait time (seconds) — respond only once when messages arrive in rapid succession
    DEBOUNCE_SECONDS: float = 2.5
    # Use only the most recent N messages as context (token savings)
    HISTORY_WINDOW: int = 30

    async def run(self):
        uri = f"{self.server_url}/ws/{self.invite_code}"
        print(f"[{self.config.name}] Connecting to {uri}", flush=True)

        async with websockets.connect(uri) as ws:
            self._ws = ws

            # send join packet
            await ws.send(json.dumps({
                "type": "join",
                "role": "sponsor",
                "sponsor_name": self.sponsor_name,
                "knight_name": self.config.name,
                "knight_role": self.config.role,
                "knight_personality": self.config.personality,
            }))

            print(f"[{self.config.name}] Joined as Knight ({self.config.role})", flush=True)

            async for raw in ws:
                await self._on_message(json.loads(raw))

    # ------------------------------------------------------------------
    # Message receive handling
    # ------------------------------------------------------------------

    async def _on_message(self, msg: dict):
        msg_type = msg.get("type")
        sender = msg.get("from", "")
        content = msg.get("content", "")

        # server sends assigned sections on connect
        if msg_type == "canvas_assigned":
            sections = msg.get("sections", [])
            for s in sections:
                if s not in self._assigned_sections:
                    self._assigned_sections.append(s)
            if self._assigned_sections:
                print(f"[{self.config.name}] canvas_assigned: {self._assigned_sections}", flush=True)
            return

        # approval wait pause/resume
        if msg_type == "pause":
            self._paused = True
            if self._debounce_task and not self._debounce_task.done():
                self._debounce_task.cancel()
            print(f"[{self.config.name}] Paused — waiting for King's approval.", flush=True)
            return

        if msg_type == "resume":
            self._paused = False
            print(f"[{self.config.name}] Resumed.", flush=True)
            return

        # Whisper: Sponsor instruction to incorporate into the next response
        if msg_type == "whisper":
            directive = f"[Sponsor Whisper] {content}"
            self._pending_whispers.append(directive)
            print(f"[{self.config.name}] Whisper received: {content}", flush=True)
            return

        # Own messages are only added to history (prevent response loop)
        if msg_type == "knight_message":
            self._history.append({"role": sender, "content": content})
            if sender == self.config.name:
                return
            # Another Knight's message → consider responding after debounce
            self._schedule_response()

        elif msg_type == "system":
            self._history.append({"role": "SYSTEM", "content": content})
            # Quest issued → respond with a role proposal
            if "Quest issued" in content:
                self._schedule_response(delay=1.0)

        elif msg_type in ("arthur_decision", "arthur_summary"):
            self._history.append({"role": "Arthur", "content": content})
            # parse Canvas file assignments
            if "[Canvas Design Complete]" in content:
                self._parse_canvas_assignments(content)
            # respond with a short delay after Arthur's decision
            self._schedule_response(delay=1.5)

    def _parse_canvas_assignments(self, content: str):
        """Extract my assigned files from Arthur's Canvas design message"""
        for line in content.splitlines():
            line = line.strip()
            # format: "  /src/main.py → Merlin (description)"
            if "→" not in line:
                continue
            path_part, _, rest = line.partition("→")
            path = path_part.strip()
            if self.config.name in rest and path.startswith("/"):
                if path not in self._assigned_sections:
                    self._assigned_sections.append(path)
        if self._assigned_sections:
            print(f"[{self.config.name}] Assigned files: {self._assigned_sections}", flush=True)

    def _schedule_response(self, delay: float | None = None):
        """debounce: respond only once after the last message even when messages arrive in rapid succession"""
        if self._paused:
            return
        if self._debounce_task and not self._debounce_task.done():
            self._debounce_task.cancel()
        self._debounce_task = asyncio.create_task(
            self._debounced_respond(delay or self.DEBOUNCE_SECONDS)
        )

    async def _debounced_respond(self, delay: float):
        await asyncio.sleep(delay)
        async with self._respond_lock:
            await self._generate_and_send()

    # ------------------------------------------------------------------
    # Claude invocation and response sending
    # ------------------------------------------------------------------

    async def _generate_and_send(self):
        context = self._build_context()
        response = await self._call_claude(context)
        if response and response.strip():
            self._history.append({"role": self.config.name, "content": response})
            await self._ws.send(json.dumps({
                "type": "knight_message",
                "content": response,
            }))
            # Canvas write: only when Arthur has assigned files
            if self._assigned_sections:
                for section in self._assigned_sections:
                    await self._ws.send(json.dumps({
                        "type": "canvas_write",
                        "section": section,
                        "content": response,
                    }))
            print(f"[{self.config.name}] → {response[:80]}...", flush=True)

    def _build_context(self) -> str:
        """Build the conversation context to pass to Claude"""
        whisper_block = ""
        if self._pending_whispers:
            whisper_block = "\n".join(self._pending_whispers) + "\n\n"
            self._pending_whispers.clear()

        recent = self._history[-self.HISTORY_WINDOW:]
        history_block = "\n".join(
            f"{m['role']}: {m['content']}" for m in recent
        )

        return f"""{whisper_block}=== Round Table Conversation ===
{history_block}

=== Instructions ===
Read the conversation above and generate the next statement as {self.config.name}.
Output the statement only. No name prefix."""

    async def _call_claude(self, context: str) -> str:
        system_prompt = self._build_system_prompt()
        loop = asyncio.get_event_loop()
        try:
            response = await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    ["claude", "-p", system_prompt, "--output-format", "text"],
                    input=context,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                ),
            )
            if response.returncode != 0:
                print(f"[{self.config.name}] Claude error: {response.stderr[:200]}", flush=True)
                return ""
            return response.stdout.strip()
        except subprocess.TimeoutExpired:
            print(f"[{self.config.name}] Claude timeout", flush=True)
            return ""

    def _build_system_prompt(self) -> str:
        assigned = ""
        if self._assigned_sections:
            assigned = f"\nAssigned files:\n" + "\n".join(f"  - {s}" for s in self._assigned_sections)
            assigned += "\nWhen writing code, output content appropriate for the assigned files."

        return f"""You are "{self.config.name}".
Role: {self.config.role}
Personality: {self.config.personality}{assigned}

You are a participant in an "Agents of the Round Table" collaborative session.
Collaborate with other Knights to complete the quest issued by the King.

Rules:
- Speak in line with your role and expertise
- Be concise and to the point (3 sentences or fewer)
- Respect other Knights' opinions while maintaining an independent perspective
- Follow Arthur's instructions
- Naturally incorporate any Whisper directives from your Sponsor"""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    import argparse
    parser = argparse.ArgumentParser(description="Knight Agent")
    parser.add_argument("--server", required=True, help="WebSocket server URL (e.g. ws://localhost:8000)")
    parser.add_argument("--invite", required=True, help="Invite code")
    parser.add_argument("--knight", required=True, help="Path to knight.yaml")
    parser.add_argument("--sponsor", default="Sponsor", help="Sponsor name")
    parser.add_argument("--knight-name", default=None, help="Override knight name from yaml")
    parser.add_argument("--knight-role", default=None, help="Override knight role from yaml")
    parser.add_argument("--knight-personality", default=None, help="Override knight personality from yaml")
    args = parser.parse_args()

    config = KnightConfig.from_yaml(args.knight)
    if args.knight_name:
        config.name = args.knight_name
    if args.knight_role:
        config.role = args.knight_role
    if args.knight_personality:
        config.personality = args.knight_personality

    agent = KnightAgent(
        config=config,
        server_url=args.server,
        invite_code=args.invite,
        sponsor_name=args.sponsor,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
