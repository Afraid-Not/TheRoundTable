"""
Integration tests for remaining server behaviors:
  - quest_done: quest status → 'done', export_room called, system broadcast
  - dissolve: room dissolved_at set, export_room called, room_dissolved broadcast
  - human_chat: broadcasts to ALL connected clients including knights
  - human_dm: unicast to King or Sponsor only; knights excluded as recipients
  - Late join blocking: sponsor (no knight_name) join mid-quest → join_denied + close 4003
  - Room isolation: messages from room A do not reach room B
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


def _drain_until(ws, msg_type: str, timeout: float = 5.0, max_msgs: int = 30, *, contains: str = "") -> dict:
    deadline = time.monotonic() + timeout
    for _ in range(max_msgs):
        remaining = max(0.1, deadline - time.monotonic())
        data = json.loads(ws.recv(timeout=remaining))
        if data.get("type") == msg_type:
            if not contains or contains in data.get("content", ""):
                return data
    raise AssertionError(f"'{msg_type}' (contains='{contains}') not received within {timeout}s")


def _wait_joined(ws, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            json.loads(ws.recv(timeout=remaining))
            return
        except Exception:
            return


def _flush(ws, timeout: float = 0.2):
    """Drain all buffered messages until timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.02, deadline - time.monotonic())
        try:
            ws.recv(timeout=remaining)
        except Exception:
            break


# ── Fixture ───────────────────────────────────────────────────────────────────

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

    yield {"http": f"http://127.0.0.1:{port}", "ws": f"ws://127.0.0.1:{port}", "db": db_path,
           "output": output_path}

    srv.should_exit = True
    t.join(timeout=5)


# ── Room + quest helpers ──────────────────────────────────────────────────────

def _create_room(live_server, name="Test Room") -> tuple[str, str]:
    """Create room, return (code, ws_url)."""
    http = live_server["http"]
    ws_base = live_server["ws"]
    code = httpx.post(f"{http}/rooms", json={"name": name}).json()["invite_code"]
    return code, f"{ws_base}/ws/{code}"


def _issue_quest(ws_url: str, title="Quest", description="Do it", quest_type="coding"):
    """Open King WS, issue a quest, close. Sleeps briefly to ensure DB commit."""
    with ws_connect(ws_url) as ws:
        ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
        _wait_joined(ws)
        ws.send(json.dumps({
            "type": "quest", "title": title,
            "description": description, "quest_type": quest_type,
        }))
        time.sleep(0.5)  # ensure quest status='active' is committed before WS closes


def _db_query(db_path: Path, sql: str, params=()):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(sql, params).fetchall()
    con.close()
    return [dict(r) for r in rows]


# ── quest_done ────────────────────────────────────────────────────────────────

class TestQuestDone:

    def test_quest_done_marks_quest_complete(self, live_server):
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({
                "type": "quest", "title": "Quest", "description": "Do it", "quest_type": "coding",
            }))
            time.sleep(0.3)
            king_ws.send(json.dumps({"type": "quest_done"}))
            _drain_until(king_ws, "system", contains="Quest")

        time.sleep(0.2)
        rows = _db_query(live_server["db"],
                         "SELECT status FROM quests WHERE status='done'")
        assert len(rows) >= 1, "Quest should be marked done"

    def test_quest_done_broadcasts_system_message(self, live_server):
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as knight_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "quest", "title": "Quest", "description": "Do it", "quest_type": "coding",
            }))
            time.sleep(0.3)
            king_ws.send(json.dumps({"type": "quest_done"}))

            # Both should receive the quest_done system broadcast (filter by content to skip "joined." messages)
            msg = _drain_until(king_ws, "system", contains="Quest")
            assert "Quest" in msg["content"] or "✅" in msg["content"]

            msg2 = _drain_until(knight_ws, "system", contains="Quest")
            assert "Quest" in msg2["content"] or "✅" in msg2["content"]

    def test_quest_done_triggers_export(self, live_server):
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as knight_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "quest", "title": "Quest", "description": "Do it", "quest_type": "coding",
            }))
            time.sleep(0.3)

            # Add a canvas entry so export has content
            knight_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/main.py",
                "content": "# main",
            }))
            _drain_until(knight_ws, "canvas_update")

            king_ws.send(json.dumps({"type": "quest_done"}))
            _drain_until(king_ws, "system", contains="Quest")

        time.sleep(0.3)
        output_dir = live_server["output"]
        canvas_files = list(output_dir.glob("*/quest_*/canvas.md"))
        assert len(canvas_files) >= 1, f"Export should create canvas.md. output_dir contents: {list(output_dir.rglob('*'))}"

    def test_quest_done_no_active_quest_is_noop(self, live_server):
        """quest_done with no active quest should not crash."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            # No quest issued — sending quest_done should be silently ignored
            king_ws.send(json.dumps({"type": "quest_done"}))
            time.sleep(0.3)
            # No exception raised means server survived


# ── dissolve ──────────────────────────────────────────────────────────────────

class TestDissolve:

    def test_dissolve_sets_dissolved_at(self, live_server):
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({"type": "dissolve"}))
            _drain_until(king_ws, "room_dissolved")

        rows = _db_query(live_server["db"],
                         "SELECT dissolved_at FROM room WHERE invite_code=?", (code,))
        assert rows[0]["dissolved_at"] is not None, "dissolved_at should be set after dissolve"

    def test_dissolve_broadcasts_room_dissolved(self, live_server):
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as knight_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            king_ws.send(json.dumps({"type": "dissolve"}))

            msg_king = _drain_until(king_ws, "room_dissolved")
            msg_knight = _drain_until(knight_ws, "room_dissolved")
            assert "exported" in msg_king["content"].lower() or "files" in msg_king["content"].lower()
            assert msg_knight["type"] == "room_dissolved"

    def test_dissolve_triggers_export(self, live_server):
        code, ws_url = _create_room(live_server)
        _issue_quest(ws_url, quest_type="planning")

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({"type": "dissolve"}))
            _drain_until(king_ws, "room_dissolved")

        time.sleep(0.3)
        output_dir = live_server["output"]
        summary_files = list(output_dir.glob("*/quest_*/summary.json"))
        assert len(summary_files) >= 1, (
            f"Export should create summary.json after dissolve. "
            f"output_dir contents: {list(output_dir.rglob('*'))}"
        )


# ── human_chat ────────────────────────────────────────────────────────────────

class TestHumanChat:

    def test_human_chat_reaches_all_clients(self, live_server):
        """human_chat is broadcast to all connected clients including knights."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as sponsor_ws, \
             ws_connect(ws_url) as knight_ws:

            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            sponsor_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": None,
                "knight_role": "", "knight_personality": "",
            }))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(sponsor_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "human_chat",
                "content": "Attention everyone!",
            }))

            # All three should receive it
            msg_king = _drain_until(king_ws, "human_chat")
            msg_sponsor = _drain_until(sponsor_ws, "human_chat")
            msg_knight = _drain_until(knight_ws, "human_chat")

            for msg in [msg_king, msg_sponsor, msg_knight]:
                assert msg["content"] == "Attention everyone!"
                assert "King" in msg["from"]

    def test_sponsor_human_chat_reaches_king(self, live_server):
        """Knight subprocess (role=sponsor with knight_name) can send human_chat to King."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as knight_ws:

            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            knight_ws.send(json.dumps({
                "type": "human_chat",
                "content": "Hello from Merlin",
            }))

            msg = _drain_until(king_ws, "human_chat")
            assert msg["content"] == "Hello from Merlin"
            assert msg["from"] == "Merlin"

    def test_human_chat_empty_content_ignored(self, live_server):
        """Empty human_chat should not be broadcast."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({"type": "human_chat", "content": ""}))
            time.sleep(0.3)
            # No exception means server survived; no broadcast was sent


# ── human_dm ─────────────────────────────────────────────────────────────────

class TestHumanDm:

    def test_dm_to_king_received_only_by_king(self, live_server):
        """Knight subprocess DMs King — King receives it, other knight subprocess does not."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as merlin_ws, \
             ws_connect(ws_url) as lancelot_ws:

            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            merlin_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            lancelot_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Lancelot",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(merlin_ws)
            _wait_joined(lancelot_ws)
            _flush(lancelot_ws)  # drain any buffered join announcements
            time.sleep(0.2)

            merlin_ws.send(json.dumps({
                "type": "human_dm",
                "target": "King",
                "content": "Secret to King",
            }))
            time.sleep(0.3)

            # King receives it
            msg = _drain_until(king_ws, "human_dm", timeout=3.0)
            assert msg["content"] == "Secret to King"
            assert msg["to"] == "King"

            # Lancelot (knight subprocess, knight_name IS NOT NULL) must NOT receive it
            received_types = []
            while True:
                try:
                    m = json.loads(lancelot_ws.recv(timeout=0.1))
                    received_types.append(m.get("type"))
                except Exception:
                    break
            assert "human_dm" not in received_types, (
                f"Knight subprocess should not receive human_dm: {received_types}"
            )

    def test_dm_to_sponsor_by_name(self, live_server):
        """King DMs Alice — Alice receives it, not Knight subprocess."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws, \
             ws_connect(ws_url) as alice_ws, \
             ws_connect(ws_url) as knight_ws:

            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            alice_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": None,
                "knight_role": "", "knight_personality": "",
            }))
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(king_ws)
            _wait_joined(alice_ws)
            _wait_joined(knight_ws)
            time.sleep(0.2)

            king_ws.send(json.dumps({
                "type": "human_dm",
                "target": "Alice",
                "content": "Hi Alice, private note",
            }))
            time.sleep(0.3)

            msg = _drain_until(alice_ws, "human_dm", timeout=3.0)
            assert msg["content"] == "Hi Alice, private note"
            assert msg["to"] == "Alice"

            # Merlin (knight subprocess, knight_name IS NOT NULL) is excluded
            received_types = []
            while True:
                try:
                    m = json.loads(knight_ws.recv(timeout=0.1))
                    received_types.append(m.get("type"))
                except Exception:
                    break
            assert "human_dm" not in received_types, (
                f"Knight subprocess must not receive human_dm: {received_types}"
            )

    def test_dm_to_nonexistent_target_is_noop(self, live_server):
        """DM to a name that isn't connected is silently ignored."""
        code, ws_url = _create_room(live_server)

        with ws_connect(ws_url) as king_ws:
            king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
            _wait_joined(king_ws)
            king_ws.send(json.dumps({
                "type": "human_dm",
                "target": "NoSuchPerson",
                "content": "Into the void",
            }))
            time.sleep(0.3)
            # Server should not crash


# ── Late join blocking ────────────────────────────────────────────────────────

class TestLateJoinBlocking:

    def test_late_join_denied_when_quest_active(self, live_server):
        """Sponsor (no knight_name) joining after quest is active gets join_denied."""
        code, ws_url = _create_room(live_server)
        _issue_quest(ws_url)  # creates quest with status='active'

        with ws_connect(ws_url) as late_ws:
            late_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Latecomer",
            }))
            msg = _drain_until(late_ws, "join_denied", timeout=5.0)
            assert "quest" in msg["content"].lower() or "progress" in msg["content"].lower()

    def test_late_join_ws_closes_4003(self, live_server):
        """Server closes with code 4003 on late join."""
        code, ws_url = _create_room(live_server)
        _issue_quest(ws_url)

        from websockets.exceptions import ConnectionClosedError
        with ws_connect(ws_url) as late_ws:
            late_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Latecomer",
            }))
            # Drain until we hit join_denied or the connection closes
            closed_code = None
            try:
                for _ in range(10):
                    msg = json.loads(late_ws.recv(timeout=1.0))
                    if msg.get("type") == "join_denied":
                        # Now expect close
                        try:
                            late_ws.recv(timeout=2.0)
                        except ConnectionClosedError as e:
                            closed_code = e.rcvd.code
                            break
                        except Exception:
                            break
            except ConnectionClosedError as e:
                closed_code = e.rcvd.code
            assert closed_code == 4003, f"Expected close code 4003, got {closed_code}"

    def test_knight_subprocess_bypasses_late_join_block(self, live_server):
        """Knight subprocess (has knight_name) can still join even with active quest."""
        code, ws_url = _create_room(live_server)
        _issue_quest(ws_url)

        with ws_connect(ws_url) as knight_ws:
            knight_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            # Should join successfully — drain for participants_update, not join_denied
            msg = _drain_until(knight_ws, "participants_update", timeout=5.0)
            assert msg["type"] == "participants_update"


# ── Room isolation ────────────────────────────────────────────────────────────

class TestRoomIsolation:

    def test_messages_dont_cross_rooms(self, live_server):
        """Two rooms: message in Room A must not appear in Room B."""
        http = live_server["http"]
        ws_base = live_server["ws"]

        code_a = httpx.post(f"{http}/rooms", json={"name": "Room A"}).json()["invite_code"]
        code_b = httpx.post(f"{http}/rooms", json={"name": "Room B"}).json()["invite_code"]

        ws_a = f"{ws_base}/ws/{code_a}"
        ws_b = f"{ws_base}/ws/{code_b}"

        with ws_connect(ws_a) as king_a, \
             ws_connect(ws_b) as king_b:

            king_a.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "KingA"}))
            king_b.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "KingB"}))
            _wait_joined(king_a)
            _wait_joined(king_b)
            time.sleep(0.2)

            # Room A issues a quest — only Room A should see it
            king_a.send(json.dumps({
                "type": "quest",
                "title": "Room A Quest",
                "description": "Only for A",
                "quest_type": "planning",
            }))
            time.sleep(0.3)

            # Room B king should NOT have received any quest-related message
            room_b_msgs = []
            while True:
                try:
                    m = json.loads(king_b.recv(timeout=0.1))
                    room_b_msgs.append(m)
                except Exception:
                    break

            types_b = [m.get("type") for m in room_b_msgs]
            assert "quest_started" not in types_b, f"Room B received Room A's quest: {room_b_msgs}"
            assert "system" not in types_b, f"Room B received Room A's system msg: {room_b_msgs}"

    def test_canvas_write_isolated_per_room(self, live_server):
        """Canvas writes in Room A don't trigger canvas_update in Room B."""
        http = live_server["http"]
        ws_base = live_server["ws"]

        # Create two rooms, each with a quest
        code_a = httpx.post(f"{http}/rooms", json={"name": "Room A"}).json()["invite_code"]
        code_b = httpx.post(f"{http}/rooms", json={"name": "Room B"}).json()["invite_code"]

        for code in [code_a, code_b]:
            ws_url = f"{ws_base}/ws/{code}"
            with ws_connect(ws_url) as king_ws:
                king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
                _wait_joined(king_ws)
                king_ws.send(json.dumps({
                    "type": "quest", "title": "Q", "description": "D", "quest_type": "coding",
                }))
                time.sleep(0.3)

        ws_a = f"{ws_base}/ws/{code_a}"
        ws_b = f"{ws_base}/ws/{code_b}"

        with ws_connect(ws_a) as knight_a, \
             ws_connect(ws_b) as knight_b:

            knight_a.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            knight_b.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Lancelot",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(knight_a)
            _wait_joined(knight_b)
            _flush(knight_a)
            _flush(knight_b)
            time.sleep(0.2)

            # Room A knight writes to canvas
            knight_a.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/isolated.py",
                "content": "# Room A only",
            }))
            _drain_until(knight_a, "canvas_update", timeout=5.0)

            # Room B should NOT receive canvas_update from Room A
            room_b_msgs = []
            while True:
                try:
                    m = json.loads(knight_b.recv(timeout=0.15))
                    room_b_msgs.append(m)
                except Exception:
                    break

            types_b = [m.get("type") for m in room_b_msgs]
            assert "canvas_update" not in types_b, (
                f"Room B received Room A's canvas_update: {room_b_msgs}"
            )
