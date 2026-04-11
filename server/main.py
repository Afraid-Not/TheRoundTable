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
    except WebSocketDisconnect:
        manager.disconnect(participant_id)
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

    if msg_type == "knight_message":
        session_id = await _get_active_session(room_id)
        content = data.get("content", "")
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label=label,
            log_type="knight_message",
            content=content,
            session_id=session_id,
        )
        # detect role proposal keywords → Arthur event
        if any(kw in content for kw in ["I'll take", "I'll handle", "my role is", "I'll do it"]):
            await _push_arthur_event(room_id, "role_proposal", {
                "knight": label,
                "content": content,
            })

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
        await _log_and_broadcast(
            room_id=room_id,
            participant_id=participant_id,
            label=label,
            log_type="system",
            content=f"Quest issued: [{data['quest_type']}] {data['title']}{time_note} — Arthur is reviewing...",
            session_id=session_id,
        )
        await _push_arthur_event(room_id, "role_proposal", {
            "trigger": "quest_started",
            "quest_id": quest_id,
            "title": data["title"],
            "description": data.get("description", ""),
            "type": data["quest_type"],
        })

        if time_limit:
            asyncio.create_task(_quest_timer(room_id, quest_id, time_limit))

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
            "type": "system",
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _broadcast_participants(room_id: int):
    """Broadcast the current participant list to all connections in a room."""
    async with get_db() as db:
        cur = await db.execute(
            """SELECT role, sponsor_name, knight_name, knight_role
               FROM participants
               WHERE room_id = ? AND left_at IS NULL AND role != 'arthur'
               ORDER BY joined_at""",
            (room_id,),
        )
        rows = await cur.fetchall()

    king = None
    sponsors: dict[str, dict] = {}
    for r in rows:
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
    args = parser.parse_args()

    import server.main as _self
    _self.OUTPUT_BASE = args.output
    _self.GITHUB_REPO = args.github_repo or ""
    _self.GITHUB_TOKEN = args.github_token or ""

    # auto-create room on server start
    async def _bootstrap():
        await init_db()
        async with get_db() as db:
            invite_code = secrets.token_hex(4).upper()  # 8 hex chars, alphanumeric only
            cursor = await db.execute(
                "INSERT INTO room (name, invite_code, github_repo, github_token) VALUES (?, ?, ?, ?)",
                (args.name, invite_code, args.github_repo or None, args.github_token or None),
            )
            await db.commit()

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
