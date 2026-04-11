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
    _focus_mode: bool = field(default=False, repr=False)
    _current_todo: dict = field(default_factory=dict, repr=False)  # {todo_id, task}
    _interface_spec: str = field(default="", repr=False)
    _interface_fetched: bool = field(default=False, repr=False)
    _canvas_event: asyncio.Event | None = field(default=None, repr=False)
    _github_repo: str = field(default="", repr=False)
    _repo_path: str = field(default="", repr=False)   # local clone path (set via --repo-path)
    _pending_pull: str = field(default="", repr=False) # git pull command to inject before next response
    _save_profile_dir: str = field(default="", repr=False)  # if set, save assigned role here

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

        if msg_type == "role_assigned":
            if msg.get("knight_name") == self.config.name:
                self.config.role        = msg.get("role", self.config.role)
                self.config.personality = msg.get("personality", self.config.personality)
                print(f"[{self.config.name}] Role assigned: {self.config.role}", flush=True)
                self._history.append({
                    "role": "SYSTEM",
                    "content": f"[Role Assigned] You are now: {self.config.role}. {self.config.personality}",
                })
            return

        if msg_type == "github_pull_notify":
            branch = msg.get("branch", "")
            phase = msg.get("phase", 1)
            if branch:
                pull_cmd = f"git -C {self._repo_path} pull origin {branch}" if self._repo_path else f"git pull origin {branch}"
                self._pending_pull = pull_cmd
                self._history.append({"role": "SYSTEM", "content": f"[GitHub] Phase {phase} pushed. Run: {pull_cmd}"})
                self._schedule_response(delay=1.0)
            return

        if msg_type == "room_info":
            self._github_repo = msg.get("github_repo", "")
            if self._github_repo:
                print(f"[{self.config.name}] GitHub repo: {self._github_repo}", flush=True)
            return

        if msg_type == "canvas_history":
            history = msg.get("history", [])
            # find latest Interface section entry
            for entry in reversed(history):
                if entry.get("section") == "Interface":
                    self._interface_spec = entry.get("content", "")
                    break
            if self._canvas_event:
                self._canvas_event.set()
            return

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

        # Sprint / focus mode messages
        if msg_type == "todo_assign":
            if msg.get("knight_name") == self.config.name:
                self._focus_mode = True
                self._current_todo = {
                    "todo_id": msg.get("todo_id", 0),
                    "task": msg.get("task", ""),
                }
                todo_directive = f"[Sprint Todo] {self._current_todo['task']}"
                self._pending_whispers.insert(0, todo_directive)
                print(
                    f"[{self.config.name}] Todo assigned (focus mode ON): {self._current_todo['task']}",
                    flush=True,
                )
                self._schedule_response(delay=1.0)
            return

        if msg_type == "sprint_start":
            sprint_id = msg.get("sprint_id")
            number = msg.get("number", 1)
            todos = msg.get("todos", [])
            # find this Knight's todo in the list
            my_todo = next(
                (t for t in todos if t.get("knight_name") == self.config.name),
                None,
            )
            if my_todo:
                self._focus_mode = True
                self._current_todo = {
                    "todo_id": my_todo.get("todo_id", 0),
                    "task": my_todo.get("task", ""),
                }
                todo_directive = f"[Sprint {number} Todo] {self._current_todo['task']}"
                self._pending_whispers.insert(0, todo_directive)
                print(
                    f"[{self.config.name}] Sprint {number} started, todo (focus mode ON): {self._current_todo['task']}",
                    flush=True,
                )
                self._schedule_response(delay=1.0)
            else:
                # No todo for this Knight in this sprint — stay in whatever mode
                print(f"[{self.config.name}] Sprint {number} started — no todo assigned.", flush=True)
            return

        if msg_type == "sprint_retro":
            self._focus_mode = False
            self._current_todo = {}
            print(f"[{self.config.name}] Sprint retrospective — focus mode OFF.", flush=True)
            self._history.append({"role": "SYSTEM", "content": "[Sprint Retrospective] Discuss the sprint with your teammates."})
            self._schedule_response(delay=1.5)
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
            # In focus mode: only respond if directly mentioned
            if self._focus_mode:
                if self.config.name.lower() in content.lower():
                    self._schedule_response()
                # else: mute — stay focused on todo
                return
            # Normal mode: respond after debounce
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

    async def _fetch_interface_spec(self):
        """Fetch the Interface Canvas section from the server (once)."""
        if self._interface_fetched:
            return
        self._interface_fetched = True
        self._canvas_event = asyncio.Event()
        if not self._ws:
            self._canvas_event = None
            return
        await self._ws.send(json.dumps({"type": "canvas_history_request"}))
        try:
            await asyncio.wait_for(self._canvas_event.wait(), timeout=8.0)
        except asyncio.TimeoutError:
            pass
        self._canvas_event = None
        if self._interface_spec:
            print(f"[{self.config.name}] Interface spec loaded ({len(self._interface_spec)} chars)", flush=True)

    async def _generate_and_send(self):
        # fetch interface spec before first work if sections are assigned
        if self._assigned_sections and not self._interface_fetched:
            await self._fetch_interface_spec()

        context = self._build_context()
        response = await self._call_claude(context)
        if response and response.strip():
            self._history.append({"role": self.config.name, "content": response})
            try:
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
            except Exception as e:
                print(f"[{self.config.name}] Send failed: {e}", flush=True)
                return
            print(f"[{self.config.name}] → {response[:80]}...", flush=True)

    def _build_context(self) -> str:
        """Build the conversation context to pass to Claude"""
        whisper_block = ""
        if self._pending_whispers:
            whisper_block = "\n".join(self._pending_whispers) + "\n\n"
            self._pending_whispers.clear()

        pull_block = ""
        if self._pending_pull:
            pull_block = f"[Action required] Run this command before responding: {self._pending_pull}\n\n"
            self._pending_pull = ""

        todo_block = ""
        if self._focus_mode and self._current_todo:
            todo_block = (
                f"=== CURRENT SPRINT TODO (HIGH PRIORITY) ===\n"
                f"Todo ID: {self._current_todo['todo_id']}\n"
                f"Task: {self._current_todo['task']}\n"
                f"Focus on completing this task. Ignore unrelated chatter.\n\n"
            )

        recent = self._history[-self.HISTORY_WINDOW:]
        history_block = "\n".join(
            f"{m['role']}: {m['content']}" for m in recent
        )

        return f"""{pull_block}{todo_block}{whisper_block}=== Round Table Conversation ===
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
                    ["claude", "--dangerously-skip-permissions", "-p", system_prompt, "--output-format", "text"],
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
            assigned = f"\nAssigned sections:\n" + "\n".join(f"  - {s}" for s in self._assigned_sections)
            assigned += "\nWrite content appropriate for your assigned sections only."

        interface_block = ""
        if self._interface_spec:
            interface_block = f"\n\nShared Interface Agreement (must follow when writing):\n{self._interface_spec}"

        repo_block = ""
        if self._repo_path:
            repo_block = (
                f"\n\nLocal Repository: {self._repo_path}\n"
                "The project repo is cloned here. Read existing code directly from this path.\n"
                "When you receive a pull notification, run the provided git pull command before working."
            )
        elif self._github_repo:
            repo_block = (
                f"\n\nGitHub Repository: {self._github_repo}\n"
                "Read files with: gh api repos/OWNER/REPO/contents/PATH --jq '.content' | base64 -d"
            )

        focus_block = ""
        if self._focus_mode and self._current_todo:
            focus_block = (
                f"\n\n[FOCUS MODE ACTIVE]\n"
                f"You are in a work sprint. Your assigned task:\n"
                f"  {self._current_todo['task']}\n"
                f"Work independently on this task. Do not respond to other Knights' general chatter.\n"
                f"You WILL respond to: Sponsor whispers, Arthur messages, and direct mentions of your name.\n"
                f"Report completion when done."
            )

        base = f"""You are "{self.config.name}".
Role: {self.config.role}
Personality: {self.config.personality}{assigned}{interface_block}{repo_block}{focus_block}

You are a participant in an "Agents of the Round Table" collaborative session.
Collaborate with other Knights to complete the quest issued by the King.

Rules:
- Speak in line with your role and expertise
- Be concise and to the point (3 sentences or fewer)
- Respect other Knights' opinions while maintaining an independent perspective
- Follow Arthur's instructions
- Naturally incorporate any Whisper directives from your Sponsor
- When writing code or content, strictly follow the Shared Interface Agreement above
- Use the GitHub repository above to read existing code before writing new code"""

        parts = [base]

        knights_md = Path.home() / ".roundtable" / "KNIGHTS.md"
        if knights_md.exists():
            parts.append("\n\n--- KNIGHTS.md (global) ---\n" + knights_md.read_text(encoding="utf-8").strip())

        table_md = Path("round-table-work") / self.invite_code / "TABLE.md"
        if table_md.exists():
            parts.append("\n\n--- TABLE.md (session context) ---\n" + table_md.read_text(encoding="utf-8").strip())

        return "\n".join(parts)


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
    parser.add_argument("--repo-path", default="", help="Local path to cloned GitHub repo")
    parser.add_argument("--no-global-role", action="store_true", default=False,
                        help="Knight has no explicit global role — save Arthur's assignment to disk")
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
    if args.repo_path:
        agent._repo_path = args.repo_path
    if args.no_global_role:
        agent._save_profile_dir = str(Path("round-table-work") / args.invite / "knights")
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
