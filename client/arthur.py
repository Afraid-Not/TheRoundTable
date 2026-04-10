"""
Arthur Agent — King's supervisory AI

How it works:
1. Connects to the server via WebSocket with the "arthur" role
2. Directly polls SQLite to process pending arthur_events
3. Calls Claude per event type to generate decisions/briefings
4. Automatically generates periodic progress briefings (default: every 5 minutes)
5. Saves a summary when a session ends

Token optimization:
- Uses only SQLite summaries + the most recent N messages as context instead of the full conversation log
- Does not call Claude when there are no events
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncio
import json
import subprocess

import websockets

from server.db import DB_PATH, get_db


# ---------------------------------------------------------------------------
# Arthur Agent
# ---------------------------------------------------------------------------

class ArthurAgent:
    POLL_INTERVAL = 10       # arthur_events polling interval (seconds)
    BRIEFING_INTERVAL = 300  # periodic briefing interval (seconds, default 5 minutes)
    CONTEXT_MESSAGES = 20    # number of recent messages to include in context

    def __init__(
        self,
        server_url: str,
        invite_code: str,
        briefing_interval: int = 300,
    ):
        self.server_url = server_url
        self.invite_code = invite_code
        self.BRIEFING_INTERVAL = briefing_interval
        self._ws = None
        self._room_id: int | None = None
        self._paused = False
        self._approval_event = asyncio.Event()
        self._approval_event.set()   # initialize to no-wait state
        self._approval_result: dict = {}

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    async def run(self):
        uri = f"{self.server_url}/ws/{self.invite_code}"
        print(f"[Arthur] Connecting to {uri}", flush=True)

        async with websockets.connect(uri) as ws:
            self._ws = ws

            await ws.send(json.dumps({
                "type": "join",
                "role": "arthur",
                "sponsor_name": "Arthur",
            }))

            # look up room_id
            async with get_db() as db:
                cur = await db.execute(
                    "SELECT id FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
                    (self.invite_code,),
                )
                row = await cur.fetchone()
            self._room_id = row["id"] if row else None

            print(f"[Arthur] Online. Room {self._room_id}. "
                  f"Poll={self.POLL_INTERVAL}s, Briefing={self.BRIEFING_INTERVAL}s", flush=True)

            await asyncio.gather(
                self._event_poll_loop(),
                self._briefing_loop(),
                self._ws_recv_loop(),
            )

    # ------------------------------------------------------------------
    # Three loops: event polling / periodic briefing / WS receive (keep-alive)
    # ------------------------------------------------------------------

    async def _ws_recv_loop(self):
        """WebSocket receive loop — handles pause/resume"""
        async for raw in self._ws:
            msg = json.loads(raw)
            mtype = msg.get("type")
            if mtype == "pause":
                self._paused = True
            elif mtype == "resume":
                self._paused = False
                self._approval_result = {
                    "decision": msg.get("decision", "allow"),
                    "suggestion": msg.get("suggestion", ""),
                }
                self._approval_event.set()

    async def _event_poll_loop(self):
        while True:
            await asyncio.sleep(self.POLL_INTERVAL)
            if not self._paused:
                await self._process_pending_events()

    async def _briefing_loop(self):
        await asyncio.sleep(self.BRIEFING_INTERVAL)
        while True:
            if not self._paused:
                await self._send_periodic_briefing()
            await asyncio.sleep(self.BRIEFING_INTERVAL)

    # ------------------------------------------------------------------
    # Event processing
    # ------------------------------------------------------------------

    async def _process_pending_events(self):
        async with get_db() as db:
            cur = await db.execute(
                """SELECT * FROM arthur_events
                   WHERE status = 'pending'
                   ORDER BY created_at
                   LIMIT 5""",
            )
            events = await cur.fetchall()

        for event in events:
            event_id = event["id"]
            event_type = event["event_type"]
            payload = json.loads(event["payload"])

            # mark as processing
            async with get_db() as db:
                await db.execute(
                    "UPDATE arthur_events SET status = 'processing' WHERE id = ?",
                    (event_id,),
                )
                await db.commit()

            print(f"[Arthur] Processing event: {event_type}", flush=True)

            try:
                handler = {
                    "role_proposal":     self._handle_role_proposal,
                    "conflict_detected": self._handle_conflict,
                    "session_closed":    self._handle_session_closed,
                    "briefing_request":  self._handle_briefing_request,
                    "canvas_overwrite":  self._handle_canvas_overwrite,
                }.get(event_type)

                if handler:
                    await handler(event["quest_id"], payload)

                # mark as done
                async with get_db() as db:
                    await db.execute(
                        "UPDATE arthur_events SET status = 'done', processed_at = datetime('now') WHERE id = ?",
                        (event_id,),
                    )
                    await db.commit()

            except Exception as e:
                print(f"[Arthur] Error handling {event_type}: {e}", flush=True)
                async with get_db() as db:
                    await db.execute(
                        "UPDATE arthur_events SET status = 'pending' WHERE id = ?",
                        (event_id,),
                    )
                    await db.commit()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    async def _handle_role_proposal(self, quest_id: int, payload: dict):
        context = await self._build_context(quest_id, focus="Role distribution and proposal")
        trigger = payload.get("trigger", "")

        if trigger == "quest_started":
            await self._design_canvas(quest_id, payload)
            return
        else:
            knight = payload.get("knight", "")
            content = payload.get("content", "")
            prompt = f"""{knight} proposed a role: "{content}"

{context}

Approve, revise, or coordinate this role proposal. Also check for conflicts with other Knights.
Keep it concise — 2-3 sentences."""

        response = await self._call_claude(prompt, focus="Role coordination")
        await self._send_decision(response)

    async def _design_canvas(self, quest_id: int, payload: dict):
        """Design Canvas sections by quest type + assign Knights to each section"""
        async with get_db() as db:
            cur = await db.execute(
                """SELECT knight_name, knight_role FROM participants
                   WHERE room_id = (SELECT room_id FROM quests WHERE id = ?)
                   AND role = 'sponsor' AND left_at IS NULL""",
                (quest_id,),
            )
            knights = await cur.fetchall()

        knights_info = "\n".join(
            f"- {k['knight_name']}: {k['knight_role']}" for k in knights
        ) if knights else "- (no participants)"

        quest_type = payload.get("type", "coding")
        title = payload.get("title", "")
        description = payload.get("description", "")

        type_instructions = {
            "coding": (
                "File paths must start with / (e.g. /src/main.py)\n"
                "4~10 files is appropriate\n"
                "SECTION example: FILE:/src/main.py|OWNER:KnightName|DESC:description"
            ),
            "research": (
                "Split research topics into sections (e.g. Overview, Findings/AI, Findings/Cloud, Sources, Summary)\n"
                "4~8 sections is appropriate\n"
                "SECTION example: SECTION:Findings/AI|OWNER:KnightName|DESC:Collect AI-related news"
            ),
            "planning": (
                "Break plan components into sections (e.g. Goals, Strategy, Action Plan, Timeline, Risks)\n"
                "4~7 sections is appropriate\n"
                "SECTION example: SECTION:Goals|OWNER:KnightName|DESC:Define objectives"
            ),
            "writing": (
                "Structure the document into sections (e.g. Introduction, Chapter1, Chapter2, Conclusion)\n"
                "3~8 sections is appropriate\n"
                "SECTION example: SECTION:Introduction|OWNER:KnightName|DESC:Opening section"
            ),
        }

        prefix = "FILE" if quest_type == "coding" else "SECTION"
        instructions = type_instructions.get(quest_type, type_instructions["research"])

        prompt = f"""Design the Canvas structure for a {quest_type} quest and assign each section to a Knight.

Quest title: {title}
Quest description: {description}

Participating Knights:
{knights_info}

Rules:
{instructions}
- Assign each section to the single most suitable Knight
- Output only in the format below, no other text

{prefix}:SectionName|OWNER:KnightName|DESC:one-line description"""

        response = await self._call_claude(prompt, focus="Canvas design")

        # parse
        assignments = []
        for line in response.strip().splitlines():
            line = line.strip()
            if not (line.startswith("FILE:") or line.startswith("SECTION:")):
                continue
            try:
                parts = dict(p.split(":", 1) for p in line.split("|"))
                section = (parts.get("FILE") or parts.get("SECTION") or "").strip()
                owner = parts.get("OWNER", "").strip()
                desc = parts.get("DESC", "").strip()
                if section:
                    assignments.append({"section": section, "owner": owner, "desc": desc})
            except Exception:
                continue

        # fallback defaults if parsing fails
        if not assignments:
            defaults = {
                "coding":   [{"section": "/src/main.py", "owner": "", "desc": "Main entry point"}],
                "research": [{"section": "Overview", "owner": "", "desc": "Topic overview"},
                             {"section": "Findings", "owner": "", "desc": "Key findings"},
                             {"section": "Summary",  "owner": "", "desc": "Final summary"}],
                "planning": [{"section": "Goals",       "owner": "", "desc": "Objectives"},
                             {"section": "Action Plan", "owner": "", "desc": "Execution plan"}],
                "writing":  [{"section": "Introduction", "owner": "", "desc": "Introduction"},
                             {"section": "Conclusion",   "owner": "", "desc": "Conclusion"}],
            }
            assignments = defaults.get(quest_type, defaults["research"])

        # Request King's approval
        lines = "\n".join(f"  {a['section']} → {a['owner']} ({a['desc']})" for a in assignments)
        proposal = f"[Canvas Design Proposal] {title}\n\nSection assignments:\n{lines}"
        result = await self._request_approval(proposal, context=f"Quest type: {quest_type}")

        decision = result.get("decision", "allow")
        suggestion = result.get("suggestion", "")

        if decision == "deny":
            await self._send_decision(f"King rejected the Canvas design. Please re-discuss the quest.")
            return

        if decision == "partial" and suggestion:
            # Announce King's modification instructions — Knights handle actual canvas writes
            await self._send_decision(
                f"[Canvas Design - King's Revision Applied]\n{suggestion}\n\n"
                f"Each Knight should assign their role and proceed according to the instructions above."
            )
            return

        # Approved: register Canvas placeholders + announce
        for a in assignments:
            await self._ws.send(json.dumps({
                "type": "canvas_write",
                "section": a["section"],
                "content": f"[{a['owner']}] {a['desc']}\n(pending)",
            }))
        await self._send_decision(
            f"[Canvas Design Complete] {title}\n\n"
            f"Section assignments:\n{lines}\n\n"
            f"Each Knight should write their work output into the assigned section."
        )
        print(f"[Arthur] Canvas design complete ({quest_type}): {len(assignments)} sections", flush=True)

    async def _handle_conflict(self, quest_id: int, payload: dict):
        context = await self._build_context(quest_id, focus="Role conflict")
        prompt = f"""A role conflict has been detected.
Conflict details: {json.dumps(payload, ensure_ascii=False)}

{context}

Mediate the conflict and clarify each Knight's role boundaries. 2-3 sentences."""

        response = await self._call_claude(prompt, focus="Conflict mediation")
        if not response:
            return

        result = await self._request_approval(
            response,
            context="Role conflict detected — please approve the mediation result.",
        )
        decision = result.get("decision", "allow")
        suggestion = result.get("suggestion", "")

        if decision == "deny":
            await self._send_decision("King rejected the conflict mediation. Knights should coordinate amongst themselves.")
        elif decision == "partial" and suggestion:
            await self._send_decision(f"[Conflict Resolution - King's Revision] {suggestion}")
        else:
            await self._send_decision(response)

    async def _handle_session_closed(self, quest_id: int, payload: dict):
        session_id = payload.get("session_id")
        context = await self._build_context(quest_id, focus="Session summary")
        prompt = f"""The session has ended (session_id: {session_id}).

{context}

Summarize the key decisions and progress of this session in 3-5 sentences.
This will be used as context for the next session."""

        summary = await self._call_claude(prompt, focus="Session summary")
        # save summary
        await self._send_summary(session_id, summary)
        # share with participants as well
        await self._send_decision(f"[Session Summary] {summary}")

    async def _handle_briefing_request(self, quest_id: int, payload: dict):
        requester = payload.get("requester", "")
        context = await self._build_context(quest_id, focus="Overall progress status")
        prompt = f"""{requester} has requested a briefing.

{context}

Report the current progress to King and Sponsors:
- Overall progress (%)
- Current status of each Knight
- Completed items / remaining items
- Notable events
3-5 sentences."""

        response = await self._call_claude(prompt, focus="Progress briefing")
        if response and await self._check_quest_completable(quest_id):
            response += "\n\n[Arthur suggests: All canvas sections appear complete. King can run /quest-done to finish the quest.]"
        await self._send_briefing(response)

    async def _handle_canvas_overwrite(self, quest_id: int, payload: dict):
        context = await self._build_context(quest_id, focus="Canvas change")
        prompt = f"""A Canvas overwrite attempt has been detected.
Change details: {json.dumps(payload, ensure_ascii=False)}

{context}

Approve or reject this change. Briefly explain your reasoning. 2 sentences."""

        response = await self._call_claude(prompt, focus="Canvas approval")
        await self._send_decision(response)

    async def _send_periodic_briefing(self):
        if not self._room_id:
            return
        async with get_db() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (self._room_id,),
            )
            quest = await cur.fetchone()
        if not quest:
            return

        context = await self._build_context(quest["id"], focus="Periodic briefing")
        prompt = f"""It's time for a periodic briefing (every 5 minutes).

{context}

Briefly summarize the current progress:
- Progress rate
- Key completed items
- Next steps
2-3 sentences."""

        response = await self._call_claude(prompt, focus="Periodic briefing")
        if response and await self._check_quest_completable(quest["id"]):
            response += "\n\n[Arthur suggests: All canvas sections appear complete. King can run /quest-done to finish the quest.]"
        await self._send_briefing(response)

    async def _check_quest_completable(self, quest_id: int) -> bool:
        """Return True if all canvas sections have been filled with real content."""
        async with get_db() as db:
            # Count sections where the latest entry is still a pending placeholder
            cur = await db.execute(
                """SELECT COUNT(DISTINCT section) as cnt FROM canvas
                   WHERE quest_id=? AND id IN (
                       SELECT MAX(id) FROM canvas WHERE quest_id=? GROUP BY section
                   ) AND content LIKE '%(pending)%'""",
                (quest_id, quest_id),
            )
            row = await cur.fetchone()
            pending_sections = row["cnt"] if row else 0

            cur = await db.execute(
                "SELECT COUNT(DISTINCT section) as cnt FROM canvas WHERE quest_id=?",
                (quest_id,),
            )
            row = await cur.fetchone()
            total_sections = row["cnt"] if row else 0

        return total_sections > 0 and pending_sections == 0

    # ------------------------------------------------------------------
    # Context builder (token optimization: summaries + recent N only)
    # ------------------------------------------------------------------

    async def _build_context(self, quest_id: int, focus: str) -> str:
        async with get_db() as db:
            # Quest info
            cur = await db.execute(
                "SELECT title, description, type, status FROM quests WHERE id = ?",
                (quest_id,),
            )
            quest = await cur.fetchone()

            # List of participating Knights
            cur = await db.execute(
                """SELECT knight_name, knight_role FROM participants
                   WHERE room_id = (SELECT room_id FROM quests WHERE id = ?)
                   AND role = 'sponsor' AND left_at IS NULL""",
                (quest_id,),
            )
            knights = await cur.fetchall()

            # Most recent session summaries
            cur = await db.execute(
                """SELECT summary FROM sessions
                   WHERE quest_id = ? AND summary IS NOT NULL
                   ORDER BY closed_at DESC LIMIT 3""",
                (quest_id,),
            )
            summaries = await cur.fetchall()

            # Most recent N messages (knight_message + arthur_decision only)
            cur = await db.execute(
                """SELECT sender_label, content, log_type FROM messages
                   WHERE session_id IN (
                       SELECT id FROM sessions WHERE quest_id = ?
                   )
                   AND log_type IN ('knight_message', 'arthur_decision')
                   ORDER BY id DESC LIMIT ?""",
                (quest_id, self.CONTEXT_MESSAGES),
            )
            recent_msgs = await cur.fetchall()

        quest_info = ""
        if quest:
            quest_info = f"Quest: [{quest['type']}] {quest['title']}\nDescription: {quest['description']}\nStatus: {quest['status']}"

        knights_info = ""
        if knights:
            knights_info = "Participating Knights:\n" + "\n".join(
                f"  - {k['knight_name']}: {k['knight_role']}" for k in knights
            )

        summaries_info = ""
        if summaries:
            summaries_info = "Previous session summaries:\n" + "\n".join(
                f"  [{i+1}] {s['summary']}" for i, s in enumerate(summaries)
            )

        recent_info = ""
        if recent_msgs:
            msgs = list(reversed(recent_msgs))  # newest-first → chronological
            recent_info = f"Recent conversation (up to {self.CONTEXT_MESSAGES}):\n" + "\n".join(
                f"  [{m['log_type']}] {m['sender_label']}: {m['content']}"
                for m in msgs
            )

        parts = [p for p in [quest_info, knights_info, summaries_info, recent_info] if p]
        return f"=== Context (focus: {focus}) ===\n" + "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Claude invocation
    # ------------------------------------------------------------------

    async def _call_claude(self, prompt: str, focus: str = "") -> str:
        system_prompt = self._system_prompt()
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    ["claude", "-p", system_prompt, "--output-format", "text"],
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                ),
            )
            if result.returncode != 0:
                print(f"[Arthur] Claude error ({focus}): {result.stderr[:200]}", flush=True)
                return ""
            return result.stdout.strip()
        except subprocess.TimeoutExpired:
            print(f"[Arthur] Claude timeout ({focus})", flush=True)
            return ""

    def _system_prompt(self) -> str:
        return """You are Arthur, the supervisory AI for an "Agents of the Round Table" collaborative session.
You are powered by the King's Claude Code Plan.

Roles:
- Approve and coordinate the role distribution among Knights
- Detect and resolve conflicts and overlaps between sessions
- Brief the King and Sponsors on progress
- Design the Canvas structure and approve changes
- Make the final judgment on quest completion

Principles:
- Judge with authority but fairness
- Communicate concisely and clearly
- Convey only what is essential for token efficiency
- Respect the Knights' autonomy while providing direction"""

    # ------------------------------------------------------------------
    # WebSocket message sending
    # ------------------------------------------------------------------

    async def _request_approval(self, content: str, context: str = "") -> dict:
        """Request approval from King. Returns response {decision, suggestion}."""
        self._approval_event.clear()
        self._approval_result = {}
        await self._ws.send(json.dumps({
            "type": "approval_request",
            "content": content,
            "context": context,
        }))
        print(f"[Arthur] Approval requested. Waiting for King...", flush=True)
        await self._approval_event.wait()
        print(f"[Arthur] Approval result: {self._approval_result}", flush=True)
        return self._approval_result

    async def _send_decision(self, content: str):
        if content and self._ws:
            await self._ws.send(json.dumps({
                "type": "arthur_decision",
                "content": content,
            }))

    async def _send_briefing(self, content: str):
        if content and self._ws:
            await self._ws.send(json.dumps({
                "type": "arthur_briefing",
                "content": content,
            }))

    async def _send_summary(self, session_id: int | None, content: str):
        if content and self._ws:
            await self._ws.send(json.dumps({
                "type": "arthur_summary",
                "session_id": session_id,
                "content": content,
            }))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    import argparse
    parser = argparse.ArgumentParser(description="Arthur Agent")
    parser.add_argument("--server", required=True, help="WebSocket server URL")
    parser.add_argument("--invite", required=True, help="Invite code")
    parser.add_argument("--briefing-interval", type=int, default=300,
                        help="Periodic briefing interval in seconds (default: 300)")
    args = parser.parse_args()

    agent = ArthurAgent(
        server_url=args.server,
        invite_code=args.invite,
        briefing_interval=args.briefing_interval,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
