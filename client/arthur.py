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
import os
import re
import shutil
import subprocess
import tempfile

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
        self._ws_lock: asyncio.Lock = asyncio.Lock()
        # GitHub integration
        self._github_repo: str = ""
        self._github_token: str = ""
        self._repo: str = ""                      # owner/repo parsed from URL
        self._work_branch: str = ""               # round-table-{invite_code}
        self._work_clone_dir: str = ""            # ./round-table-work/{invite_code}/
        self._auth_remote: str = ""               # https://x-access-token:TOKEN@github.com/owner/repo.git
        # /init state
        self._init_in_progress = False
        self._init_answers: list[str] = []
        self._init_question_idx = 0
        self._init_questions = [
            "1/4 — 프로젝트 / 코드베이스 배경을 설명해주세요.\n(예: 무엇을 만드는 팀인가요? 기술 스택은?)",
            "2/4 — 오늘 세션에 참여할 Knight 수와 각자의 역할을 알려주세요.\n(예: 3명 — Backend, Frontend, DevOps)",
            "3/4 — 이번 Quest 유형과 목표를 알려주세요.\n(예: coding — REST API CRUD 구현)",
            "4/4 — 추가 컨텍스트나 제약사항이 있나요?\n(없으면 Enter)",
        ]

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

            # Load GitHub config from DB and set up working branch
            await self._load_github_config()

            # Scan for orphan work branches from previous sessions
            if self._github_repo:
                await self._scan_orphan_branches()

            results = await asyncio.gather(
                self._event_poll_loop(),
                self._briefing_loop(),
                self._ws_recv_loop(),
                return_exceptions=True,
            )
            for r in results:
                if isinstance(r, Exception):
                    print(f"[Arthur] Loop exited with error: {r}", flush=True)

    # ------------------------------------------------------------------
    # Three loops: event polling / periodic briefing / WS receive (keep-alive)
    # ------------------------------------------------------------------

    async def _ws_recv_loop(self):
        """WebSocket receive loop — handles pause/resume"""
        async for raw in self._ws:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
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
            elif mtype == "phase_push_request":
                phase_number = msg.get("phase_number", 1)
                t = asyncio.create_task(self._push_phase(phase_number))
                t.add_done_callback(lambda f: f.exception() and print(f"[Arthur] phase_push error: {f.exception()}", flush=True) if not f.cancelled() and f.exception() else None)
            elif mtype == "github_finalize":
                t = asyncio.create_task(self._finalize_github())
                t.add_done_callback(lambda f: f.exception() and print(f"[Arthur] github_finalize error: {f.exception()}", flush=True) if not f.cancelled() and f.exception() else None)
            elif mtype == "init_request":
                t = asyncio.create_task(self._handle_init_request())
                t.add_done_callback(lambda f: f.exception() and print(f"[Arthur] init_request error: {f.exception()}", flush=True) if not f.cancelled() and f.exception() else None)
            elif mtype == "init_answer":
                t = asyncio.create_task(self._handle_init_answer(msg.get("content", "")))
                t.add_done_callback(lambda f: f.exception() and print(f"[Arthur] init_answer error: {f.exception()}", flush=True) if not f.cancelled() and f.exception() else None)
            elif mtype == "todo_done_notify":
                t = asyncio.create_task(self._handle_todo_done_notify(msg))
                t.add_done_callback(lambda f: f.exception() and print(f"[Arthur] todo_done_notify error: {f.exception()}", flush=True) if not f.cancelled() and f.exception() else None)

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
                    "role_proposal":       self._handle_role_proposal,
                    "conflict_detected":   self._handle_conflict,
                    "session_closed":      self._handle_session_closed,
                    "briefing_request":    self._handle_briefing_request,
                    "canvas_overwrite":    self._handle_canvas_overwrite,
                    "sprint_planning":     self._handle_sprint_planning,
                    "todo_done":           self._handle_todo_done,
                    "sprint_done":         self._handle_sprint_done,
                    "orphan_branches_found": self._handle_orphan_branches_found,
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
                print(f"[Arthur] Error handling {event_type} (id={event_id}): {e}", flush=True)
                async with get_db() as db:
                    await db.execute(
                        "UPDATE arthur_events SET status = 'done', processed_at = datetime('now') WHERE id = ?",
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
            await self._announce_quest(quest_id, payload)
            await self._assign_knight_roles(quest_id, payload)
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

    async def _assign_knight_roles(self, quest_id: int, payload: dict):
        """Assign roles to Knights that joined without a role (no global knight.yaml with role).
        Knights with an existing role in DB are skipped. Called once per quest start."""
        if not self._room_id:
            return

        async with get_db() as db:
            cur = await db.execute(
                """SELECT knight_name, knight_role, knight_personality FROM participants
                   WHERE room_id = ? AND role = 'sponsor' AND left_at IS NULL""",
                (self._room_id,),
            )
            all_knights = await cur.fetchall()

        need_assign = [k for k in all_knights if not (k["knight_role"] or "").strip()]
        have_role   = [k for k in all_knights if (k["knight_role"] or "").strip()]

        if not need_assign:
            return  # all knights have explicit roles from their global yaml

        quest_type  = payload.get("type", "coding")
        title       = payload.get("title", "")
        description = payload.get("description", "")

        existing_block = "\n".join(
            f"- {k['knight_name']}: {k['knight_role']}" for k in have_role
        ) if have_role else "None"

        names = ", ".join(k["knight_name"] for k in need_assign)

        prompt = f"""Assign a role and personality to each Knight for this collaborative quest.

Quest type: {quest_type}
Quest title: {title}
Quest description (first 300 chars): {description[:300]}

Total knights in session: {len(all_knights)}
Knights with existing roles (do NOT duplicate these roles):
{existing_block}

Knights needing assignment: {names}

Assign roles that complement each other and fit the quest type. Use 2–4 words for the role. Personality is one concise sentence.

Respond with exactly one line per knight in this format:
KNIGHT:<name>|ROLE:<role>|PERSONALITY:<one sentence>

Output only the assignment lines."""

        response = await self._call_claude(prompt, focus="Role assignment")

        assignments: dict[str, dict] = {}
        for line in (response or "").splitlines():
            line = line.strip()
            if not line.startswith("KNIGHT:"):
                continue
            try:
                parts = dict(seg.split(":", 1) for seg in line.split("|") if ":" in seg)
                name        = parts.get("KNIGHT", "").strip()
                role        = parts.get("ROLE", "").strip()
                personality = parts.get("PERSONALITY", "").strip()
                if name and role:
                    assignments[name] = {"role": role, "personality": personality}
            except Exception:
                continue

        if not assignments:
            return

        # Update DB directly (Arthur has DB access)
        async with get_db() as db:
            for name, a in assignments.items():
                await db.execute(
                    "UPDATE participants SET knight_role=?, knight_personality=? WHERE room_id=? AND knight_name=?",
                    (a["role"], a["personality"], self._room_id, name),
                )
            await db.commit()

        # Notify each knight via WS — server will relay role_assigned
        for name, a in assignments.items():
            await self._safe_send({
                "type": "role_assign",
                "knight_name": name,
                "role": a["role"],
                "personality": a["personality"],
            })

        # Save yaml files for resume support
        knights_dir = Path("round-table-work") / self.invite_code / "knights"
        knights_dir.mkdir(parents=True, exist_ok=True)
        for name, a in assignments.items():
            yaml_path = knights_dir / f"{name}.yaml"
            yaml_path.write_text(
                f'name: "{name}"\nrole: "{a["role"]}"\npersonality: "{a["personality"]}"\n',
                encoding="utf-8",
            )
            print(f"[Arthur] Role saved: {yaml_path}", flush=True)

        # Announce assignments
        lines = "\n".join(f"- {n}: {a['role']} — {a['personality']}" for n, a in assignments.items())
        await self._send_decision(f"[Role Assignment]\n{lines}")

    async def _announce_quest(self, quest_id: int, payload: dict):
        """Summarize the full quest description and announce it to Knights."""
        description = payload.get("description", "").strip()
        title = payload.get("title", "")
        quest_type = payload.get("type", "")
        if not description:
            return
        prompt = f"""Summarize the following quest description in 2-3 concise sentences for the Knights.
Focus on: what needs to be done, key constraints or requirements, and the expected output.

Quest type: {quest_type}
Quest title: {title}
Full description:
{description}

Output the summary only."""
        summary = await self._call_claude(prompt, focus="Quest announcement")
        if summary:
            await self._send_decision(f"[Quest Brief] {title}\n\n{summary}")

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
            await self._safe_send({
                "type": "canvas_write",
                "section": a["section"],
                "content": f"[{a['owner']}] {a['desc']}\n(pending)",
            })

        # Draft interface spec and write to Interface section
        interface_spec = await self._draft_interface_spec(quest_type, title, assignments)
        if interface_spec:
            await self._safe_send({
                "type": "canvas_write",
                "section": "Interface",
                "content": interface_spec,
            })
            interface_note = "\n\nShared interface spec written to [Interface] Canvas section — read it before starting work."
        else:
            interface_note = ""

        await self._send_decision(
            f"[Canvas Design Complete] {title}\n\n"
            f"Section assignments:\n{lines}{interface_note}\n\n"
            f"Each Knight should write their work output into the assigned section."
        )
        print(f"[Arthur] Canvas design complete ({quest_type}): {len(assignments)} sections", flush=True)

    async def _draft_interface_spec(self, quest_type: str, title: str, assignments: list) -> str:
        """Draft a shared interface agreement based on canvas section structure."""
        if quest_type not in ("coding", "planning"):
            return ""

        sections_info = "\n".join(
            f"  - {a['section']} ({a['owner']}): {a['desc']}" for a in assignments
        )

        if quest_type == "coding":
            guidance = (
                "Define: shared data models/types, key function signatures, "
                "API endpoint paths, and module import boundaries between sections."
            )
        else:
            guidance = (
                "Define: shared terminology, success metrics, and decision criteria "
                "that all sections must align on."
            )

        prompt = f"""Draft a concise interface agreement for Knights working on this quest.

Quest: {title} ({quest_type})
Canvas sections:
{sections_info}

{guidance}

Output only the interface spec. Be concrete and specific. 15 lines max."""

        return await self._call_claude(prompt, focus="Interface spec")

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

    # ------------------------------------------------------------------
    # Sprint lifecycle event handlers
    # ------------------------------------------------------------------

    async def _handle_sprint_planning(self, quest_id: int, payload: dict):
        """Triggered when a quest is issued. Break quest into sprint plan, write todos."""
        if not self._room_id:
            return

        context = await self._build_context(quest_id, focus="Sprint planning")
        description = payload.get("description", "")
        title = payload.get("title", "")
        quest_type = payload.get("type", "coding")
        sprint_number = payload.get("sprint_number", 1)

        # Fetch active knights
        async with get_db() as db:
            cur = await db.execute(
                """SELECT knight_name, knight_role FROM participants
                   WHERE room_id = ? AND role = 'sponsor' AND left_at IS NULL""",
                (self._room_id,),
            )
            knights = await cur.fetchall()

        knights_info = "\n".join(
            f"- {k['knight_name']} ({k['knight_role']})" for k in knights
        ) if knights else "- (no knights)"
        knight_names = [k["knight_name"] for k in knights]

        prompt = f"""You are planning Sprint {sprint_number} for the following quest.

Quest: [{quest_type}] {title}
Description: {description}

Knights:
{knights_info}

{context}

Create a sprint plan. For each Knight, assign 1-3 specific, actionable tasks.

Output ONLY lines in this exact format (one task per line):
KNIGHT:KnightName|TASK:specific task description

Do not output anything else."""

        response = await self._call_claude(prompt, focus="Sprint planning")

        # Parse todos from response
        todos: list[dict] = []
        for line in response.strip().splitlines():
            line = line.strip()
            if not line.startswith("KNIGHT:"):
                continue
            try:
                parts = dict(p.split(":", 1) for p in line.split("|"))
                knight_name = parts.get("KNIGHT", "").strip()
                task = parts.get("TASK", "").strip()
                if knight_name and task:
                    todos.append({"knight_name": knight_name, "task": task})
            except Exception:
                continue

        # Fallback: assign generic tasks if parsing failed
        if not todos and knight_names:
            for kname in knight_names:
                todos.append({"knight_name": kname, "task": f"Work on {title} — {quest_type} task"})

        # Create sprint row in DB
        async with get_db() as db:
            cur = await db.execute(
                """INSERT INTO sprints (room_id, quest_id, number, status, started_at)
                   VALUES (?, ?, ?, 'active', datetime('now'))""",
                (self._room_id, quest_id, sprint_number),
            )
            sprint_id = cur.lastrowid
            await db.commit()

            # Insert todos
            for todo in todos:
                await db.execute(
                    """INSERT INTO todos (sprint_id, knight_name, task, status, assigned_at)
                       VALUES (?, ?, ?, 'pending', datetime('now'))""",
                    (sprint_id, todo["knight_name"], todo["task"]),
                )
            await db.commit()

            # Fetch inserted todos with IDs
            cur = await db.execute(
                "SELECT id, knight_name, task FROM todos WHERE sprint_id = ? ORDER BY id",
                (sprint_id,),
            )
            todo_rows = await cur.fetchall()

        todos_with_ids = [
            {"knight_name": r["knight_name"], "todo_id": r["id"], "task": r["task"]}
            for r in todo_rows
        ]

        # Broadcast sprint_start
        await self._safe_send({
            "type": "sprint_start",
            "sprint_id": sprint_id,
            "number": sprint_number,
            "todos": todos_with_ids,
        })

        # Human-readable announcement
        todo_lines = "\n".join(
            f"  [{t['todo_id']}] {t['knight_name']}: {t['task']}" for t in todos_with_ids
        )
        await self._send_decision(
            f"[Sprint {sprint_number} Start] {title}\n\nTodo assignments:\n{todo_lines}"
        )
        print(f"[Arthur] Sprint {sprint_number} started with {len(todos_with_ids)} todos.", flush=True)

    async def _handle_todo_done(self, quest_id: int, payload: dict):
        """
        Triggered when a Knight marks their todo done (via arthur_events table).
        Also called internally after _handle_todo_done_notify inserts the event.
        """
        todo_id = payload.get("todo_id")
        knight_name = payload.get("knight_name", "")
        summary = payload.get("summary", "")
        sprint_id = payload.get("sprint_id")

        if not todo_id or not sprint_id:
            return

        # Mark todo as done
        async with get_db() as db:
            await db.execute(
                "UPDATE todos SET status='done', done_at=datetime('now') WHERE id=?",
                (todo_id,),
            )
            await db.commit()

            # Check if all todos for this sprint are done
            cur = await db.execute(
                "SELECT COUNT(*) as cnt FROM todos WHERE sprint_id=? AND status != 'done'",
                (sprint_id,),
            )
            row = await cur.fetchone()
            pending_count = row["cnt"] if row else 0

            # Check if there are any unstarted todos the knight could pick up
            cur = await db.execute(
                "SELECT id, task FROM todos WHERE sprint_id=? AND status='pending' AND knight_name != ? LIMIT 1",
                (sprint_id, knight_name),
            )
            spare_todo = await cur.fetchone()

            # Also check own pending todos first
            cur = await db.execute(
                "SELECT id, task FROM todos WHERE sprint_id=? AND status='pending' AND knight_name=? LIMIT 1",
                (sprint_id, knight_name),
            )
            own_todo = await cur.fetchone()

        if pending_count == 0:
            # All todos done → sprint_done event
            print(f"[Arthur] All todos done for sprint {sprint_id}. Triggering sprint_done.", flush=True)
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO arthur_events (quest_id, event_type, payload) VALUES (?, 'sprint_done', ?)",
                    (quest_id, json.dumps({"sprint_id": sprint_id})),
                )
                await db.commit()
        else:
            # Knight finished early — assign next available todo
            next_todo = own_todo or spare_todo
            if next_todo:
                async with get_db() as db:
                    await db.execute(
                        "UPDATE todos SET status='in_progress', started_at=datetime('now') WHERE id=?",
                        (next_todo["id"],),
                    )
                    await db.commit()
                await self._safe_send({
                    "type": "todo_assign",
                    "knight_name": knight_name,
                    "todo_id": next_todo["id"],
                    "task": next_todo["task"],
                })
                await self._send_decision(
                    f"[Todo Assign] {knight_name} finished early. New task assigned:\n"
                    f"  [{next_todo['id']}] {next_todo['task']}"
                )
            else:
                await self._send_decision(
                    f"[Todo Done] {knight_name} completed task [{todo_id}]. "
                    f"Waiting for {pending_count} remaining todo(s)."
                )

    async def _handle_sprint_done(self, quest_id: int, payload: dict):
        """All todos done. Run retrospective via Claude, then start next sprint or mark quest done."""
        sprint_id = payload.get("sprint_id")
        if not sprint_id or not self._room_id:
            return

        # Fetch sprint info
        async with get_db() as db:
            cur = await db.execute(
                "SELECT number, quest_id FROM sprints WHERE id=?",
                (sprint_id,),
            )
            sprint_row = await cur.fetchone()
            if not sprint_row:
                return
            sprint_number = sprint_row["number"]

            # Fetch completed todos for context
            cur = await db.execute(
                "SELECT knight_name, task FROM todos WHERE sprint_id=? ORDER BY id",
                (sprint_id,),
            )
            todos = await cur.fetchall()

        todo_summary = "\n".join(
            f"  - {t['knight_name']}: {t['task']}" for t in todos
        )
        context = await self._build_context(quest_id, focus="Sprint retrospective")

        prompt = f"""Sprint {sprint_number} has completed. All todos are done.

Completed tasks:
{todo_summary}

{context}

Write a brief retrospective (3-5 sentences):
- What was accomplished
- Any blockers or issues encountered
- Recommendations for the next sprint

Output only the retrospective text."""

        retro_summary = await self._call_claude(prompt, focus="Sprint retro")

        # Save retro to DB and mark sprint done
        async with get_db() as db:
            await db.execute(
                """UPDATE sprints SET status='done', retro_summary=?, completed_at=datetime('now')
                   WHERE id=?""",
                (retro_summary, sprint_id),
            )
            await db.commit()

        # Broadcast retro
        await self._safe_send({
            "type": "sprint_retro",
            "sprint_id": sprint_id,
            "number": sprint_number,
            "summary": retro_summary or f"Sprint {sprint_number} complete.",
        })
        await self._send_decision(
            f"[Sprint {sprint_number} Retro] {retro_summary or 'Sprint complete.'}"
        )

        # Git commit for this sprint
        if self._work_clone_dir and self._repo:
            commit_hash = await self._git_commit_sprint(sprint_number, retro_summary or "sprint complete")

        # Check if quest is completable or schedule next sprint
        quest_done = await self._check_quest_completable(quest_id)
        if quest_done:
            await self._send_decision(
                f"[Arthur] All canvas sections are filled. Sprint {sprint_number} was the final sprint.\n"
                "King can run /quest-done to finish the quest."
            )
        else:
            # Queue next sprint planning
            next_sprint_number = sprint_number + 1
            async with get_db() as db:
                cur = await db.execute(
                    "SELECT title, description, type FROM quests WHERE id=?",
                    (quest_id,),
                )
                quest_row = await cur.fetchone()

            if quest_row:
                next_payload = {
                    "sprint_number": next_sprint_number,
                    "title": quest_row["title"],
                    "description": quest_row["description"],
                    "type": quest_row["type"],
                }
                async with get_db() as db:
                    await db.execute(
                        "INSERT INTO arthur_events (quest_id, event_type, payload) VALUES (?, 'sprint_planning', ?)",
                        (quest_id, json.dumps(next_payload)),
                    )
                    await db.commit()
                print(f"[Arthur] Sprint {next_sprint_number} queued.", flush=True)

    async def _handle_orphan_branches_found(self, quest_id: int, payload: dict):
        """Handle orphan_branches_found event — announce to King."""
        branches = payload.get("branches", [])
        if not branches:
            return
        lines = "\n".join(f"  - {b}" for b in branches)
        await self._send_decision(
            f"[Branch Scan] Found {len(branches)} orphan work branch(es) from previous sessions:\n"
            f"{lines}\n\nKing: please review and delete or merge these branches if no longer needed."
        )

    async def _handle_todo_done_notify(self, msg: dict):
        """
        Called when server forwards a todo_done_notify WebSocket message from a Knight.
        Inserts a todo_done arthur_event so the poll loop handles it properly.
        """
        knight_name = msg.get("knight_name", "")
        todo_id = msg.get("todo_id")
        summary = msg.get("summary", "")

        if not todo_id:
            return

        # Look up sprint_id from todo
        async with get_db() as db:
            cur = await db.execute(
                "SELECT sprint_id FROM todos WHERE id=?",
                (todo_id,),
            )
            row = await cur.fetchone()
            if not row:
                print(f"[Arthur] todo_done_notify: todo {todo_id} not found", flush=True)
                return
            sprint_id = row["sprint_id"]

            cur = await db.execute(
                "SELECT quest_id FROM sprints WHERE id=?",
                (sprint_id,),
            )
            sprint_row = await cur.fetchone()
            quest_id = sprint_row["quest_id"] if sprint_row else None

            await db.execute(
                """INSERT INTO arthur_events (quest_id, event_type, payload)
                   VALUES (?, 'todo_done', ?)""",
                (
                    quest_id,
                    json.dumps({
                        "todo_id": todo_id,
                        "sprint_id": sprint_id,
                        "knight_name": knight_name,
                        "summary": summary,
                    }),
                ),
            )
            await db.commit()

        print(f"[Arthur] todo_done_notify queued as event for todo {todo_id} ({knight_name})", flush=True)

    # ------------------------------------------------------------------
    # Git commit after sprint
    # ------------------------------------------------------------------

    async def _git_commit_sprint(self, sprint_number: int, summary: str) -> str | None:
        """
        After a sprint completes:
        1. git add -A && git commit -m "sprint N: summary"
        2. Request King approval for push
        3. On approval: git push
        4. Broadcast git_committed with commit hash
        Returns commit hash or None.
        """
        clone_dir = self._work_clone_dir
        auth_remote = self._auth_remote
        branch = self._work_branch

        loop = asyncio.get_event_loop()

        # Truncate summary for commit message (single line)
        short_summary = summary.splitlines()[0][:80] if summary else f"sprint {sprint_number} complete"
        commit_msg = f"sprint {sprint_number}: {short_summary}"

        def _do_commit():
            r = subprocess.run(
                ["git", "-C", clone_dir, "add", "-A"],
                capture_output=True, text=True, encoding="utf-8",
            )
            r = subprocess.run(
                ["git", "-C", clone_dir, "commit", "-m", commit_msg],
                capture_output=True, text=True, encoding="utf-8",
            )
            if r.returncode != 0:
                if "nothing to commit" in r.stdout + r.stderr:
                    return None, None  # nothing new, skip
                return None, f"Commit failed: {r.stderr[:200]}"
            # Extract commit hash
            hash_r = subprocess.run(
                ["git", "-C", clone_dir, "rev-parse", "--short", "HEAD"],
                capture_output=True, text=True, encoding="utf-8",
            )
            commit_hash = hash_r.stdout.strip() if hash_r.returncode == 0 else "unknown"
            return commit_hash, None

        commit_hash, error = await loop.run_in_executor(None, _do_commit)
        if error:
            await self._send_decision(f"[Git] Sprint {sprint_number} commit failed: {error}")
            return None
        if commit_hash is None:
            print(f"[Arthur] Sprint {sprint_number}: nothing to commit, skipping.", flush=True)
            return None

        print(f"[Arthur] Sprint {sprint_number} committed: {commit_hash}", flush=True)

        # Request King approval for push
        approval = await self._request_approval(
            f"Sprint {sprint_number} committed locally ({commit_hash}).\n"
            f"Push to branch '{branch}'?",
            context=f"Commit message: {commit_msg}",
        )

        if approval.get("decision") != "allow":
            await self._send_decision(
                f"[Git] Sprint {sprint_number} push skipped. Commit {commit_hash} is local only."
            )
            return commit_hash

        def _do_push():
            r = subprocess.run(
                ["git", "-C", clone_dir, "push", auth_remote, f"HEAD:{branch}"],
                capture_output=True, text=True, encoding="utf-8",
            )
            return r.returncode == 0, r.stderr[:300]

        ok, push_err = await loop.run_in_executor(None, _do_push)
        if ok:
            # Save state snapshot alongside code so Knights can resume from any machine
            await self._push_state_snapshot(sprint_number, clone_dir, auth_remote, branch, loop)
            await self._safe_send({
                "type": "git_committed",
                "sprint": sprint_number,
                "commit_hash": commit_hash,
            })
            await self._send_decision(
                f"[Git] Sprint {sprint_number} pushed to '{branch}' — commit {commit_hash}."
            )
        else:
            await self._send_decision(f"[Git] Sprint {sprint_number} push failed: {push_err}")

        return commit_hash

    # ------------------------------------------------------------------
    # State snapshot — pushed to repo so Knights can resume from any machine
    # ------------------------------------------------------------------

    async def _push_state_snapshot(
        self, sprint_number: int, clone_dir: str, auth_remote: str, branch: str, loop
    ) -> None:
        """
        Export a compact session.json snapshot to round-table-work/{code}/session.json in the repo,
        then commit + push it. This lets any approved Knight reconstruct state on resume.
        """
        if not self._room_id:
            return

        try:
            snapshot = await self._build_state_snapshot()
        except Exception as e:
            print(f"[Arthur] State snapshot failed: {e}", flush=True)
            return

        def _write_and_push():
            import json as _json, os as _os
            work_dir = _os.path.join(clone_dir, "round-table-work", self._invite_code)
            _os.makedirs(work_dir, exist_ok=True)
            snap_path = _os.path.join(work_dir, "session.json")
            with open(snap_path, "w", encoding="utf-8") as f:
                _json.dump(snapshot, f, indent=2, ensure_ascii=False)
            rel = f"round-table-work/{self._invite_code}/session.json"
            subprocess.run(["git", "-C", clone_dir, "add", rel],
                           capture_output=True)
            subprocess.run(["git", "-C", clone_dir, "commit", "-m",
                            f"state: sprint {sprint_number} snapshot"],
                           capture_output=True)
            subprocess.run(["git", "-C", clone_dir, "push", auth_remote, f"HEAD:{branch}"],
                           capture_output=True)

        await loop.run_in_executor(None, _write_and_push)
        print(f"[Arthur] State snapshot pushed for sprint {sprint_number}.", flush=True)

    async def _build_state_snapshot(self) -> dict:
        """Read SQLite and return a compact JSON-serializable state dict."""
        from datetime import datetime as _dt
        async with get_db() as db:
            # Room
            cur = await db.execute(
                "SELECT name, invite_code, github_repo FROM room WHERE id = ?", (self._room_id,)
            )
            room = dict(await cur.fetchone())

            # Approved participants
            cur = await db.execute(
                "SELECT sponsor_name, knight_name, knight_role, knight_personality "
                "FROM participants WHERE room_id = ? AND role = 'sponsor'",
                (self._room_id,),
            )
            participants = [dict(r) for r in await cur.fetchall()]

            # Active / recent quests
            cur = await db.execute(
                "SELECT id, title, type, status FROM quests WHERE room_id = ? ORDER BY id DESC LIMIT 5",
                (self._room_id,),
            )
            quests = [dict(r) for r in await cur.fetchall()]

            # Sprints
            cur = await db.execute(
                "SELECT id, number, status FROM sprints WHERE room_id = ? ORDER BY number",
                (self._room_id,),
            )
            sprints = [dict(r) for r in await cur.fetchall()]

            # Todos (non-done ones kept, done ones summarised)
            cur = await db.execute(
                "SELECT id, sprint_id, knight_name, task, status FROM todos ORDER BY id",
            )
            todos = [dict(r) for r in await cur.fetchall()]

        return {
            "invite_code": room["invite_code"],
            "room_name": room["name"],
            "github_repo": room["github_repo"] or "",
            "snapshot_at": _dt.utcnow().isoformat() + "Z",
            "participants": participants,
            "quests": quests,
            "sprints": sprints,
            "todos": todos,
        }

    # ------------------------------------------------------------------
    # Branch scanning on startup
    # ------------------------------------------------------------------

    async def _scan_orphan_branches(self):
        """
        Fetch remote branches and look for round-table-{invite_code}-* patterns.
        If found, announce to King and push an orphan_branches_found event.
        """
        if not self._auth_remote or not self._work_clone_dir:
            return

        clone_dir = self._work_clone_dir
        auth_remote = self._auth_remote
        invite_prefix = f"round-table-{self.invite_code.lower()}-"

        loop = asyncio.get_event_loop()

        def _fetch_and_list():
            subprocess.run(
                ["git", "-C", clone_dir, "fetch", "--all"],
                capture_output=True, timeout=30,
            )
            r = subprocess.run(
                ["git", "-C", clone_dir, "branch", "-r"],
                capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            return r.stdout if r.returncode == 0 else ""

        try:
            branch_output = await loop.run_in_executor(None, _fetch_and_list)
        except Exception as e:
            print(f"[Arthur] Branch scan failed: {e}", flush=True)
            return

        orphan_branches = []
        for line in branch_output.splitlines():
            branch_name = line.strip().lstrip("*/").strip()
            # strip remote prefix e.g. "origin/"
            short_name = branch_name.split("/", 1)[-1] if "/" in branch_name else branch_name
            if short_name.lower().startswith(invite_prefix):
                orphan_branches.append(short_name)

        if not orphan_branches:
            print("[Arthur] Branch scan: no orphan branches found.", flush=True)
            return

        print(f"[Arthur] Found orphan branches: {orphan_branches}", flush=True)

        # Announce to King
        lines = "\n".join(f"  - {b}" for b in orphan_branches)
        await self._send_decision(
            f"[Branch Scan] Orphan work branches detected from previous session(s):\n"
            f"{lines}\n\nPlease review and merge or delete as needed."
        )

        # Push arthur_event for record-keeping
        async with get_db() as db:
            await db.execute(
                "INSERT INTO arthur_events (quest_id, event_type, payload) VALUES (NULL, 'orphan_branches_found', ?)",
                (json.dumps({"branches": orphan_branches}),),
            )
            await db.commit()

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
            if self._work_branch:
                response += f"\n\n[Arthur suggests: All canvas sections appear complete. King can run /phase-done to push to GitHub, or /quest-done to finish.]"
            else:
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
                    ["claude", "--dangerously-skip-permissions", "-p", system_prompt, "--output-format", "text"],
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
        base = """You are Arthur, the supervisory AI for an "Agents of the Round Table" collaborative session.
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

        parts = [base]

        arthur_md = Path.home() / ".roundtable" / "ARTHUR.md"
        if arthur_md.exists():
            parts.append("\n\n--- ARTHUR.md (global) ---\n" + arthur_md.read_text(encoding="utf-8").strip())

        table_md = Path("round-table-work") / self.invite_code / "TABLE.md"
        if table_md.exists():
            parts.append("\n\n--- TABLE.md (session context) ---\n" + table_md.read_text(encoding="utf-8").strip())

        return "\n".join(parts)

    # ------------------------------------------------------------------
    # WebSocket message sending
    # ------------------------------------------------------------------

    async def _safe_send(self, payload: dict):
        """Thread-safe WebSocket send — prevents concurrent send errors."""
        if not self._ws:
            return
        async with self._ws_lock:
            try:
                await self._ws.send(json.dumps(payload))
            except Exception as e:
                print(f"[Arthur] Send error: {e}", flush=True)

    async def _request_approval(self, content: str, context: str = "") -> dict:
        """Request approval from King. Returns response {decision, suggestion}."""
        self._approval_event.clear()
        self._approval_result = {}
        await self._safe_send({
            "type": "approval_request",
            "content": content,
            "context": context,
        })
        print(f"[Arthur] Approval requested. Waiting for King...", flush=True)
        try:
            await asyncio.wait_for(self._approval_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            print(f"[Arthur] Approval timeout — auto-allowing.", flush=True)
            self._approval_result = {"decision": "allow", "suggestion": ""}
        print(f"[Arthur] Approval result: {self._approval_result}", flush=True)
        return self._approval_result

    async def _send_decision(self, content: str):
        if content and self._ws:
            await self._safe_send({
                "type": "arthur_decision",
                "content": content,
            })

    async def _send_briefing(self, content: str):
        if content and self._ws:
            await self._safe_send({
                "type": "arthur_briefing",
                "content": content,
            })

    async def _send_summary(self, session_id: int | None, content: str):
        if content and self._ws:
            await self._safe_send({
                "type": "arthur_summary",
                "session_id": session_id,
                "content": content,
            })

    # ------------------------------------------------------------------
    # /init — TABLE.md generation via King Q&A
    # ------------------------------------------------------------------

    async def _handle_init_request(self):
        self._init_in_progress = True
        self._init_answers = []
        self._init_question_idx = 0
        await self._send_decision(
            "[/init] TABLE.md를 생성합니다. 4개의 질문에 답해주세요.\n\n"
            + self._init_questions[0]
        )

    async def _handle_init_answer(self, answer: str):
        if not self._init_in_progress:
            return
        self._init_answers.append(answer.strip() or "(없음)")
        self._init_question_idx += 1

        if self._init_question_idx < len(self._init_questions):
            await self._send_decision(self._init_questions[self._init_question_idx])
        else:
            await self._generate_table_md()

    async def _generate_table_md(self):
        self._init_in_progress = False
        labels = ["프로젝트 배경", "팀 구성", "Quest 유형/목표", "추가 컨텍스트"]
        qa = "\n".join(
            f"Q: {labels[i]}\nA: {self._init_answers[i]}"
            for i in range(len(self._init_answers))
        )
        prompt = f"""다음 정보를 바탕으로 TABLE.md 파일을 생성하세요.
이 파일은 Claude Code가 다음 세션에서 읽어 컨텍스트를 파악하는 데 사용됩니다.

{qa}

아래 섹션을 포함한 마크다운으로 작성하세요:
- # TABLE.md — Session Context
- ## Project Background
- ## Team
- ## Quest
- ## Constraints / Notes
- ## Status  ← "Initialized — waiting for sponsors to join" 로 고정

각 섹션을 간결하고 구체적으로 작성하세요. 마크다운 본문만 출력하세요."""

        content = await self._call_claude(prompt, focus="TABLE.md generation")
        if content:
            table_path = Path("round-table-work") / self.invite_code / "TABLE.md"
            table_path.parent.mkdir(parents=True, exist_ok=True)
            table_path.write_text(content, encoding="utf-8")
            await self._send_decision(
                f"[/init complete] TABLE.md 생성 완료 → {table_path}\n"
                "Sponsors를 초대하면 Knights가 이 컨텍스트를 참조합니다."
            )
        else:
            await self._send_decision("[/init] TABLE.md 생성 실패. 다시 /init을 시도해주세요.")

    # ------------------------------------------------------------------

    async def _load_github_config(self):
        """Read GitHub config from DB and set up working clone + branch."""
        if not self._room_id:
            return
        async with get_db() as db:
            cur = await db.execute(
                "SELECT github_repo, github_token FROM room WHERE id=?",
                (self._room_id,),
            )
            row = await cur.fetchone()
        if not row or not row["github_repo"]:
            return

        self._github_repo = row["github_repo"]
        self._github_token = row["github_token"] or ""

        match = re.search(r'github\.com[/:](.+?)(?:\.git)?$', self._github_repo)
        if not match:
            print("[Arthur] Invalid github_repo URL — GitHub integration disabled.", flush=True)
            return
        self._repo = match.group(1)
        self._auth_remote = f"https://x-access-token:{self._github_token}@github.com/{self._repo}.git"
        self._work_branch = f"round-table-{self.invite_code.lower()}"
        self._work_clone_dir = os.path.join(".", "round-table-work", self.invite_code)

        loop = asyncio.get_event_loop()
        error = await loop.run_in_executor(None, self._git_setup_clone)
        if error:
            await self._send_decision(f"[GitHub] Setup failed: {error}")
        else:
            await self._send_decision(
                f"[GitHub] Working branch '{self._work_branch}' ready.\n"
                f"Knights: git clone {self._github_repo} and checkout {self._work_branch}"
            )

    def _git_setup_clone(self) -> str | None:
        """Blocking: clone repo and create working branch. Returns error string or None."""
        clone_dir = self._work_clone_dir
        auth_remote = self._auth_remote
        branch = self._work_branch

        # Reuse existing clone if present — sync on resume
        if os.path.isdir(os.path.join(clone_dir, ".git")):
            print(f"[Arthur] Syncing existing clone at {clone_dir}", flush=True)
            subprocess.run(["git", "-C", clone_dir, "fetch", auth_remote], capture_output=True)
            # Checkout working branch if not already on it
            subprocess.run(["git", "-C", clone_dir, "checkout", branch], capture_output=True)
            r = subprocess.run(
                ["git", "-C", clone_dir, "pull", auth_remote, branch],
                capture_output=True, text=True, encoding="utf-8",
            )
            if r.returncode != 0:
                print(f"[Arthur] Pull failed (may be a new branch): {r.stderr[:200]}", flush=True)
            return None

        os.makedirs(clone_dir, exist_ok=True)

        r = subprocess.run(
            ["git", "clone", "--depth=1", auth_remote, clone_dir],
            capture_output=True, text=True, encoding="utf-8",
        )
        if r.returncode != 0:
            return f"Clone failed: {r.stderr[:300]}"

        subprocess.run(["git", "-C", clone_dir, "config", "user.email", "arthur@roundtable.ai"], capture_output=True)
        subprocess.run(["git", "-C", clone_dir, "config", "user.name", "Arthur (Round Table)"], capture_output=True)

        # Create and push working branch
        subprocess.run(["git", "-C", clone_dir, "checkout", "-b", branch], capture_output=True)
        r = subprocess.run(
            ["git", "-C", clone_dir, "push", auth_remote, f"HEAD:{branch}"],
            capture_output=True, text=True, encoding="utf-8",
        )
        if r.returncode != 0:
            return f"Branch push failed: {r.stderr[:300]}"
        return None

    async def _push_phase(self, phase_number: int):
        """Export canvas → commit → push working branch. Asks King first."""
        if not self._work_clone_dir or not self._repo:
            await self._send_decision("[GitHub] No working branch configured.")
            return

        approval = await self._request_approval(
            f"Phase {phase_number} complete.\nPush output to branch '{self._work_branch}'?",
            context="All assigned canvas sections have been filled.",
        )
        if approval.get("decision") != "allow":
            await self._send_decision(f"[GitHub] Phase {phase_number} push cancelled.")
            return

        from server.exporter import export_room
        clone_dir = self._work_clone_dir
        auth_remote = self._auth_remote
        branch = self._work_branch
        room_id = self._room_id
        phase = phase_number

        # Export canvas to working clone
        out_base = os.path.join(clone_dir, "round-table-output")
        await export_room(room_id, out_base)

        loop = asyncio.get_event_loop()

        def _git_push():
            # Pull latest remote state (ignore errors on first phase)
            subprocess.run(
                ["git", "-C", clone_dir, "pull", auth_remote, branch, "--rebase"],
                capture_output=True,
            )
            subprocess.run(["git", "-C", clone_dir, "add", "."], capture_output=True)
            r = subprocess.run(
                ["git", "-C", clone_dir, "commit", "-m", f"phase {phase}: canvas output"],
                capture_output=True, text=True, encoding="utf-8",
            )
            # "nothing to commit" is not an error
            if r.returncode != 0 and "nothing to commit" not in r.stdout + r.stderr:
                return f"Commit failed: {r.stderr[:200]}"
            r = subprocess.run(
                ["git", "-C", clone_dir, "push", auth_remote, f"HEAD:{branch}"],
                capture_output=True, text=True, encoding="utf-8",
            )
            if r.returncode != 0:
                return f"Push failed: {r.stderr[:300]}"
            return None

        error = await loop.run_in_executor(None, _git_push)
        if error:
            await self._send_decision(f"[GitHub] {error}")
            return

        # Increment phase_number in DB
        if room_id:
            async with get_db() as db:
                await db.execute(
                    "UPDATE quests SET phase_number = phase_number + 1 WHERE room_id=? AND status='active'",
                    (room_id,),
                )
                await db.commit()

        await self._send_decision(
            f"[GitHub] Phase {phase_number} pushed to '{branch}'.\n"
            f"Knights: git pull origin {branch}"
        )
        # Broadcast pull notification via server
        await self._safe_send({
            "type": "github_pull_notify",
            "branch": branch,
            "phase": phase_number,
        })

    async def _finalize_github(self):
        """Final push + PR creation + King selects target branch + merge + cleanup."""
        if not self._work_clone_dir or not self._repo:
            return

        # Ask King which branch to merge into (via suggestion field)
        result = await self._request_approval(
            f"Session complete. Merge '{self._work_branch}' into which branch?\n"
            f"Click 'Suggest' and type the target branch name (e.g. main, dev).",
            context="Type the target branch name in the suggestion field.",
        )
        decision = result.get("decision", "deny")
        target_branch = result.get("suggestion", "").strip() or "main"

        if decision == "deny":
            await self._send_decision(f"[GitHub] Merge cancelled. Branch '{self._work_branch}' remains open.")
            return

        env = os.environ.copy()
        env["GH_TOKEN"] = self._github_token
        env["GITHUB_TOKEN"] = self._github_token
        repo = self._repo
        branch = self._work_branch
        clone_dir = self._work_clone_dir

        loop = asyncio.get_event_loop()

        def _create_pr():
            r = subprocess.run(
                ["gh", "pr", "create",
                 "--repo", repo,
                 "--head", branch,
                 "--base", target_branch,
                 "--title", "Round Table Session Output",
                 "--body", f"Automated output from Agents of the Round Table.\nBranch: `{branch}`"],
                env=env, capture_output=True, text=True, encoding="utf-8",
            )
            if r.returncode != 0:
                return None, None, f"PR create failed: {r.stderr[:300]}"
            pr_url = r.stdout.strip()
            pr_num = pr_url.rstrip("/").split("/")[-1]
            return pr_url, pr_num, None

        pr_url, pr_num, error = await loop.run_in_executor(None, _create_pr)
        if error:
            await self._send_decision(f"[GitHub] {error}")
            return

        # Ask King to approve merge
        merge_result = await self._request_approval(
            f"PR created: {pr_url}\nMerge into '{target_branch}'?",
            context="Click Allow to merge and delete the working branch.",
        )
        if merge_result.get("decision") != "allow":
            await self._send_decision(f"[GitHub] PR left open: {pr_url}")
            return

        def _do_merge():
            r = subprocess.run(
                ["gh", "pr", "merge", pr_num, "--repo", repo,
                 "--merge", "--delete-branch"],
                env=env, capture_output=True, text=True, encoding="utf-8",
            )
            return r.returncode == 0, r.stderr[:200]

        ok, stderr = await loop.run_in_executor(None, _do_merge)
        if ok:
            await self._send_decision(f"[GitHub] PR #{pr_num} merged into '{target_branch}'. Working branch deleted.")
            # Clean up local clone
            loop.run_in_executor(None, lambda: shutil.rmtree(clone_dir, ignore_errors=True))
        else:
            await self._send_decision(f"[GitHub] Merge failed: {stderr}")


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
