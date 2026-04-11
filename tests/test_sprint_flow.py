"""
Integration test: full sprint flow — no Claude Code instances needed.

Scenario (baduk app coding quest):
  Sprint 1: 3 todos
    - Todo 1 → Merlin    (Implement board.py)
    - Todo 2 → Lancelot  (Implement rules.py)
    - Todo 3 → "None"    (orphan — Implement ui.py)

  Flow:
    1. King issues coding quest
    2. Mock Arthur inserts sprint + todos into DB, sends sprint_start
    3. Server assigns Todo 1 → Merlin, Todo 2 → Lancelot
    4. Merlin completes Todo 1
    5. Mock Arthur reassigns orphan Todo 3 to Merlin
    6. Lancelot completes Todo 2
    7. Merlin completes Todo 3
    8. Mock Arthur sends sprint_retro, starts Sprint 2
    9. Sprint 2 todos assigned to both knights

Dependencies (install if missing):
    uv pip install pytest httpx websockets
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

# ── Patch DB_PATH before anything else ──────────────────────────────────────
import server.db as _db_module


# ── Helpers ──────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def drain_until(ws, msg_type: str, timeout: float = 5.0, max_msgs: int = 40) -> dict:
    """Read from ws until a message with `msg_type` arrives."""
    deadline = time.monotonic() + timeout
    for _ in range(max_msgs):
        remaining = max(0.1, deadline - time.monotonic())
        raw = ws.recv(timeout=remaining)
        data = json.loads(raw)
        if data.get("type") == msg_type:
            return data
    raise AssertionError(f"'{msg_type}' not received within {max_msgs} messages")


# ── DB helper: set up Sprint 1 with todos ────────────────────────────────────

def _insert_sprint1(db_path: Path, invite_code: str):
    """Insert Sprint 1 + 3 todos. Todo 3 is orphan (knight_name='None')."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        room = con.execute(
            "SELECT id FROM room WHERE invite_code=?", (invite_code,)
        ).fetchone()
        room_id = room["id"]

        quest = con.execute(
            "SELECT id FROM quests WHERE room_id=? AND status='active' "
            "ORDER BY created_at DESC LIMIT 1",
            (room_id,),
        ).fetchone()
        quest_id = quest["id"]

        c = con.execute(
            "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?,?,1,'planning')",
            (room_id, quest_id),
        )
        sprint_id = c.lastrowid

        todo_ids = []
        for knight, task in [
            ("Merlin",   "Implement board.py"),
            ("Lancelot", "Implement rules.py"),
            ("None",     "Implement ui.py"),   # orphan — will be reassigned
        ]:
            c = con.execute(
                "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?,?,?,'pending')",
                (sprint_id, knight, task),
            )
            todo_ids.append(c.lastrowid)

        con.commit()
        return quest_id, room_id, sprint_id, todo_ids
    finally:
        con.close()


def _reassign_todo(db_path: Path, todo_id: int, knight_name: str):
    con = sqlite3.connect(db_path)
    try:
        con.execute("UPDATE todos SET knight_name=? WHERE id=?", (knight_name, todo_id))
        con.commit()
    finally:
        con.close()


def _insert_sprint2(db_path: Path, room_id: int, quest_id: int, sprint1_id: int):
    """Mark Sprint 1 done, insert Sprint 2 + 2 todos."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        con.execute(
            "UPDATE sprints SET status='done', completed_at=datetime('now') WHERE id=?",
            (sprint1_id,),
        )
        c = con.execute(
            "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?,?,2,'planning')",
            (room_id, quest_id),
        )
        sprint2_id = c.lastrowid

        todo2_ids = []
        for knight, task in [
            ("Merlin",   "Implement game_logic.py"),
            ("Lancelot", "Implement ai_player.py"),
        ]:
            c = con.execute(
                "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?,?,?,'pending')",
                (sprint2_id, knight, task),
            )
            todo2_ids.append(c.lastrowid)

        con.commit()
        return sprint2_id, todo2_ids
    finally:
        con.close()


def _verify_final_state(db_path: Path, invite_code: str):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        room = con.execute("SELECT id FROM room WHERE invite_code=?", (invite_code,)).fetchone()
        room_id = room["id"]

        # Sprint 1 should be done
        s1 = con.execute(
            "SELECT * FROM sprints WHERE room_id=? AND number=1", (room_id,)
        ).fetchone()
        assert s1 is not None, "Sprint 1 missing"
        assert s1["status"] == "done", f"Sprint 1 status: {s1['status']}"

        # All Sprint 1 todos should be done
        todos1 = con.execute(
            "SELECT * FROM todos WHERE sprint_id=?", (s1["id"],)
        ).fetchall()
        for t in todos1:
            assert t["status"] == "done", f"Sprint 1 todo '{t['task']}' not done: {t['status']}"

        # Sprint 2 should be active
        s2 = con.execute(
            "SELECT * FROM sprints WHERE room_id=? AND number=2", (room_id,)
        ).fetchone()
        assert s2 is not None, "Sprint 2 missing"
        assert s2["status"] == "active", f"Sprint 2 status: {s2['status']}"
    finally:
        con.close()


# ── Fixture: live test server ─────────────────────────────────────────────────

@pytest.fixture()
def live_server(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    output_path = tmp_path / "output"
    monkeypatch.setattr(_db_module, "DB_PATH", db_path)

    from server import main as _main
    # Reset module-level state between test runs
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

    # Wait for server to accept connections
    for _ in range(60):
        try:
            httpx.get(f"http://127.0.0.1:{port}/docs", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    else:
        pytest.fail("Test server did not start in time")

    yield {
        "http":   f"http://127.0.0.1:{port}",
        "ws":     f"ws://127.0.0.1:{port}",
        "db":     db_path,
        "output": output_path,
    }

    srv.should_exit = True
    t.join(timeout=5)


# ── The test ──────────────────────────────────────────────────────────────────

def test_full_sprint_flow(live_server):
    http        = live_server["http"]
    ws_base     = live_server["ws"]
    db_path     = live_server["db"]
    output_path = live_server["output"]

    # ── 1. Create room ────────────────────────────────────────────────────────
    r = httpx.post(f"{http}/rooms", json={"name": "Baduk Dev Room"})
    assert r.status_code == 200, r.text
    invite_code = r.json()["invite_code"]
    ws_url = f"{ws_base}/ws/{invite_code}"

    with (
        ws_connect(ws_url) as king_ws,
        ws_connect(ws_url) as arthur_ws,
        ws_connect(ws_url) as merlin_ws,
        ws_connect(ws_url) as lancelot_ws,
    ):
        # ── 2. Everyone joins ─────────────────────────────────────────────────
        king_ws.send(json.dumps({
            "type": "join", "role": "king", "sponsor_name": "GwangHo",
        }))
        arthur_ws.send(json.dumps({
            "type": "join", "role": "arthur", "sponsor_name": "Arthur",
        }))
        # Knights carry knight_name → bypass King approval gate
        merlin_ws.send(json.dumps({
            "type": "join", "role": "sponsor",
            "sponsor_name": "Alice", "knight_name": "Merlin",
            "knight_role": "backend", "knight_personality": "focused",
        }))
        lancelot_ws.send(json.dumps({
            "type": "join", "role": "sponsor",
            "sponsor_name": "Bob", "knight_name": "Lancelot",
            "knight_role": "frontend", "knight_personality": "creative",
        }))

        time.sleep(0.3)

        # ── 3. King issues quest ──────────────────────────────────────────────
        king_ws.send(json.dumps({
            "type": "quest",
            "title": "Build Baduk App",
            "description": "Build a Go board game at D:/dev/test",
            "quest_type": "coding",
        }))
        time.sleep(0.3)

        # ── 4. Mock Arthur: write Sprint 1 + todos to DB ──────────────────────
        # Real Arthur would process the sprint_planning arthur_event and do this.
        quest_id, room_id, sprint_id, todo_ids = _insert_sprint1(db_path, invite_code)

        # Arthur tells server: sprint is starting (server activates sprint + routes todo_assign)
        arthur_ws.send(json.dumps({
            "type": "sprint_start",
            "sprint_id": sprint_id,
            "number": 1,
            "todos": [
                {"knight_name": "Merlin",   "todo_id": todo_ids[0], "task": "Implement board.py"},
                {"knight_name": "Lancelot", "todo_id": todo_ids[1], "task": "Implement rules.py"},
                # Todo 3 ("None") is intentionally NOT in sprint_start → orphan
            ],
        }))
        time.sleep(0.3)

        # ── 5. Assert: Knights received their todos ───────────────────────────
        merlin_todo = drain_until(merlin_ws, "todo_assign")
        assert merlin_todo["todo_id"] == todo_ids[0], "Merlin got wrong todo"
        assert merlin_todo["task"] == "Implement board.py"
        print(f"[OK] Merlin assigned: {merlin_todo['task']}")

        lancelot_todo = drain_until(lancelot_ws, "todo_assign")
        assert lancelot_todo["todo_id"] == todo_ids[1], "Lancelot got wrong todo"
        assert lancelot_todo["task"] == "Implement rules.py"
        print(f"[OK] Lancelot assigned: {lancelot_todo['task']}")

        # ── 6. Merlin completes Todo 1 ────────────────────────────────────────
        merlin_ws.send(json.dumps({
            "type": "todo_done",
            "knight_name": "Merlin",
            "todo_id": todo_ids[0],
            "summary": "board.py implemented",
        }))
        time.sleep(0.2)

        # ── 7. Arthur receives todo_done_notify ───────────────────────────────
        notify1 = drain_until(arthur_ws, "todo_done_notify")
        assert notify1["todo_id"] == todo_ids[0]
        assert notify1["knight_name"] == "Merlin"
        print(f"[OK] Arthur notified: Merlin done with todo #{todo_ids[0]}")

        # ── 8. Mock Arthur: reassign orphan Todo 3 → Merlin ──────────────────
        _reassign_todo(db_path, todo_ids[2], "Merlin")
        arthur_ws.send(json.dumps({
            "type": "todo_assign",
            "knight_name": "Merlin",
            "todo_id": todo_ids[2],
            "task": "Implement ui.py",
        }))
        time.sleep(0.2)

        # ── 9. Assert: Merlin got orphan todo ────────────────────────────────
        merlin_todo2 = drain_until(merlin_ws, "todo_assign")
        assert merlin_todo2["todo_id"] == todo_ids[2]
        assert merlin_todo2["task"] == "Implement ui.py"
        print(f"[OK] Orphan todo reassigned to Merlin: {merlin_todo2['task']}")

        # ── 10. Lancelot completes Todo 2 ────────────────────────────────────
        lancelot_ws.send(json.dumps({
            "type": "todo_done",
            "knight_name": "Lancelot",
            "todo_id": todo_ids[1],
            "summary": "rules.py implemented",
        }))
        time.sleep(0.2)
        notify2 = drain_until(arthur_ws, "todo_done_notify")
        assert notify2["todo_id"] == todo_ids[1]
        print(f"[OK] Arthur notified: Lancelot done with todo #{todo_ids[1]}")

        # ── 11. Merlin completes Todo 3 (the reassigned orphan) ───────────────
        merlin_ws.send(json.dumps({
            "type": "todo_done",
            "knight_name": "Merlin",
            "todo_id": todo_ids[2],
            "summary": "ui.py implemented",
        }))
        time.sleep(0.2)
        notify3 = drain_until(arthur_ws, "todo_done_notify")
        assert notify3["todo_id"] == todo_ids[2]
        print(f"[OK] Arthur notified: Merlin done with todo #{todo_ids[2]}")

        # ── 12. All todos done → Mock Arthur ends Sprint 1, starts Sprint 2 ──
        arthur_ws.send(json.dumps({
            "type": "sprint_retro",
            "sprint_id": sprint_id,
            "content": "Sprint 1 complete. board.py, rules.py, ui.py done.",
        }))
        time.sleep(0.1)

        sprint2_id, todo2_ids = _insert_sprint2(db_path, room_id, quest_id, sprint_id)

        arthur_ws.send(json.dumps({
            "type": "sprint_start",
            "sprint_id": sprint2_id,
            "number": 2,
            "todos": [
                {"knight_name": "Merlin",   "todo_id": todo2_ids[0], "task": "Implement game_logic.py"},
                {"knight_name": "Lancelot", "todo_id": todo2_ids[1], "task": "Implement ai_player.py"},
            ],
        }))
        time.sleep(0.3)

        # ── 13. Assert: Sprint 2 todos assigned ──────────────────────────────
        merlin_s2 = drain_until(merlin_ws, "todo_assign")
        assert merlin_s2["task"] == "Implement game_logic.py"
        print(f"[OK] Sprint 2 - Merlin assigned: {merlin_s2['task']}")

        lancelot_s2 = drain_until(lancelot_ws, "todo_assign")
        assert lancelot_s2["task"] == "Implement ai_player.py"
        print(f"[OK] Sprint 2 - Lancelot assigned: {lancelot_s2['task']}")

        # ── 14. Verify DB state ───────────────────────────────────────────────
        _verify_final_state(db_path, invite_code)
        print("[OK] DB state verified: Sprint 1 done, Sprint 2 active")

        # ── 15. King marks quest done → triggers export_room ─────────────────
        king_ws.send(json.dumps({"type": "quest_done"}))
        time.sleep(0.5)

        # ── 16. Verify export files were created ──────────────────────────────
        quest_dir = output_path / invite_code / "quest_1"
        assert quest_dir.exists(), f"Export dir missing: {quest_dir}"

        canvas_md   = quest_dir / "canvas.md"
        conv_md     = quest_dir / "conversation.md"
        summary_json = quest_dir / "summary.json"

        assert canvas_md.exists(),    "canvas.md not exported"
        assert conv_md.exists(),      "conversation.md not exported"
        assert summary_json.exists(), "summary.json not exported"

        import json as _json
        summary = _json.loads(summary_json.read_text(encoding="utf-8"))
        assert summary["quest"]["title"] == "Build Baduk App"
        assert summary["quest"]["status"] == "done"
        assert summary["room"]["invite_code"] == invite_code

        print(f"[OK] Export verified: {canvas_md.name}, {conv_md.name}, {summary_json.name}")
        print(f"     -> {quest_dir}")

    print("\n[PASS] Full sprint flow test passed -- no Claude Code instances needed!")
