import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime

import aiosqlite
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from pydantic import BaseModel

from server.db import init_db, get_db
from server.canvas import append_canvas, get_canvas_summary, get_canvas_history, get_section_owner
from server.exporter import export_room

# Set by CLI at startup; controls where /dissolve and /quest-done write files
OUTPUT_BASE: str = "./output"
GITHUB_REPO: str = ""
GITHUB_TOKEN: str = ""


# ---------------------------------------------------------------------------
# Connection manager
# ---------------------------------------------------------------------------

class ConnectionManager:
    def __init__(self):
        # participant_id → WebSocket
        self._connections: dict[int, WebSocket] = {}
        # participant_id → room_id (for fast lookup)
        self._room_map: dict[int, int] = {}

    async def connect(self, participant_id: int, room_id: int, ws: WebSocket):
        await ws.accept()
        self._connections[participant_id] = ws
        self._room_map[participant_id] = room_id

    def disconnect(self, participant_id: int):
        self._connections.pop(participant_id, None)
        self._room_map.pop(participant_id, None)

    async def send(self, participant_id: int, message: dict):
        ws = self._connections.get(participant_id)
        if ws:
            await ws.send_json(message)

    async def broadcast(self, room_id: int, message: dict, exclude: int | None = None):
        targets = [
            (pid, ws)
            for pid, ws in self._connections.items()
            if self._room_map.get(pid) == room_id and pid != exclude
        ]
        await asyncio.gather(
            *(ws.send_json(message) for _, ws in targets),
            return_exceptions=True,
        )

    def participants_in_room(self, room_id: int) -> list[int]:
        return [pid for pid, rid in self._room_map.items() if rid == room_id]


manager = ConnectionManager()

# per-room pause state (awaiting approval)
_room_paused: dict[int, bool] = {}

# pending sponsor join approvals: participant_id → asyncio.Event
_pending_joins: dict[int, asyncio.Event] = {}
_join_decisions: dict[int, bool] = {}   # True = allow, False = deny

# knight subprocess participant_id → sponsor TUI participant_id (populated on first stream_start)
_knight_tui_cache: dict[int, int | None] = {}

# active quest timer tasks: quest_id → asyncio.Task
_quest_timers: dict[int, asyncio.Task] = {}


async def _find_sponsor_tui(room_id: int, knight_participant_id: int) -> int | None:
    """Return the TUI participant_id for the Sponsor who owns the given Knight subprocess."""
    async with get_db() as db:
        cur = await db.execute(
            "SELECT sponsor_name FROM participants WHERE id = ?",
            (knight_participant_id,),
        )
        row = await cur.fetchone()
        if not row:
            return None
        sponsor_name = row["sponsor_name"]
        cur = await db.execute(
            """SELECT id FROM participants
               WHERE room_id = ? AND sponsor_name = ? AND knight_name IS NULL
                 AND role = 'sponsor' AND left_at IS NULL""",
            (room_id, sponsor_name),
        )
        row = await cur.fetchone()
    if row and row["id"] in manager._connections:
        return row["id"]
    return None


async def _find_king(room_id: int) -> int | None:
    async with get_db() as db:
        cur = await db.execute(
            "SELECT id FROM participants WHERE room_id = ? AND role = 'king' AND left_at IS NULL",
            (room_id,),
        )
        row = await cur.fetchone()
    if row and row["id"] in manager._connections:
        return row["id"]
    return None


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Agents of the Round Table", lifespan=lifespan)


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

class CreateRoomRequest(BaseModel):
    name: str


@app.post("/rooms")
async def create_room(req: CreateRoomRequest):
    invite_code = secrets.token_urlsafe(6).upper()
    async with get_db() as db:
        cursor = await db.execute(
            "INSERT INTO room (name, invite_code) VALUES (?, ?)",
            (req.name, invite_code),
        )
        await db.commit()
        room_id = cursor.lastrowid
    return {"room_id": room_id, "invite_code": invite_code}


@app.get("/rooms/{invite_code}/knights")
async def get_room_knights(invite_code: str):
    async with get_db() as db:
        cur = await db.execute(
            "SELECT * FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code,),
        )
        room = await cur.fetchone()
        if not room:
            raise HTTPException(404, "Room not found")
        cur2 = await db.execute(
            "SELECT knight_name FROM participants WHERE room_id = ? AND left_at IS NULL AND knight_name IS NOT NULL",
            (room["id"],),
        )
        rows = await cur2.fetchall()
    return {"knights": [r["knight_name"] for r in rows]}


@app.get("/rooms/{invite_code}")
async def get_room(invite_code: str):
    async with get_db() as db:
        cur = await db.execute(
            "SELECT * FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code,),
        )
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Room not found")
    return dict(row)


@app.get("/rooms/{invite_code}/sprints")
async def get_room_sprints(invite_code: str):
    async with get_db() as db:
        cur = await db.execute(
            "SELECT * FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code,),
        )
        room = await cur.fetchone()
        if not room:
            raise HTTPException(404, "Room not found")
        room_id = room["id"]

        cur2 = await db.execute(
            "SELECT id, number, status, created_at, started_at FROM sprints WHERE room_id = ? ORDER BY number",
            (room_id,),
        )
        sprints = [dict(r) for r in await cur2.fetchall()]

        current = next((s for s in reversed(sprints) if s["status"] == "active"), None)
        if current is None and sprints:
            current = sprints[-1]

        todos = []
        if current:
            cur3 = await db.execute(
                "SELECT id, knight_name, task, status, assigned_at, started_at, done_at FROM todos WHERE sprint_id = ?",
                (current["id"],),
            )
            todos = [dict(r) for r in await cur3.fetchall()]

    return {"sprints": sprints, "current": current, "todos": todos}


@app.get("/rooms/{invite_code}/todos")
async def get_room_todos(invite_code: str):
    async with get_db() as db:
        cur = await db.execute(
            "SELECT * FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code,),
        )
        room = await cur.fetchone()
        if not room:
            raise HTTPException(404, "Room not found")
        room_id = room["id"]

        # find active sprint
        cur2 = await db.execute(
            "SELECT id FROM sprints WHERE room_id = ? AND status = 'active' ORDER BY number DESC LIMIT 1",
            (room_id,),
        )
        sprint = await cur2.fetchone()
        if not sprint:
            return {"todos": []}

        cur3 = await db.execute(
            "SELECT id, knight_name, task, status, assigned_at, started_at, done_at FROM todos WHERE sprint_id = ?",
            (sprint["id"],),
        )
        todos = [dict(r) for r in await cur3.fetchall()]

    return {"todos": todos}


# ---------------------------------------------------------------------------
# WebSocket — /ws/{invite_code}
#
# The client must send a join packet as the first message upon connecting.
#
# join (King):
#   { "type": "join", "role": "king", "sponsor_name": "GwangHo" }
#
# join (Sponsor):
#   { "type": "join", "role": "sponsor", "sponsor_name": "Alice",
#     "knight_name": "Merlin", "knight_role": "backend", "knight_personality": "..." }
#
# subsequent messages:
#   { "type": "knight_message", "content": "..." }
#   { "type": "whisper", "target_knight": "Merlin", "content": "..." }
#   { "type": "briefing_request" }
#   { "type": "quest", "title": "...", "description": "...", "quest_type": "coding" }
#   { "type": "dissolve" }
# ---------------------------------------------------------------------------

@app.websocket("/ws/{invite_code}")
async def websocket_endpoint(ws: WebSocket, invite_code: str):
    import traceback as _tb
    try:
        await _websocket_handler(ws, invite_code)
    except Exception as exc:
        print(f"[WS ERROR] {type(exc).__name__}: {exc}", flush=True)
        _tb.print_exc()


async def _websocket_handler(ws: WebSocket, invite_code: str):
    # accept first — close is only possible after accept
    await ws.accept()

    async with get_db() as db:
        cur = await db.execute(
            "SELECT * FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code,),
        )
        room = await cur.fetchone()
        if not room:
            await ws.close(code=4004, reason="Room not found")
            return
        room_id = room["id"]

        # --- wait for join packet ---
        try:
            raw = await ws.receive_json()
        except Exception:
            return

        if raw.get("type") != "join":
            await ws.close(code=4000, reason="First message must be join")
            return

        role = raw.get("role")
        if role not in ("king", "sponsor", "arthur"):
            await ws.close(code=4000, reason="Invalid role")
            return

        sponsor_name = raw.get("sponsor_name", "Arthur" if role == "arthur" else "Unknown")
        knight_name = raw.get("knight_name") if role == "sponsor" else None
        knight_role = raw.get("knight_role") if role == "sponsor" else None
        knight_personality = raw.get("knight_personality") if role == "sponsor" else None

        # auto-handle duplicate Knight names: Merlin → Merlin_2 → Merlin_3
        if knight_name:
            cur = await db.execute(
                "SELECT knight_name FROM participants WHERE room_id = ? AND left_at IS NULL",
                (room_id,),
            )
            existing_names = {row["knight_name"] for row in await cur.fetchall() if row["knight_name"]}
            if knight_name in existing_names:
                suffix = 2
                while f"{knight_name}_{suffix}" in existing_names:
                    suffix += 1
                knight_name = f"{knight_name}_{suffix}"

        cursor = await db.execute(
            """INSERT INTO participants
               (room_id, role, sponsor_name, knight_name, knight_role, knight_personality)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (room_id, role, sponsor_name, knight_name, knight_role, knight_personality),
        )
        await db.commit()
        participant_id = cursor.lastrowid

    # Register in ConnectionManager directly without accept (already accepted above)
    manager._connections[participant_id] = ws
    manager._room_map[participant_id] = room_id

    if role == "arthur":
        label = "Arthur"
    elif role == "king":
        label = f"King({sponsor_name})"
    elif knight_name:
        label = knight_name
    else:
        label = f"Sponsor({sponsor_name})"
    print(f"[+] {label} joined room {room_id}", flush=True)

    # ── Block late joins when a quest is already active ─────────────────
    if role == "sponsor" and not knight_name:
        async with get_db() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            active_quest_row = await cur.fetchone()
        if active_quest_row:
            await manager.send(participant_id, {
                "type": "join_denied",
                "content": "A quest is already in progress. New participants cannot join mid-quest.",
            })
            manager.disconnect(participant_id)
            await ws.close(code=4003, reason="Quest already active")
            return

    # ── Sponsor approval gate ───────────────────────────────────────────
    # Only TUI connections (sponsor without knight_name) need King approval.
    # Knight subprocesses carry knight_name and are pre-authorised.
    if role == "sponsor" and not knight_name:
        king_pid = await _find_king(room_id)
        if king_pid is not None:
            event = asyncio.Event()
            _pending_joins[participant_id] = event
            await manager.send(participant_id, {
                "type": "join_pending",
                "content": "The King is appointing knights. Please wait...",
            })
            await manager.send(king_pid, {
                "type": "pending_join",
                "participant_id": participant_id,
                "sponsor_name": sponsor_name,
            })
            try:
                await asyncio.wait_for(event.wait(), timeout=120)
            except asyncio.TimeoutError:
                _join_decisions[participant_id] = False
            allowed = _join_decisions.pop(participant_id, True)
            _pending_joins.pop(participant_id, None)
            if not allowed:
                await manager.send(participant_id, {
                    "type": "join_denied",
                    "content": "The King has denied your entry.",
                })
                manager.disconnect(participant_id)
                await ws.close(code=4003, reason="Denied by King")
                return
            await manager.send(participant_id, {"type": "join_approved"})
    # ────────────────────────────────────────────────────────────────────

    # broadcast entry notification
    await _log_and_broadcast(
        room_id=room_id,
        participant_id=participant_id,
        label=label,
        log_type="system",
        content=f"{label} joined.",
        session_id=None,
    )
    await _broadcast_participants(room_id)

    # Send room_info (GitHub repo) to Knight on join
    if knight_name and GITHUB_REPO:
        await ws.send_json({"type": "room_info", "github_repo": GITHUB_REPO})

    # Send current canvas state when Knight connects (prevent timing issues)
    if knight_name:
        async with get_db() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            active_quest = await cur.fetchone()
        if active_quest:
            from server.canvas import get_canvas_summary
            canvas = await get_canvas_summary(active_quest["id"])
            if canvas:
                await ws.send_json({"type": "canvas_update", "canvas": canvas})
            # also send the Knight's own assigned sections
            assigned = [e["section"] for e in canvas if knight_name in (e.get("content") or "")]
            if assigned:
                await ws.send_json({
                    "type": "canvas_assigned",
                    "sections": assigned,
                })

        # Re-send pending/in_progress todo on reconnect so Knight knows their task
        async with get_db() as db:
            cur = await db.execute(
                """SELECT t.id, t.task, t.sprint_id, s.number as sprint_number
                   FROM todos t
                   JOIN sprints s ON s.id = t.sprint_id
                   WHERE t.knight_name = ? AND t.status IN ('pending', 'in_progress')
                   AND s.room_id = ? AND s.status IN ('active', 'planning')
                   ORDER BY t.id DESC LIMIT 1""",
                (knight_name, room_id),
            )
            pending_todo = await cur.fetchone()
        if pending_todo:
            await ws.send_json({
                "type": "todo_assign",
                "knight_name": knight_name,
                "todo_id": pending_todo["id"],
                "task": pending_todo["task"],
                "sprint_id": pending_todo["sprint_id"],
                "sprint_number": pending_todo["sprint_number"],
                "resumed": True,
            })

    try:
        while True:
            data = await ws.receive_json()
            await _handle_message(
                db_factory=get_db,
                room_id=room_id,
                participant_id=participant_id,
                label=label,
                role=role,
                data=data,
            )
    except (WebSocketDisconnect, RuntimeError):
        manager.disconnect(participant_id)
        _knight_tui_cache.pop(participant_id, None)
        async with get_db() as db:
            await db.execute(
                "UPDATE participants SET left_at = datetime('now') WHERE id = ?",
                (participant_id,),
            )
            await db.commit()
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label=label,
            log_type="system",
            content=f"{label} has left.",
            session_id=None,
        )
        await _broadcast_participants(room_id)
        print(f"[-] {label} left room {room_id}", flush=True)

        # If King disconnects without dissolving, pause session and notify everyone
        if role == "king":
            await manager.broadcast(room_id, {
                "type": "king_disconnected",
                "content": (
                    f"King has disconnected. Session is paused.\n"
                    f"King: run `rdt resume {invite_code}` to reconnect."
                ),
            })


# ---------------------------------------------------------------------------
# Message handler
# ---------------------------------------------------------------------------

async def _handle_message(
    db_factory,
    room_id: int,
    participant_id: int,
    label: str,
    role: str,
    data: dict,
):
    msg_type = data.get("type")

    if msg_type == "knight_stream_start":
        if participant_id not in _knight_tui_cache:
            _knight_tui_cache[participant_id] = await _find_sponsor_tui(room_id, participant_id)
        tui_pid = _knight_tui_cache.get(participant_id)
        if tui_pid:
            await manager.send(tui_pid, {"type": "knight_stream_start", "from": label})
        return

    elif msg_type == "knight_stream_chunk":
        tui_pid = _knight_tui_cache.get(participant_id)
        if tui_pid:
            await manager.send(tui_pid, {
                "type": "knight_stream_chunk",
                "from": label,
                "chunk": data.get("chunk", ""),
            })
        return

    elif msg_type == "knight_stream_end":
        tui_pid = _knight_tui_cache.get(participant_id)
        if tui_pid:
            await manager.send(tui_pid, {"type": "knight_stream_end", "from": label})
        return

    if msg_type == "knight_message":
        session_id = await _get_active_session(room_id)
        content = data.get("content", "")
        # Log only — do not broadcast to room (Knights work silently)
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
                   VALUES (?, 'knight_message', ?, ?, ?)""",
                (session_id, participant_id, label, content),
            )
            await db.commit()
        # detect role proposal keywords → Arthur event
        if any(kw in content for kw in ["I'll take", "I'll handle", "my role is", "I'll do it"]):
            await _push_arthur_event(room_id, "role_proposal", {
                "knight": label,
                "content": content,
            })

    elif msg_type == "knight_stop" and role == "sponsor":
        # Sponsor TUI requests Knight subprocess to stop
        knight_pid = next(
            (kpid for kpid, tpid in _knight_tui_cache.items() if tpid == participant_id),
            None,
        )
        if knight_pid:
            await manager.send(knight_pid, {"type": "knight_stop"})

    elif msg_type == "whisper":
        # Whisper: delivered only to a specific Knight, but recorded in the log
        target_knight = data.get("target_knight")
        content = data.get("content", "")
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM participants WHERE room_id = ? AND knight_name = ? AND left_at IS NULL",
                (room_id, target_knight),
            )
            target_row = await cur.fetchone()
        if target_row:
            target_id = target_row["id"]
            msg = {
                "type": "whisper",
                "from": label,
                "to": target_knight,
                "content": content,
            }
            await manager.send(target_id, msg)
            async with db_factory() as db:
                session_id = await _get_active_session(room_id)
                await db.execute(
                    """INSERT INTO messages (session_id, log_type, sender_id, sender_label, target_id, content)
                       VALUES (?, 'whisper', ?, ?, ?, ?)""",
                    (session_id, participant_id, label, target_id, content),
                )
                await db.commit()

    elif msg_type == "briefing_request":
        await _push_arthur_event(room_id, "briefing_request", {"requester": label})

    elif msg_type == "quest" and role == "king":
        time_limit = data.get("time_limit_seconds")
        async with db_factory() as db:
            cursor = await db.execute(
                """INSERT INTO quests (room_id, title, description, type, status, time_limit_seconds)
                   VALUES (?, ?, ?, ?, 'active', ?)""",
                (room_id, data["title"], data["description"], data["quest_type"], time_limit),
            )
            quest_id = cursor.lastrowid
            s_cursor = await db.execute(
                "INSERT INTO sessions (quest_id, type) VALUES (?, 'conversation')",
                (quest_id,),
            )
            session_id = s_cursor.lastrowid
            await db.commit()

        time_note = f" (⏱ {_fmt_seconds(time_limit)})" if time_limit else ""
        quest_notice = f"Quest issued: [{data['quest_type']}] {data['title']}{time_note} — Arthur is reviewing..."
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
                   VALUES (?, 'system', ?, ?, ?)""",
                (session_id, participant_id, label, quest_notice),
            )
            await db.commit()
        await _broadcast_tui(room_id, {
            "type": "system",
            "from": label,
            "content": quest_notice,
            "ts": datetime.utcnow().isoformat(),
        })
        await _push_arthur_event(room_id, "role_proposal", {
            "trigger": "quest_started",
            "quest_id": quest_id,
            "title": data["title"],
            "description": data.get("description", ""),
            "type": data["quest_type"],
        })
        await _push_arthur_event(room_id, "sprint_planning", {
            "quest_id": quest_id,
            "title": data["title"],
            "description": data.get("description", ""),
            "type": data["quest_type"],
        })

        if time_limit:
            task = asyncio.create_task(_quest_timer(room_id, quest_id, time_limit))
            _quest_timers[quest_id] = task

    elif msg_type == "arthur_decision" and role == "arthur":
        session_id = await _get_active_session(room_id)
        content = data.get("content", "")
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label="Arthur",
            log_type="arthur_decision",
            content=content,
            session_id=session_id,
        )

    elif msg_type == "arthur_briefing" and role == "arthur":
        session_id = await _get_active_session(room_id)
        content = data.get("content", "")
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label="Arthur",
            log_type="arthur_decision",
            content=f"[Briefing] {content}",
            session_id=session_id,
        )

    elif msg_type == "arthur_summary" and role == "arthur":
        # save session-end summary
        session_id = data.get("session_id")
        summary = data.get("content", "")
        if session_id:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE sessions SET summary = ?, status = 'closed', closed_at = datetime('now') WHERE id = ?",
                    (summary, session_id),
                )
                await db.commit()
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label="Arthur",
            log_type="arthur_summary",
            content=summary,
            session_id=session_id,
        )

    elif msg_type == "canvas_write" and role in ("sponsor", "arthur"):
        # add content to a Canvas section
        section = data.get("section", "")
        content = data.get("content", "")
        if not section or not content:
            return

        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            quest = await cur.fetchone()
        if not quest:
            return

        # Arthur writing directly is auto-approved; Knight writes are pending
        is_arthur = role == "arthur"
        canvas_id = await append_canvas(
            quest_id=quest["id"],
            section=section,
            content=content,
            author_id=participant_id,
            approved_by_arthur=is_arthur,
        )

        if not is_arthur:
            # detect overwrite (if content already exists in the same section)
            async with db_factory() as db:
                cur = await db.execute(
                    "SELECT COUNT(*) FROM canvas WHERE quest_id=? AND section=? AND id!=?",
                    (quest["id"], section, canvas_id),
                )
                row = await cur.fetchone()
                existing = row[0] > 0

            if existing:
                await _push_arthur_event(room_id, "canvas_overwrite", {
                    "canvas_id": canvas_id,
                    "knight": label,
                    "section": section,
                })

            # section ownership violation check
            owner = await get_section_owner(quest["id"], section)
            if owner and owner != label:
                await _push_arthur_event(room_id, "conflict_detected", {
                    "type": "section_violation",
                    "section": section,
                    "assigned_owner": owner,
                    "actual_writer": label,
                })

        # log change history + broadcast
        session_id = await _get_active_session(room_id)
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label=label,
            log_type="canvas_change",
            content=f"[{section}] {content[:80]}",
            session_id=session_id,
        )
        # broadcast full latest Canvas state
        summary = await get_canvas_summary(quest["id"])
        await manager.broadcast(room_id, {
            "type": "canvas_update",
            "canvas": summary,
        })

    elif msg_type == "approval_request" and role == "arthur":
        content = data.get("content", "")
        context = data.get("context", "")
        async with db_factory() as db:
            cur = await db.execute(
                "INSERT INTO approvals (room_id, content, context) VALUES (?, ?, ?)",
                (room_id, content, context),
            )
            approval_id = cur.lastrowid
            await db.commit()
        _room_paused[room_id] = True
        await manager.broadcast(room_id, {
            "type": "pause",
            "approval_id": approval_id,
            "content": content,
            "context": context,
        })

    elif msg_type == "approval_response" and role == "king":
        approval_id = data.get("approval_id")
        decision = data.get("decision", "allow")   # allow | deny | partial
        suggestion = data.get("suggestion", "")
        status_map = {"allow": "approved", "deny": "denied", "partial": "modified"}
        if approval_id:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE approvals SET status=?, king_response=?, resolved_at=datetime('now') WHERE id=?",
                    (status_map.get(decision, "approved"), suggestion, approval_id),
                )
                await db.commit()
        _room_paused[room_id] = False
        await manager.broadcast(room_id, {
            "type": "resume",
            "approval_id": approval_id,
            "decision": decision,
            "suggestion": suggestion,
        })

    elif msg_type == "dissolve" and role == "king":
        async with db_factory() as db:
            await db.execute(
                "UPDATE room SET dissolved_at = datetime('now') WHERE id = ?",
                (room_id,),
            )
            cur = await db.execute("SELECT invite_code FROM room WHERE id = ?", (room_id,))
            room_row = await cur.fetchone()
            await db.commit()

        invite_code = room_row["invite_code"] if room_row else "unknown"

        # Export before broadcasting dissolve
        created = await export_room(room_id, OUTPUT_BASE)
        if created:
            print(f"\n[Export] {len(created)} files saved:", flush=True)
            for f in created:
                print(f"  {f}", flush=True)

        await manager.broadcast(room_id, {
            "type": "room_dissolved",
            "content": f"The Round Table is dissolved. {len(created)} files exported to {OUTPUT_BASE}/",
        })

        # Notify Arthur to finalize GitHub (final push + PR + merge)
        if GITHUB_REPO:
            await _notify_arthur_github_finalize(room_id)

    elif msg_type == "quest_done" and role == "king":
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            quest = await cur.fetchone()
        if not quest:
            return
        # Cancel any running timer for this quest
        if quest["id"] in _quest_timers:
            _quest_timers.pop(quest["id"]).cancel()
        session_id = await _get_active_session(room_id)
        await _push_arthur_event(room_id, "session_closed", {
            "reason": "king_done",
            "session_id": session_id,
        })
        async with db_factory() as db:
            await db.execute(
                "UPDATE quests SET status='done', completed_at=datetime('now') WHERE id=?",
                (quest["id"],),
            )
            await db.commit()
        created = await export_room(room_id, OUTPUT_BASE)
        await manager.broadcast(room_id, {
            "type": "system",
            "content": f"✅ Quest marked complete by King. {len(created)} files exported to {OUTPUT_BASE}/",
        })

        # Notify Arthur to finalize GitHub (final push + PR + merge)
        if GITHUB_REPO:
            await _notify_arthur_github_finalize(room_id)

    elif msg_type == "phase_done" and role == "king":
        # King manually declares current phase complete → notify Arthur
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT phase_number FROM quests WHERE room_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            quest = await cur.fetchone()
        phase_num = quest["phase_number"] if quest else 1
        arthur_pid = await _get_arthur_pid(room_id)
        if arthur_pid:
            await manager.send(arthur_pid, {
                "type": "phase_push_request",
                "phase_number": phase_num,
            })
        await _log_and_broadcast(
            room_id=room_id, participant_id=participant_id, label=label,
            log_type="system", content=f"Phase {phase_num} marked done by King — Arthur is preparing push...",
            session_id=await _get_active_session(room_id),
        )

    elif msg_type == "init_request" and role == "king":
        arthur_pid = await _get_arthur_pid(room_id)
        if arthur_pid:
            await manager.send(arthur_pid, {"type": "init_request"})

    elif msg_type == "init_answer" and role == "king":
        arthur_pid = await _get_arthur_pid(room_id)
        if arthur_pid:
            await manager.send(arthur_pid, {
                "type": "init_answer",
                "content": data.get("content", ""),
            })

    elif msg_type == "github_pull_notify" and role == "arthur":
        # Arthur signals phase push complete → broadcast to all Knights
        branch = data.get("branch", "")
        phase = data.get("phase", 1)
        await manager.broadcast(room_id, {
            "type": "github_pull_notify",
            "branch": branch,
            "phase": phase,
        })

    elif msg_type == "canvas_history_request":
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            quest = await cur.fetchone()
        if not quest:
            return
        history = await get_canvas_history(quest["id"])
        await manager.send(participant_id, {
            "type": "canvas_history",
            "history": history,
        })

    elif msg_type == "human_chat" and role in ("king", "sponsor"):
        content = data.get("content", "")
        if not content:
            return
        session_id = await _get_active_session(room_id)
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
                   VALUES (?, 'human_chat', ?, ?, ?)""",
                (session_id, participant_id, label, content),
            )
            await db.commit()
        await manager.broadcast(room_id, {
            "type": "human_chat",
            "from": label,
            "content": content,
            "ts": datetime.utcnow().isoformat(),
        })

    elif msg_type == "join_approval" and role == "king":
        target_pid = data.get("participant_id")
        decision = data.get("decision", "allow")
        event = _pending_joins.get(target_pid)
        if event:
            _join_decisions[target_pid] = (decision == "allow")
            event.set()

    elif msg_type == "human_dm" and role in ("king", "sponsor"):
        target_name = data.get("target", "")
        content = data.get("content", "")
        if not content or not target_name:
            return
        async with db_factory() as db:
            if target_name.lower() == "king":
                cur = await db.execute(
                    "SELECT id FROM participants WHERE room_id=? AND role='king' AND left_at IS NULL",
                    (room_id,),
                )
            else:
                cur = await db.execute(
                    """SELECT id FROM participants
                       WHERE room_id=? AND role='sponsor' AND sponsor_name=?
                       AND knight_name IS NULL AND left_at IS NULL""",
                    (room_id, target_name),
                )
            target_row = await cur.fetchone()
        if not target_row:
            return
        msg = {
            "type": "human_dm",
            "from": label,
            "to": target_name,
            "content": content,
            "ts": datetime.utcnow().isoformat(),
        }
        await manager.send(target_row["id"], msg)
        session_id = await _get_active_session(room_id)
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, target_id, content)
                   VALUES (?, 'human_dm', ?, ?, ?, ?)""",
                (session_id, participant_id, label, target_row["id"], content),
            )
            await db.commit()

    elif msg_type == "todo_done":
        knight_name_td = data.get("knight_name", label)
        todo_id = data.get("todo_id")
        summary_td = data.get("summary", "")
        if not todo_id:
            return

        async with db_factory() as db:
            cur = await db.execute("SELECT sprint_id, status FROM todos WHERE id = ?", (todo_id,))
            todo_row = await cur.fetchone()

        if not todo_row:
            return  # todo not found — ignore gracefully

        sprint_id = todo_row["sprint_id"]

        async with db_factory() as db:
            await db.execute(
                "UPDATE todos SET status='done', done_at=datetime('now') WHERE id = ?",
                (todo_id,),
            )
            await db.commit()

        session_id = await _get_active_session(room_id)
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
                   VALUES (?, 'system', ?, ?, ?)""",
                (session_id, participant_id, label, f"{knight_name_td} completed todo #{todo_id}"),
            )
            await db.commit()

        # todo_done and sprint_done events are inserted by Arthur via _handle_todo_done_notify.
        # Do not push them here — would cause duplicate event processing.

        # notify Arthur
        arthur_pid = await _get_arthur_pid(room_id)
        if arthur_pid:
            await manager.send(arthur_pid, {
                "type": "todo_done_notify",
                "knight_name": knight_name_td,
                "todo_id": todo_id,
                "summary": summary_td,
            })

        # broadcast to room
        await manager.broadcast(room_id, {
            "type": "system",
            "content": f"{knight_name_td} completed their task.",
            "ts": datetime.utcnow().isoformat(),
        })

    elif msg_type == "sprint_start" and role == "arthur":
        sprint_id_ss = data.get("sprint_id")
        number_ss = data.get("number", 1)
        todos_ss = data.get("todos", [])

        if sprint_id_ss:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE sprints SET status='active', started_at=datetime('now') WHERE id = ?",
                    (sprint_id_ss,),
                )
                await db.commit()

        await manager.broadcast(room_id, {
            "type": "sprint_start",
            "sprint_id": sprint_id_ss,
            "number": number_ss,
            "todos": todos_ss,
        })

        # send individual todo_assign to each targeted Knight
        for todo_item in todos_ss:
            target_kname = todo_item.get("knight_name")
            if not target_kname:
                continue
            async with db_factory() as db:
                cur = await db.execute(
                    "SELECT id FROM participants WHERE room_id=? AND knight_name=? AND left_at IS NULL",
                    (room_id, target_kname),
                )
                target_row = await cur.fetchone()
            if target_row:
                await manager.send(target_row["id"], {
                    "type": "todo_assign",
                    "knight_name": target_kname,
                    "todo_id": todo_item.get("todo_id"),
                    "task": todo_item.get("task", ""),
                })

    elif msg_type == "todo_assign" and role == "arthur":
        target_kname_ta = data.get("knight_name")
        todo_id_ta = data.get("todo_id")
        task_ta = data.get("task", "")
        if not target_kname_ta:
            return

        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM participants WHERE room_id=? AND knight_name=? AND left_at IS NULL",
                (room_id, target_kname_ta),
            )
            target_row = await cur.fetchone()

        if target_row:
            await manager.send(target_row["id"], {
                "type": "todo_assign",
                "knight_name": target_kname_ta,
                "todo_id": todo_id_ta,
                "task": task_ta,
            })

        if todo_id_ta:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE todos SET status='in_progress', started_at=datetime('now') WHERE id = ?",
                    (todo_id_ta,),
                )
                await db.commit()

    elif msg_type == "role_assign" and role == "arthur":
        target_kname_ra = data.get("knight_name")
        new_role_ra     = data.get("role", "")
        new_personality_ra = data.get("personality", "")
        if not target_kname_ra:
            return
        # Arthur already updated DB directly; just relay to knight's connection
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM participants WHERE room_id=? AND knight_name=? AND left_at IS NULL ORDER BY joined_at DESC LIMIT 1",
                (room_id, target_kname_ra),
            )
            target_row = await cur.fetchone()
        if target_row:
            await manager.send(target_row["id"], {
                "type": "role_assigned",
                "knight_name": target_kname_ra,
                "role": new_role_ra,
                "personality": new_personality_ra,
            })

    elif msg_type == "sprint_retro" and role == "arthur":
        sprint_id_sr = data.get("sprint_id")
        if sprint_id_sr:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE sprints SET status='retro' WHERE id = ?",
                    (sprint_id_sr,),
                )
                await db.commit()
        await manager.broadcast(room_id, dict(data))

    elif msg_type == "git_committed" and role == "arthur":
        content_gc = data.get("content", "Git commit completed.")
        session_id = await _get_active_session(room_id)
        async with db_factory() as db:
            await db.execute(
                """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
                   VALUES (?, 'system', ?, 'Arthur', ?)""",
                (session_id, participant_id, content_gc),
            )
            await db.commit()
        await manager.broadcast(room_id, {
            "type": "git_committed",
            "content": content_gc,
            "ts": datetime.utcnow().isoformat(),
        })

    elif msg_type == "sprint_planning_request" and role == "king":
        async with db_factory() as db:
            cur = await db.execute(
                "SELECT id FROM quests WHERE room_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            )
            active_quest = await cur.fetchone()
        await _push_arthur_event(room_id, "sprint_planning", {
            "quest_id": active_quest["id"] if active_quest else None,
        })
        await manager.send(participant_id, {
            "type": "system",
            "content": "Arthur is planning the sprint...",
            "ts": datetime.utcnow().isoformat(),
        })


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _broadcast_participants(room_id: int):
    """Broadcast the current participant list to all connections in a room."""
    async with get_db() as db:
        cur = await db.execute(
            """SELECT id, role, sponsor_name, knight_name, knight_role
               FROM participants
               WHERE room_id = ? AND left_at IS NULL AND role != 'arthur'
               ORDER BY joined_at""",
            (room_id,),
        )
        rows = await cur.fetchall()

    king = None
    sponsors: dict[str, dict] = {}
    for r in rows:
        # Skip sponsors whose approval is still pending
        if r["id"] in _pending_joins:
            continue
        if r["role"] == "king":
            king = {"role": "king", "display": "King", "dm_target": "King"}
        elif r["role"] == "sponsor":
            name = r["sponsor_name"]
            if name not in sponsors:
                sponsors[name] = {"role": "sponsor", "display": name, "dm_target": name}
            if r["knight_name"]:
                sponsors[name]["knight"] = r["knight_name"]
                sponsors[name]["knight_role"] = r["knight_role"] or ""

    result = []
    if king:
        result.append(king)
    result.extend(sponsors.values())

    await manager.broadcast(room_id, {
        "type": "participants_update",
        "participants": result,
    })


async def _quest_timer(room_id: int, quest_id: int, seconds: int):
    """When the time limit expires: request Arthur to wrap up + auto-export"""
    await asyncio.sleep(seconds)
    async with get_db() as db:
        cur = await db.execute("SELECT status FROM quests WHERE id = ?", (quest_id,))
        row = await cur.fetchone()
    _quest_timers.pop(quest_id, None)
    if not row or row["status"] != "active":
        return  # already finished

    print(f"[Timer] Quest {quest_id} time limit reached.", flush=True)
    await manager.broadcast(room_id, {
        "type": "system",
        "content": f"⏰ Time limit reached. Arthur is preparing the final summary.",
    })
    await _push_arthur_event(room_id, "session_closed", {
        "reason": "time_limit",
        "session_id": await _get_active_session(room_id),
    })
    # mark quest as done
    async with get_db() as db:
        await db.execute(
            "UPDATE quests SET status='done', completed_at=datetime('now') WHERE id=?",
            (quest_id,),
        )
        await db.commit()
    # auto export
    created = await export_room(room_id, OUTPUT_BASE)
    if created:
        print(f"[Export] {len(created)} files saved.", flush=True)
    await manager.broadcast(room_id, {
        "type": "system",
        "content": f"Quest complete. {len(created)} files exported to {OUTPUT_BASE}/",
    })


def _fmt_seconds(s: int) -> str:
    if s < 60:
        return f"{s}s"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m}m{sec}s" if sec else f"{m}m"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"{h}h{m}m" if m else f"{h}h"


async def _get_active_session(room_id: int) -> int | None:
    async with get_db() as db:
        cur = await db.execute(
            """SELECT s.id FROM sessions s
               JOIN quests q ON s.quest_id = q.id
               WHERE q.room_id = ? AND s.status = 'active'
               ORDER BY s.created_at DESC LIMIT 1""",
            (room_id,),
        )
        row = await cur.fetchone()
    return row["id"] if row else None


async def _log_and_broadcast(
    room_id: int,
    participant_id: int,
    label: str,
    log_type: str,
    content: str,
    session_id: int | None,
):
    async with get_db() as db:
        await db.execute(
            """INSERT INTO messages (session_id, log_type, sender_id, sender_label, content)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, log_type, participant_id, label, content),
        )
        await db.commit()

    await manager.broadcast(room_id, {
        "type": log_type,
        "from": label,
        "content": content,
        "ts": datetime.utcnow().isoformat(),
    })


async def _broadcast_tui(room_id: int, message: dict) -> None:
    """Broadcast only to non-knight participants (King, Arthur, Sponsor TUIs)."""
    async with get_db() as db:
        cur = await db.execute(
            "SELECT id FROM participants WHERE room_id=? AND knight_name IS NULL AND left_at IS NULL",
            (room_id,),
        )
        rows = await cur.fetchall()
    for row in rows:
        await manager.send(row["id"], message)


async def _get_arthur_pid(room_id: int) -> int | None:
    async with get_db() as db:
        cur = await db.execute(
            "SELECT id FROM participants WHERE room_id=? AND role='arthur' AND left_at IS NULL",
            (room_id,),
        )
        row = await cur.fetchone()
    return row["id"] if row else None


async def _notify_arthur_github_finalize(room_id: int):
    """Tell Arthur to do final push + PR + merge on dissolve."""
    arthur_pid = await _get_arthur_pid(room_id)
    if arthur_pid:
        await manager.send(arthur_pid, {"type": "github_finalize"})


async def _push_arthur_event(room_id: int, event_type: str, payload: dict):
    async with get_db() as db:
        cur = await db.execute(
            "SELECT id FROM quests WHERE room_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (room_id,),
        )
        quest = await cur.fetchone()
        if not quest:
            print(f"[Arthur Event] Dropped '{event_type}' — no active quest in room {room_id}", flush=True)
            return
        await db.execute(
            "INSERT INTO arthur_events (quest_id, event_type, payload) VALUES (?, ?, ?)",
            (quest["id"], event_type, json.dumps(payload, ensure_ascii=False)),
        )
        await db.commit()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="Round Table", help="Room name")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--output", default="./output", metavar="DIR", help="Output directory for exports (default: ./output)")
    parser.add_argument("--github-repo", default="", help="GitHub repo URL")
    parser.add_argument("--github-token", default="", help="GitHub token")
    parser.add_argument("--resume-code", default="", help="Resume existing session with this invite code")
    args = parser.parse_args()

    import server.main as _self
    _self.OUTPUT_BASE = args.output
    _self.GITHUB_REPO = args.github_repo or ""
    _self.GITHUB_TOKEN = args.github_token or ""

    # auto-create or resume room on server start
    async def _bootstrap():
        await init_db()

        # detect IP for external access
        import socket
        local_ip = "localhost"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass

        if args.resume_code:
            # Resume existing room
            async with get_db() as db:
                cur = await db.execute(
                    "SELECT id, name, github_repo, github_token FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
                    (args.resume_code,),
                )
                row = await cur.fetchone()
                if not row:
                    print(f"  ERROR: No active session found for code: {args.resume_code}", flush=True)
                    print(f"  Code : INVALID", flush=True)
                    return
                room_name = row["name"]
                gh_repo = row["github_repo"] or ""
                gh_token = row["github_token"] or ""
                # Mark all previous participants as left so they can cleanly rejoin
                await db.execute(
                    "UPDATE participants SET left_at = datetime('now') WHERE room_id = ? AND left_at IS NULL",
                    (row["id"],),
                )
                await db.commit()
            invite_code = args.resume_code
            if gh_repo and not _self.GITHUB_REPO:
                _self.GITHUB_REPO = gh_repo
            if gh_token and not _self.GITHUB_TOKEN:
                _self.GITHUB_TOKEN = gh_token
            print(f"\n  Room : {room_name} (resumed)", flush=True)
        else:
            # Create new room
            async with get_db() as db:
                invite_code = secrets.token_hex(4).upper()  # 8 hex chars, alphanumeric only
                await db.execute(
                    "INSERT INTO room (name, invite_code, github_repo, github_token) VALUES (?, ?, ?, ?)",
                    (args.name, invite_code, args.github_repo or None, args.github_token or None),
                )
                await db.commit()
            print(f"\n  Room : {args.name}", flush=True)

        print(f"  Code : {invite_code}", flush=True)
        print(f"  LAN  : ws://{local_ip}:{args.port}", flush=True)
        if args.host == "0.0.0.0":
            print(f"  Join : rdt join {invite_code} --server {local_ip}:{args.port}", flush=True)
        else:
            print(f"  Join : rdt join {invite_code} --server {args.host}:{args.port}", flush=True)
        print(f"", flush=True)

    asyncio.run(_bootstrap())
    uvicorn.run("server.main:app", host=args.host, port=args.port, reload=False)
