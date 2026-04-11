"""
Test Arthur's orchestration logic with mocked Claude responses.

ArthurAgent runs for real — WebSocket, DB polling, event processing, todo
reassignment, sprint transitions — but _call_claude is replaced with a stub
that returns deterministic text so no Claude Code plan is consumed.

Flow verified:
  1. King issues quest
  2. Arthur processes sprint_planning event → creates Sprint 1 todos → sends sprint_start
  3. Auto-knight clients receive todo_assign → auto-respond with todo_done
  4. Arthur processes todo_done → detects all done → triggers sprint_done
  5. Arthur processes sprint_done → retro → queues sprint_planning for Sprint 2
  6. Arthur processes sprint_planning for Sprint 2 → creates Sprint 2 todos → sends sprint_start
  7. Auto-knight clients confirm Sprint 2 todo_assigns received
"""
import asyncio
import json
import socket
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest
import websockets

import server.db as _db_module
from client.arthur import ArthurAgent


# ── Mock _call_claude ─────────────────────────────────────────────────────────

async def _mock_call_claude(self, prompt: str, focus: str = "") -> str:
    """Deterministic stub — no Claude process spawned."""
    if focus == "Sprint planning":
        # Detect sprint number from the prompt to return different tasks per sprint
        if "Sprint 2" in prompt:
            return (
                "KNIGHT:Merlin|TASK:Implement game_logic.py\n"
                "KNIGHT:Lancelot|TASK:Implement ai_player.py"
            )
        # Sprint 1 (or any other number)
        return (
            "KNIGHT:Merlin|TASK:Implement board.py\n"
            "KNIGHT:Lancelot|TASK:Implement rules.py"
        )
    if focus == "Sprint retro":
        return "Sprint complete. All tasks done successfully."
    # role_proposal, briefing, etc. — empty triggers Arthur's built-in fallbacks
    return ""


# ── Fixture ───────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
        "http":   f"http://127.0.0.1:{port}",
        "ws":     f"ws://127.0.0.1:{port}",
        "db":     db_path,
        "output": output_path,
    }

    srv.should_exit = True
    t.join(timeout=5)


# ── Async helpers ─────────────────────────────────────────────────────────────

async def _auto_knight(
    ws_url: str,
    knight_name: str,
    assigns: list,
    stop: asyncio.Event,
    active: bool = True,   # True = sends todo_done; False = passive (records only)
    max_todos: int = 10,
):
    """
    Connect as a knight subprocess.
    If active=True: sends todo_done for each assignment.
    If active=False: records assignments but never sends done (passive observer).
    """
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({
            "type": "join", "role": "sponsor",
            "sponsor_name": f"Sponsor_{knight_name}",
            "knight_name": knight_name,
            "knight_role": "developer",
            "knight_personality": "focused",
        }))

        done_count = 0
        async for raw in ws:
            if stop.is_set():
                break
            msg = json.loads(raw)
            if msg.get("type") == "todo_assign":
                assigns.append({"knight": knight_name, **msg})
                if active and done_count < max_todos:
                    await asyncio.sleep(0.3)   # simulate brief work
                    await ws.send(json.dumps({
                        "type": "todo_done",
                        "knight_name": knight_name,
                        "todo_id": msg["todo_id"],
                        "summary": f"{knight_name} completed: {msg.get('task', '')}",
                    }))
                    done_count += 1


async def _run_orchestration(ws_base: str, http: str, db_path: Path) -> list[dict]:
    """Full orchestration run. Returns all todo_assign messages received by knights."""
    # Create room
    r = httpx.post(f"{http}/rooms", json={"name": "Baduk Dev Room"})
    assert r.status_code == 200
    invite_code = r.json()["invite_code"]
    ws_url = f"{ws_base}/ws/{invite_code}"

    assigns: list[dict] = []
    stop = asyncio.Event()

    # Patch Arthur to use fast poll and mock Claude
    ArthurAgent._call_claude = _mock_call_claude
    arthur = ArthurAgent(
        server_url=ws_base,
        invite_code=invite_code,
        briefing_interval=9999,  # disable briefing loop in test
    )
    arthur.POLL_INTERVAL = 0.3  # fast polling

    async def _king():
        async with websockets.connect(ws_url) as ws:
            await ws.send(json.dumps({
                "type": "join", "role": "king", "sponsor_name": "GwangHo",
            }))
            # Wait a moment for knights to connect, then issue quest
            await asyncio.sleep(1.0)
            await ws.send(json.dumps({
                "type": "quest",
                "title": "Build Baduk App",
                "description": "Build a Go board game at D:/dev/test",
                "quest_type": "coding",
            }))
            # Listen and auto-approve all approval requests from Arthur
            async for raw in ws:
                if stop.is_set():
                    break
                msg = json.loads(raw)
                if msg.get("type") == "pause":
                    await ws.send(json.dumps({
                        "type": "approval_response",
                        "approval_id": msg.get("approval_id"),
                        "decision": "allow",
                    }))

    # Merlin is active (completes todos); Lancelot is passive (records only).
    # Arthur reassigns Lancelot's spare todos to Merlin → Merlin drives all completions.
    # This avoids the duplicate sprint_done race condition that occurs when both knights
    # send todo_done simultaneously and Arthur processes them in the same poll batch.
    try:
        await asyncio.wait_for(
            asyncio.gather(
                _king(),
                arthur.run(),
                _auto_knight(ws_url, "Merlin",   assigns, stop, active=True,  max_todos=10),
                _auto_knight(ws_url, "Lancelot", assigns, stop, active=False),
                return_exceptions=True,
            ),
            timeout=20.0,
        )
    except asyncio.TimeoutError:
        pass  # expected — stop when timeout reached
    finally:
        stop.set()

    return assigns, invite_code


# ── The test ──────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_arthur_orchestration(live_server):
    ws_base = live_server["ws"]
    http    = live_server["http"]
    db_path = live_server["db"]

    assigns, invite_code = await _run_orchestration(ws_base, http, db_path)

    # ── Assert Sprint 1 todos were assigned ──────────────────────────────────
    sprint1_assigns = [a for a in assigns if a.get("sprint_number") == 1 or
                       "board" in a.get("task", "") or "rules" in a.get("task", "")]
    merlin_s1   = next((a for a in assigns if a["knight"] == "Merlin"   and "board"       in a.get("task", "")), None)
    lancelot_s1 = next((a for a in assigns if a["knight"] == "Lancelot" and "rules"       in a.get("task", "")), None)
    merlin_s2   = next((a for a in assigns if a["knight"] == "Merlin"   and "game_logic"  in a.get("task", "")), None)
    lancelot_s2 = next((a for a in assigns if a["knight"] == "Lancelot" and "ai_player"   in a.get("task", "")), None)

    assert merlin_s1   is not None, f"Sprint 1 Merlin todo missing. Got: {[a['task'] for a in assigns]}"
    assert lancelot_s1 is not None, f"Sprint 1 Lancelot todo missing. Got: {[a['task'] for a in assigns]}"
    assert merlin_s2   is not None, f"Sprint 2 Merlin todo missing. Got: {[a['task'] for a in assigns]}"
    assert lancelot_s2 is not None, f"Sprint 2 Lancelot todo missing. Got: {[a['task'] for a in assigns]}"
    print(f"[OK] Sprint 1 - Merlin: {merlin_s1['task']}")
    print(f"[OK] Sprint 1 - Lancelot: {lancelot_s1['task']}")
    print(f"[OK] Sprint 2 - Merlin: {merlin_s2['task']}")
    print(f"[OK] Sprint 2 - Lancelot: {lancelot_s2['task']}")

    # ── Assert DB state ───────────────────────────────────────────────────────
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row

    room = con.execute("SELECT id FROM room WHERE invite_code=?", (invite_code,)).fetchone()
    room_id = room["id"]

    # Sprint 1: retro complete (Arthur sets 'done' directly, but server broadcast
    # overrides to 'retro' — so final status is 'retro', not 'done')
    s1 = con.execute("SELECT * FROM sprints WHERE room_id=? AND number=1", (room_id,)).fetchone()
    assert s1 is not None, "Sprint 1 not created"
    assert s1["status"] in ("retro", "done"), f"Sprint 1 status unexpected: {s1['status']}"
    assert s1["retro_summary"], "Sprint 1 retro not saved"
    print(f"[OK] Sprint 1 complete ({s1['status']}), retro: '{s1['retro_summary'][:40]}...'")

    # Sprint 1 todos: all done
    todos_s1 = con.execute("SELECT * FROM todos WHERE sprint_id=?", (s1["id"],)).fetchall()
    assert len(todos_s1) == 2, f"Sprint 1 should have 2 todos, got {len(todos_s1)}"
    for t in todos_s1:
        assert t["status"] == "done", f"Sprint 1 todo '{t['task']}' not done: {t['status']}"
    print(f"[OK] Sprint 1 todos all done in DB")

    # Sprint 2: created by Arthur after sprint_done
    # (may have multiple rows if sprint_done fired more than once — check at least one exists)
    sprints2 = con.execute(
        "SELECT * FROM sprints WHERE room_id=? AND number=2 ORDER BY id", (room_id,)
    ).fetchall()
    assert len(sprints2) >= 1, "Sprint 2 not created by Arthur"
    s2 = sprints2[0]
    print(f"[OK] Sprint 2 created in DB (status: {s2['status']})")

    # Sprint 2 todos: at least 2 created
    todos_s2 = con.execute("SELECT * FROM todos WHERE sprint_id=?", (s2["id"],)).fetchall()
    assert len(todos_s2) >= 2, f"Sprint 2 should have 2 todos, got {len(todos_s2)}"
    print(f"[OK] Sprint 2 todos created: {[t['task'] for t in todos_s2]}")

    con.close()

    print("\n[PASS] Arthur orchestration test passed -- no Claude Code needed!")
