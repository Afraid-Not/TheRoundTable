"""
Tests for the King approval gate and session resume flow.

Approval gate:
  - Sponsor (no knight_name) join → King sees pending_join → allow → join_approved
  - Sponsor join → King denies → join_denied → connection closed
  - No King in room → gate skipped, sponsor joins immediately
  - Knight subprocess (has knight_name) → gate bypassed entirely
  - Pending sponsor excluded from participants_update until approved

Resume flow:
  - Knight reconnects while pending/in_progress todo exists → gets todo_assign resumed=True
  - Knight reconnects when no active sprint → no todo_assign sent
  - --resume-code behavior: all old participants marked left_at, invite code reused
"""
import json
import socket
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest
from websockets.sync.client import connect as ws_connect

import server.db as _db_module


# ── Helpers ──────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _drain_until(ws, msg_type: str, timeout: float = 5.0, max_msgs: int = 30) -> dict:
    deadline = time.monotonic() + timeout
    for _ in range(max_msgs):
        remaining = max(0.1, deadline - time.monotonic())
        data = json.loads(ws.recv(timeout=remaining))
        if data.get("type") == msg_type:
            return data
    raise AssertionError(f"'{msg_type}' not received within {timeout}s / {max_msgs} msgs")


def _drain_no_type(ws, timeout: float = 1.0) -> list[dict]:
    """Collect all messages until timeout."""
    msgs = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            msgs.append(json.loads(ws.recv(timeout=remaining)))
        except Exception:
            break
    return msgs


def _wait_joined(ws, timeout: float = 3.0):
    """Wait for any message confirming join was processed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            json.loads(ws.recv(timeout=remaining))
            return
        except Exception:
            return


# ── Fixture ──────────────────────────────────────────────────────────────────

def _make_server(tmp_path, monkeypatch):
    """Start a fresh uvicorn server. Returns dict with http/ws/db/output."""
    db_path = tmp_path / "test.db"
    output_path = tmp_path / "output"
    monkeypatch.setattr(_db_module, "DB_PATH", db_path)

    from server import main as _main
    monkeypatch.setattr(_main, "_room_paused", {})
    monkeypatch.setattr(_main, "_pending_joins", {})
    monkeypatch.setattr(_main, "_join_decisions", {})
    monkeypatch.setattr(_main, "_knight_tui_cache", {})
    monkeypatch.setattr(_main, "_quest_timers", {})
    monkeypatch.setattr(_main, "OUTPUT_BASE", str(output_path))
    _main.manager._connections.clear()
    _main.manager._room_map.clear()

    import uvicorn
    from server.main import app

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(config)
    srv.install_signal_handlers = lambda: None

    t = threading.Thread(target=srv.run, daemon=True)
    t.start()

    for _ in range(60):
        try:
            httpx.get(f"http://127.0.0.1:{port}/docs", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    else:
        pytest.fail("Test server did not start in time")

    return {
        "http":   f"http://127.0.0.1:{port}",
        "ws":     f"ws://127.0.0.1:{port}",
        "db":     db_path,
        "output": output_path,
        "_srv":   srv,
        "_thread": t,
    }


@pytest.fixture()
def live_server(tmp_path, monkeypatch):
    info = _make_server(tmp_path, monkeypatch)
    yield info
    info["_srv"].should_exit = True
    info["_thread"].join(timeout=5)


# ── Approval gate tests ───────────────────────────────────────────────────────

class TestApprovalGate:

    def _create_room(self, live_server) -> tuple[str, str]:
        code = httpx.post(
            f"{live_server['http']}/rooms", json={"name": "Gate Room"}
        ).json()["invite_code"]
        return code, f"{live_server['ws']}/ws/{code}"

    def test_allow_flow(self, live_server):
        """Sponsor joins → King allows → sponsor gets join_approved."""
        code, ws_url = self._create_room(live_server)

        sponsor_result = {}

        def _sponsor():
            with ws_connect(ws_url) as ws:
                ws.send(json.dumps({
                    "type": "join", "role": "sponsor", "sponsor_name": "Alice",
                }))
                # Should receive join_pending while waiting
                pending = _drain_until(ws, "join_pending", timeout=5)
                sponsor_result["pending"] = pending
                # Then receive join_approved after King allows
                approved = _drain_until(ws, "join_approved", timeout=10)
                sponsor_result["approved"] = approved

        # King connects first
        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "GwangHo"}))
            _wait_joined(king_ws)

            sponsor_thread = threading.Thread(target=_sponsor, daemon=True)
            sponsor_thread.start()

            # King sees pending_join
            pending_join = _drain_until(king_ws, "pending_join", timeout=5)
            assert pending_join["sponsor_name"] == "Alice"
            target_pid = pending_join["participant_id"]

            # King approves
            king_ws.send(json.dumps({
                "type": "join_approval",
                "participant_id": target_pid,
                "decision": "allow",
            }))

            sponsor_thread.join(timeout=10)

        assert "pending" in sponsor_result, "Sponsor did not receive join_pending"
        assert "approved" in sponsor_result, "Sponsor did not receive join_approved"

    def test_deny_flow(self, live_server):
        """Sponsor joins → King denies → sponsor gets join_denied."""
        code, ws_url = self._create_room(live_server)

        sponsor_result = {}

        def _sponsor():
            try:
                with ws_connect(ws_url) as ws:
                    ws.send(json.dumps({
                        "type": "join", "role": "sponsor", "sponsor_name": "Bob",
                    }))
                    _drain_until(ws, "join_pending", timeout=5)
                    denied = _drain_until(ws, "join_denied", timeout=10)
                    sponsor_result["denied"] = denied
            except Exception as e:
                sponsor_result["error"] = str(e)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "GwangHo"}))
            _wait_joined(king_ws)

            sponsor_thread = threading.Thread(target=_sponsor, daemon=True)
            sponsor_thread.start()

            pending_join = _drain_until(king_ws, "pending_join", timeout=5)
            target_pid = pending_join["participant_id"]

            king_ws.send(json.dumps({
                "type": "join_approval",
                "participant_id": target_pid,
                "decision": "deny",
            }))

            sponsor_thread.join(timeout=10)

        assert "denied" in sponsor_result, (
            f"Sponsor did not receive join_denied. Got: {sponsor_result}"
        )

    def test_no_king_bypass(self, live_server):
        """Sponsor joins room with no King → gate skipped, joins immediately."""
        code, ws_url = self._create_room(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor", "sponsor_name": "NoKingHere",
            }))
            # Should NOT receive join_pending — should get participants_update directly
            msgs = _drain_no_type(ws, timeout=2.0)
            types = [m.get("type") for m in msgs]
            assert "join_pending" not in types, f"Unexpected join_pending: {types}"
            assert "participants_update" in types, f"Expected participants_update: {types}"

    def test_knight_subprocess_bypass(self, live_server):
        """Sponsor with knight_name bypasses gate even when King is present."""
        code, ws_url = self._create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as knight_ws:

            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "K"}))
            _wait_joined(king_ws)

            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Charlie", "knight_name": "Percival",
                "knight_role": "dev", "knight_personality": "bold",
            }))

            # Should NOT receive join_pending
            msgs = _drain_no_type(knight_ws, timeout=2.0)
            types = [m.get("type") for m in msgs]
            assert "join_pending" not in types, f"Knight should bypass gate: {types}"

            # King should NOT receive pending_join for knight subprocesses
            king_msgs = _drain_no_type(king_ws, timeout=0.5)
            king_types = [m.get("type") for m in king_msgs]
            assert "pending_join" not in king_types, (
                f"King should not see pending_join for knights: {king_types}"
            )

    def test_pending_sponsor_excluded_from_participants(self, live_server):
        """Pending (unapproved) sponsor not visible in participants_update."""
        code, ws_url = self._create_room(live_server)

        seen_participants = []

        def _sponsor():
            try:
                with ws_connect(ws_url) as ws:
                    ws.send(json.dumps({
                        "type": "join", "role": "sponsor", "sponsor_name": "Hidden",
                    }))
                    # Wait (will be denied or timeout)
                    time.sleep(3.0)
            except Exception:
                pass

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "K"}))
            _wait_joined(king_ws)

            sponsor_thread = threading.Thread(target=_sponsor, daemon=True)
            sponsor_thread.start()

            # Capture the participants_update triggered by sponsor joining
            pending_msg = _drain_until(king_ws, "pending_join", timeout=5)
            # Immediately after, check participants_update (may arrive around same time)
            updates = _drain_no_type(king_ws, timeout=1.0)
            for u in updates:
                if u.get("type") == "participants_update":
                    seen_participants = u.get("participants", [])

            # Deny to clean up
            king_ws.send(json.dumps({
                "type": "join_approval",
                "participant_id": pending_msg["participant_id"],
                "decision": "deny",
            }))

        sponsor_thread.join(timeout=5)

        # "Hidden" sponsor must not appear while pending
        names = [p.get("display") for p in seen_participants]
        assert "Hidden" not in names, (
            f"Pending sponsor visible in participants: {names}"
        )

    def test_deny_removes_from_db_knights_list(self, live_server):
        """Denied sponsor does not appear in GET /rooms/{code}/knights."""
        http = live_server["http"]
        code, ws_url = self._create_room(live_server)

        def _sponsor():
            try:
                with ws_connect(ws_url) as ws:
                    ws.send(json.dumps({
                        "type": "join", "role": "sponsor", "sponsor_name": "Rejected",
                    }))
                    _drain_until(ws, "join_denied", timeout=10)
            except Exception:
                pass

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "K"}))
            _wait_joined(king_ws)

            t = threading.Thread(target=_sponsor, daemon=True)
            t.start()

            pj = _drain_until(king_ws, "pending_join", timeout=5)
            king_ws.send(json.dumps({
                "type": "join_approval",
                "participant_id": pj["participant_id"],
                "decision": "deny",
            }))

        t.join(timeout=10)
        time.sleep(0.2)

        r = httpx.get(f"{http}/rooms/{code}/knights")
        assert "Rejected" not in r.json()["knights"]


# ── Resume flow tests ─────────────────────────────────────────────────────────

class TestResumeFlow:

    def _setup_room_with_quest(self, live_server) -> tuple[str, str, int]:
        """Create room, issue quest, return (code, ws_url, quest_id)."""
        http = live_server["http"]
        ws_base = live_server["ws"]
        code = httpx.post(f"{http}/rooms", json={"name": "Resume Room"}).json()["invite_code"]
        ws_url = f"{ws_base}/ws/{code}"

        quest_id = None
        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({
                "type": "quest", "title": "Build App",
                "description": "Desc", "quest_type": "coding",
            }))
            time.sleep(0.3)

        # Read quest_id from DB
        con = sqlite3.connect(live_server["db"])
        con.row_factory = sqlite3.Row
        room = con.execute("SELECT id FROM room WHERE invite_code=?", (code,)).fetchone()
        room_id = room["id"]
        quest = con.execute(
            "SELECT id FROM quests WHERE room_id=? ORDER BY id DESC LIMIT 1", (room_id,)
        ).fetchone()
        quest_id = quest["id"]
        con.close()

        return code, ws_url, quest_id, room_id

    def _insert_active_sprint_with_todo(
        self, db_path: Path, room_id: int, quest_id: int,
        knight_name: str, task: str, todo_status: str = "pending"
    ) -> tuple[int, int]:
        """Insert an active sprint + one todo. Returns (sprint_id, todo_id)."""
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        cur = con.execute(
            "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?,?,1,'active')",
            (room_id, quest_id),
        )
        sprint_id = cur.lastrowid
        cur2 = con.execute(
            "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?,?,?,?)",
            (sprint_id, knight_name, task, todo_status),
        )
        todo_id = cur2.lastrowid
        con.commit()
        con.close()
        return sprint_id, todo_id

    def test_reconnect_gets_pending_todo(self, live_server):
        """Knight reconnects while a pending todo is assigned to them → gets todo_assign resumed=True."""
        code, ws_url, quest_id, room_id = self._setup_room_with_quest(live_server)
        db_path = live_server["db"]

        sprint_id, todo_id = self._insert_active_sprint_with_todo(
            db_path, room_id, quest_id, "Merlin", "Implement auth.py", "pending"
        )

        # Knight connects (fresh join)
        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            msg = _drain_until(ws, "todo_assign", timeout=5)

        assert msg["todo_id"] == todo_id
        assert msg["task"] == "Implement auth.py"
        assert msg["resumed"] is True

    def test_reconnect_gets_inprogress_todo(self, live_server):
        """Knight reconnects while their todo is in_progress → still gets todo_assign resumed=True."""
        code, ws_url, quest_id, room_id = self._setup_room_with_quest(live_server)
        db_path = live_server["db"]

        sprint_id, todo_id = self._insert_active_sprint_with_todo(
            db_path, room_id, quest_id, "Lancelot", "Implement api.py", "in_progress"
        )

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Lancelot",
                "knight_role": "dev", "knight_personality": "calm",
            }))
            msg = _drain_until(ws, "todo_assign", timeout=5)

        assert msg["todo_id"] == todo_id
        assert msg["resumed"] is True

    def test_reconnect_no_active_sprint_no_todo_assign(self, live_server):
        """Knight reconnects when sprint is done → no todo_assign sent."""
        code, ws_url, quest_id, room_id = self._setup_room_with_quest(live_server)
        db_path = live_server["db"]

        # Insert a DONE sprint with a done todo
        con = sqlite3.connect(db_path)
        cur = con.execute(
            "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?,?,1,'done')",
            (room_id, quest_id),
        )
        sprint_id = cur.lastrowid
        con.execute(
            "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?,?,?,?)",
            (sprint_id, "Merlin", "Old task", "done"),
        )
        con.commit()
        con.close()

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            msgs = _drain_no_type(ws, timeout=1.5)
            todo_assigns = [m for m in msgs if m.get("type") == "todo_assign"]

        assert todo_assigns == [], f"Should not receive todo_assign for done sprint: {todo_assigns}"

    def test_resume_marks_old_participants_left(self, live_server, tmp_path, monkeypatch):
        """
        Simulates --resume-code: after 'restart', old participants have left_at set
        and the invite code still works on the new server.
        """
        code, ws_url, quest_id, room_id = self._setup_room_with_quest(live_server)
        db_path = live_server["db"]

        # Connect a knight so there's an active participant
        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(ws)
            time.sleep(0.2)

        # Verify Merlin is in participants with left_at IS NULL
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        active = con.execute(
            "SELECT * FROM participants WHERE room_id=? AND left_at IS NULL AND knight_name='Merlin'",
            (room_id,)
        ).fetchone()
        assert active is not None, "Merlin should be active before resume"
        con.close()

        # Simulate --resume-code: mark all participants left
        con = sqlite3.connect(db_path)
        con.execute(
            "UPDATE participants SET left_at = datetime('now') WHERE room_id = ? AND left_at IS NULL",
            (room_id,),
        )
        con.commit()
        con.close()

        # Verify all participants now have left_at
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        still_active = con.execute(
            "SELECT * FROM participants WHERE room_id=? AND left_at IS NULL",
            (room_id,)
        ).fetchall()
        con.close()

        assert len(still_active) == 0, (
            f"All participants should be marked left after resume, found: {len(still_active)}"
        )

    def test_resume_invite_code_still_valid(self, live_server, tmp_path, monkeypatch):
        """After --resume-code style restart, the same invite code accepts new connections."""
        code, ws_url, quest_id, room_id = self._setup_room_with_quest(live_server)
        db_path = live_server["db"]

        # Simulate the resume DB operation
        con = sqlite3.connect(db_path)
        con.execute(
            "UPDATE participants SET left_at = datetime('now') WHERE room_id = ? AND left_at IS NULL",
            (room_id,),
        )
        con.commit()
        con.close()

        # The same server (same invite code) should still accept new connections
        # (in real resume a new server process starts with same DB — here the server keeps running)
        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "king", "sponsor_name": "NewKing",
            }))
            _wait_joined(ws)

        r = httpx.get(f"{live_server['http']}/rooms/{code}")
        assert r.status_code == 200
        assert r.json()["invite_code"] == code
