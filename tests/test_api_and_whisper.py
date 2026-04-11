"""
Tests for REST API endpoints and Whisper routing.

REST API:
  - POST /rooms                    → creates room, returns invite_code
  - GET  /rooms/{code}             → room details
  - GET  /rooms/{code}/knights     → active knight list
  - GET  /rooms/{code}/sprints     → sprints + current + todos
  - GET  /rooms/{code}/todos       → todos for active sprint
  - 404 on unknown code

Whisper:
  - Whisper sent to Merlin reaches Merlin's WebSocket
  - Whisper sent to Merlin does NOT reach Lancelot's WebSocket
  - Whisper is persisted in the messages table (log_type='whisper')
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


def _wait_joined(ws, timeout: float = 3.0):
    """Wait until the server confirms join (participants_update or any message)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            json.loads(ws.recv(timeout=remaining))
            return  # got any message — joined
        except Exception:
            return


def _drain_until(ws, msg_type: str, timeout: float = 5.0, max_msgs: int = 30) -> dict:
    deadline = time.monotonic() + timeout
    for _ in range(max_msgs):
        remaining = max(0.1, deadline - time.monotonic())
        data = json.loads(ws.recv(timeout=remaining))
        if data.get("type") == msg_type:
            return data
    raise AssertionError(f"'{msg_type}' not received within {max_msgs} messages")


def _collect_nonblocking(ws, timeout: float = 0.5) -> list[dict]:
    """Drain all available messages within timeout. Never raises on empty."""
    msgs = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            data = json.loads(ws.recv(timeout=remaining))
            msgs.append(data)
        except Exception:
            break
    return msgs


# ── Fixture ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def live_server(tmp_path, monkeypatch):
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

    yield {
        "http": f"http://127.0.0.1:{port}",
        "ws":   f"ws://127.0.0.1:{port}",
        "db":   db_path,
    }

    srv.should_exit = True
    t.join(timeout=5)


# ── REST API tests ────────────────────────────────────────────────────────────

class TestRestApi:

    def test_create_room(self, live_server):
        r = httpx.post(f"{live_server['http']}/rooms", json={"name": "Test Room"})
        assert r.status_code == 200
        body = r.json()
        assert "room_id" in body
        assert "invite_code" in body
        assert isinstance(body["invite_code"], str)
        assert len(body["invite_code"]) > 0

    def test_get_room(self, live_server):
        http = live_server["http"]
        code = httpx.post(f"{http}/rooms", json={"name": "My Room"}).json()["invite_code"]

        r = httpx.get(f"{http}/rooms/{code}")
        assert r.status_code == 200
        body = r.json()
        assert body["invite_code"] == code
        assert body["name"] == "My Room"
        assert body["dissolved_at"] is None

    def test_get_room_not_found(self, live_server):
        r = httpx.get(f"{live_server['http']}/rooms/ZZZZZZZZ")
        assert r.status_code == 404

    def test_get_knights_empty(self, live_server):
        http = live_server["http"]
        code = httpx.post(f"{http}/rooms", json={"name": "Empty Room"}).json()["invite_code"]

        r = httpx.get(f"{http}/rooms/{code}/knights")
        assert r.status_code == 200
        assert r.json() == {"knights": []}

    def test_get_knights_with_connected_knight(self, live_server):
        http = live_server["http"]
        ws_base = live_server["ws"]
        code = httpx.post(f"{http}/rooms", json={"name": "Knight Room"}).json()["invite_code"]
        ws_url = f"{ws_base}/ws/{code}"

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "developer", "knight_personality": "focused",
            }))
            _wait_joined(ws)

            r = httpx.get(f"{http}/rooms/{code}/knights")
            assert r.status_code == 200
            assert "Merlin" in r.json()["knights"]

    def test_get_knights_after_disconnect(self, live_server):
        http = live_server["http"]
        ws_base = live_server["ws"]
        code = httpx.post(f"{http}/rooms", json={"name": "Leave Room"}).json()["invite_code"]
        ws_url = f"{ws_base}/ws/{code}"

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Lancelot",
                "knight_role": "developer", "knight_personality": "bold",
            }))
            _wait_joined(ws)
        # WebSocket closed — knight should no longer be listed
        time.sleep(0.3)
        r = httpx.get(f"{http}/rooms/{code}/knights")
        assert "Lancelot" not in r.json()["knights"]

    def test_get_sprints_no_sprint(self, live_server):
        http = live_server["http"]
        ws_base = live_server["ws"]
        code = httpx.post(f"{http}/rooms", json={"name": "Sprint Room"}).json()["invite_code"]
        ws_url = f"{ws_base}/ws/{code}"

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "king", "sponsor_name": "King",
            }))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "quest", "title": "T", "description": "D", "quest_type": "coding",
            }))
            time.sleep(0.3)

        r = httpx.get(f"{http}/rooms/{code}/sprints")
        assert r.status_code == 200
        body = r.json()
        assert "sprints" in body
        assert "todos" in body

    def test_get_todos_no_active_sprint(self, live_server):
        http = live_server["http"]
        code = httpx.post(f"{http}/rooms", json={"name": "Todo Room"}).json()["invite_code"]

        r = httpx.get(f"{http}/rooms/{code}/todos")
        assert r.status_code == 200
        assert r.json() == {"todos": []}

    def test_get_todos_with_active_sprint(self, live_server):
        http = live_server["http"]
        ws_base = live_server["ws"]
        db_path = live_server["db"]
        code = httpx.post(f"{http}/rooms", json={"name": "Active Sprint Room"}).json()["invite_code"]
        ws_url = f"{ws_base}/ws/{code}"

        # Issue quest to create room/quest in DB
        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "king", "sponsor_name": "King",
            }))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "quest", "title": "Build", "description": "Desc", "quest_type": "coding",
            }))
            time.sleep(0.3)

        # Manually insert an active sprint + todos
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        room = con.execute("SELECT id FROM room WHERE invite_code=?", (code,)).fetchone()
        quest = con.execute(
            "SELECT id FROM quests WHERE room_id=? ORDER BY id DESC LIMIT 1", (room["id"],)
        ).fetchone()
        cur = con.execute(
            "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?,?,1,'active')",
            (room["id"], quest["id"]),
        )
        sprint_id = cur.lastrowid
        con.execute(
            "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?,?,?,?)",
            (sprint_id, "Merlin", "Implement auth.py", "pending"),
        )
        con.commit()
        con.close()

        r = httpx.get(f"{http}/rooms/{code}/todos")
        assert r.status_code == 200
        todos = r.json()["todos"]
        assert len(todos) == 1
        assert todos[0]["task"] == "Implement auth.py"
        assert todos[0]["knight_name"] == "Merlin"

    def test_sprints_not_found(self, live_server):
        r = httpx.get(f"{live_server['http']}/rooms/BADCODE/sprints")
        assert r.status_code == 404

    def test_todos_not_found(self, live_server):
        r = httpx.get(f"{live_server['http']}/rooms/BADCODE/todos")
        assert r.status_code == 404


# ── Whisper routing tests ─────────────────────────────────────────────────────

class TestWhisperRouting:

    def _setup_room(self, live_server) -> tuple[str, str]:
        """Create room, return (code, ws_url)."""
        code = httpx.post(
            f"{live_server['http']}/rooms", json={"name": "Whisper Room"}
        ).json()["invite_code"]
        return code, f"{live_server['ws']}/ws/{code}"

    def _join_knight(self, ws, name: str):
        ws.send(json.dumps({
            "type": "join", "role": "sponsor",
            "sponsor_name": f"Sponsor_{name}",
            "knight_name": name,
            "knight_role": "developer",
            "knight_personality": "focused",
        }))
        _wait_joined(ws)

    def _join_king(self, ws):
        ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
        _wait_joined(ws)

    def test_whisper_delivered_to_target(self, live_server):
        code, ws_url = self._setup_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as merlin_ws:

            self._join_king(king_ws)
            self._join_knight(merlin_ws, "Merlin")
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "whisper",
                "target_knight": "Merlin",
                "content": "Secret instruction for Merlin",
            }))

            msg = _drain_until(merlin_ws, "whisper")
            assert msg["content"] == "Secret instruction for Merlin"
            assert msg["to"] == "Merlin"

    def test_whisper_not_delivered_to_other_knight(self, live_server):
        code, ws_url = self._setup_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as merlin_ws, \
             ws_connect(ws_url) as lancelot_ws:

            self._join_king(king_ws)
            self._join_knight(merlin_ws, "Merlin")
            self._join_knight(lancelot_ws, "Lancelot")
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "whisper",
                "target_knight": "Merlin",
                "content": "Only for Merlin",
            }))

            # Give Merlin time to receive it
            time.sleep(0.5)

            # Lancelot should NOT have received any whisper
            lancelot_msgs = _collect_nonblocking(lancelot_ws, timeout=0.3)
            whispers_to_lancelot = [m for m in lancelot_msgs if m.get("type") == "whisper"]
            assert whispers_to_lancelot == [], (
                f"Lancelot received whisper(s) not meant for him: {whispers_to_lancelot}"
            )

    def test_whisper_not_delivered_to_king(self, live_server):
        code, ws_url = self._setup_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as merlin_ws:

            self._join_king(king_ws)
            self._join_knight(merlin_ws, "Merlin")
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "whisper",
                "target_knight": "Merlin",
                "content": "Not for King",
            }))

            time.sleep(0.5)
            king_msgs = _collect_nonblocking(king_ws, timeout=0.3)
            whispers_to_king = [m for m in king_msgs if m.get("type") == "whisper"]
            assert whispers_to_king == [], (
                f"King received whisper not meant for him: {whispers_to_king}"
            )

    def test_whisper_persisted_in_db(self, live_server):
        code, ws_url = self._setup_room(live_server)
        db_path = live_server["db"]

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as merlin_ws:

            self._join_king(king_ws)
            self._join_knight(merlin_ws, "Merlin")
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "whisper",
                "target_knight": "Merlin",
                "content": "DB persistence check",
            }))

            _drain_until(merlin_ws, "whisper")
            time.sleep(0.2)

        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT * FROM messages WHERE log_type='whisper' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()

        assert row is not None, "Whisper not saved to DB"
        assert "DB persistence check" in row["content"]

    def test_whisper_to_nonexistent_knight_ignored(self, live_server):
        code, ws_url = self._setup_room(live_server)

        with ws_connect(ws_url) as king_ws:
            self._join_king(king_ws)
            time.sleep(0.2)

            # Should not raise — server silently ignores
            king_ws.send(json.dumps({
                "type": "whisper",
                "target_knight": "Gandalf",
                "content": "Nobody home",
            }))

            time.sleep(0.3)
            # Verify king_ws is still alive
            king_ws.send(json.dumps({"type": "ping"}))
            # No crash = pass
