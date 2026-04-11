"""
Integration tests for Canvas append-only policy and section ownership.

Verifies:
  - Canvas write by Knight → DB entry created, canvas_update broadcast
  - Canvas write by Arthur → auto-approved (approved_by_arthur=1)
  - Canvas write by Knight → pending (approved_by_arthur=0)
  - Second write to same section by Knight → canvas_overwrite arthur_event queued
  - Write to section owned by another Knight → conflict_detected arthur_event queued
  - Append-only: multiple DB rows exist for same section (no overwrite in DB)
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
    raise AssertionError(f"'{msg_type}' not received within {timeout}s")


def _wait_joined(ws, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            json.loads(ws.recv(timeout=remaining))
            return
        except Exception:
            return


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

    yield {"http": f"http://127.0.0.1:{port}", "ws": f"ws://127.0.0.1:{port}", "db": db_path}

    srv.should_exit = True
    t.join(timeout=5)


# ── Room + quest setup helper ─────────────────────────────────────────────────

def _setup_room_with_quest(live_server) -> tuple[str, str]:
    """Create room, issue quest, return (code, ws_url)."""
    http = live_server["http"]
    ws_base = live_server["ws"]
    code = httpx.post(f"{http}/rooms", json={"name": "Canvas Room"}).json()["invite_code"]
    ws_url = f"{ws_base}/ws/{code}"

    with ws_connect(ws_url) as king_ws:
        king_ws.send(json.dumps({"type": "join", "role": "king", "sponsor_name": "King"}))
        _wait_joined(king_ws)
        king_ws.send(json.dumps({
            "type": "quest", "title": "Baduk App",
            "description": "Build it", "quest_type": "coding",
        }))
        time.sleep(0.3)

    return code, ws_url


def _arthur_events(db_path: Path, event_type: str) -> list[dict]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM arthur_events WHERE event_type=? ORDER BY id", (event_type,)
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def _canvas_rows(db_path: Path, section: str) -> list[dict]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT c.* FROM canvas c
           JOIN quests q ON c.quest_id = q.id
           WHERE c.section = ? ORDER BY c.id""",
        (section,),
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestCanvasWrite:

    def test_knight_write_creates_db_entry(self, live_server):
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/board.py",
                "content": "class Board:\n    pass",
            }))
            _drain_until(ws, "canvas_update")

        rows = _canvas_rows(live_server["db"], "/src/board.py")
        assert len(rows) == 1
        assert "class Board" in rows[0]["content"]

    def test_arthur_write_is_auto_approved(self, live_server):
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({"type": "join", "role": "arthur"}))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/api.py",
                "content": "[Merlin] Build the API\n(pending)",
            }))
            _drain_until(ws, "canvas_update")

        rows = _canvas_rows(live_server["db"], "/src/api.py")
        assert len(rows) == 1
        assert rows[0]["approved_by_arthur"] == 1

    def test_knight_write_is_pending(self, live_server):
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/model.py",
                "content": "class Model:\n    pass",
            }))
            _drain_until(ws, "canvas_update")

        rows = _canvas_rows(live_server["db"], "/src/model.py")
        assert rows[0]["approved_by_arthur"] == 0

    def test_append_only_both_rows_kept(self, live_server):
        """Writing twice to same section creates 2 DB rows (no overwrite)."""
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(ws)
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/game.py",
                "content": "# first version",
            }))
            _drain_until(ws, "canvas_update")

            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/game.py",
                "content": "# second version",
            }))
            _drain_until(ws, "canvas_update")

        rows = _canvas_rows(live_server["db"], "/src/game.py")
        assert len(rows) == 2, f"Expected 2 canvas rows (append-only), got {len(rows)}"
        assert "first version" in rows[0]["content"]
        assert "second version" in rows[1]["content"]

    def test_canvas_update_broadcast_on_write(self, live_server):
        """All connected clients receive canvas_update when a knight writes."""
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as merlin_ws, \
             ws_connect(ws_url) as lancelot_ws:

            for name, ws in [("Merlin", merlin_ws), ("Lancelot", lancelot_ws)]:
                ws.send(json.dumps({
                    "type": "join", "role": "sponsor",
                    "sponsor_name": f"Sponsor_{name}", "knight_name": name,
                    "knight_role": "dev", "knight_personality": "bold",
                }))
            _wait_joined(merlin_ws)
            _wait_joined(lancelot_ws)
            time.sleep(0.2)

            merlin_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/shared.py",
                "content": "SHARED = True",
            }))

            # Both Merlin and Lancelot should get canvas_update
            _drain_until(merlin_ws, "canvas_update")
            _drain_until(lancelot_ws, "canvas_update")


class TestCanvasOwnership:

    def test_second_write_same_section_triggers_overwrite_event(self, live_server):
        """Knight writes to section that already has content → canvas_overwrite event."""
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as ws:
            ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(ws)

            # First write
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/overwrite_me.py",
                "content": "# original",
            }))
            _drain_until(ws, "canvas_update")

            # Second write to same section → should trigger canvas_overwrite
            ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/overwrite_me.py",
                "content": "# updated",
            }))
            _drain_until(ws, "canvas_update")

        events = _arthur_events(live_server["db"], "canvas_overwrite")
        assert len(events) >= 1, "canvas_overwrite arthur_event not created"
        payload = json.loads(events[0]["payload"])
        assert payload["section"] == "/src/overwrite_me.py"
        assert payload["knight"] == "Merlin"

    def test_conflict_detected_when_writing_to_others_section(self, live_server):
        """
        Arthur writes placeholder [Merlin] for a section.
        Lancelot writes to that section → conflict_detected event.
        """
        code, ws_url = _setup_room_with_quest(live_server)

        # Arthur sets ownership of /src/board.py → Merlin
        with ws_connect(ws_url) as arthur_ws:
            arthur_ws.send(json.dumps({"type": "join", "role": "arthur"}))
            _wait_joined(arthur_ws)
            arthur_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/board.py",
                "content": "[Merlin] Implement game board\n(pending)",
            }))
            _drain_until(arthur_ws, "canvas_update")

        # Lancelot tries to write to Merlin's section
        with ws_connect(ws_url) as lancelot_ws:
            lancelot_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Bob", "knight_name": "Lancelot",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            # Drain all join-time messages (participants_update + canvas_update from Arthur's write)
            time.sleep(0.3)
            while True:
                try:
                    lancelot_ws.recv(timeout=0.1)
                except Exception:
                    break

            lancelot_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/board.py",
                "content": "# Lancelot sneaking into Merlin's file",
            }))
            _drain_until(lancelot_ws, "canvas_update")

        time.sleep(0.2)  # let server finish writing arthur_event
        events = _arthur_events(live_server["db"], "conflict_detected")
        assert len(events) >= 1, "conflict_detected arthur_event not created"

        payload = json.loads(events[0]["payload"])
        assert payload["section"] == "/src/board.py"
        assert payload["assigned_owner"] == "Merlin"
        assert payload["actual_writer"] == "Lancelot"

    def test_no_conflict_owner_writes_own_section(self, live_server):
        """Merlin writing to Merlin's own section → NO conflict_detected."""
        code, ws_url = _setup_room_with_quest(live_server)

        # Arthur sets ownership → Merlin
        with ws_connect(ws_url) as arthur_ws:
            arthur_ws.send(json.dumps({"type": "join", "role": "arthur"}))
            _wait_joined(arthur_ws)
            arthur_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/owned.py",
                "content": "[Merlin] Own this file\n(pending)",
            }))
            _drain_until(arthur_ws, "canvas_update")

        # Merlin writes to own section
        with ws_connect(ws_url) as merlin_ws:
            merlin_ws.send(json.dumps({
                "type": "join", "role": "sponsor",
                "sponsor_name": "Alice", "knight_name": "Merlin",
                "knight_role": "dev", "knight_personality": "bold",
            }))
            _wait_joined(merlin_ws)
            merlin_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/owned.py",
                "content": "# Merlin's legit update",
            }))
            _drain_until(merlin_ws, "canvas_update")

        events = _arthur_events(live_server["db"], "conflict_detected")
        assert events == [], f"Unexpected conflict_detected: {events}"

    def test_arthur_overwrite_no_conflict_event(self, live_server):
        """Arthur writing twice to a section does NOT trigger canvas_overwrite."""
        code, ws_url = _setup_room_with_quest(live_server)

        with ws_connect(ws_url) as arthur_ws:
            arthur_ws.send(json.dumps({"type": "join", "role": "arthur"}))
            _wait_joined(arthur_ws)
            arthur_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/arch.py",
                "content": "[Merlin] Architecture\n(pending)",
            }))
            _drain_until(arthur_ws, "canvas_update")
            arthur_ws.send(json.dumps({
                "type": "canvas_write",
                "section": "/src/arch.py",
                "content": "[Merlin] Architecture v2\n(done)",
            }))
            _drain_until(arthur_ws, "canvas_update")

        overwrite_events = _arthur_events(live_server["db"], "canvas_overwrite")
        assert overwrite_events == [], (
            f"Arthur writes should not trigger canvas_overwrite: {overwrite_events}"
        )
