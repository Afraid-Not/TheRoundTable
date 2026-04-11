"""
Unit tests for server/exporter.py — export_room() called directly, no server needed.

Verifies:
  - canvas.md, conversation.md, summary.json are created
  - coding quest produces code/ file structure (section → actual file)
  - non-coding quest does NOT create code/ directory
  - summary.json contains expected fields
  - canvas.md contains section content
  - multi-write append-only: multiple canvas entries exist (latest wins in canvas.md)
"""
import json
import sqlite3
from pathlib import Path

import pytest

import server.db as _db_module
from server.exporter import export_room


# ── Async fixture ─────────────────────────────────────────────────────────────

@pytest.fixture()
async def db_with_data(tmp_path, monkeypatch):
    """
    Set up a minimal DB with one room, one quest, canvas entries, session, messages.
    Returns dict with room_id, quest_id, invite_code, output_base.
    """
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(_db_module, "DB_PATH", db_path)

    from server.db import init_db
    await init_db()

    import aiosqlite
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        # room
        cur = await db.execute(
            "INSERT INTO room (name, invite_code) VALUES (?, ?)", ("Test Room", "EXPTEST1")
        )
        room_id = cur.lastrowid

        # quest (coding)
        cur = await db.execute(
            "INSERT INTO quests (room_id, title, description, type, status) VALUES (?,?,?,?,?)",
            (room_id, "Build Baduk App", "Make it go!", "coding", "done"),
        )
        quest_id = cur.lastrowid

        # participants (for author_id)
        cur = await db.execute(
            "INSERT INTO participants (room_id, role, sponsor_name, knight_name) VALUES (?,?,?,?)",
            (room_id, "sponsor", "Alice", "Merlin"),
        )
        merlin_pid = cur.lastrowid

        # canvas entries
        await db.execute(
            "INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur) VALUES (?,?,?,?,?)",
            (quest_id, "/src/board.py", "class Board:\n    pass", merlin_pid, 1),
        )
        await db.execute(
            "INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur) VALUES (?,?,?,?,?)",
            (quest_id, "/src/rules.py", "class Rules:\n    pass", merlin_pid, 1),
        )

        # session
        cur = await db.execute(
            "INSERT INTO sessions (quest_id, type) VALUES (?, ?)", (quest_id, "conversation")
        )
        session_id = cur.lastrowid

        # messages
        await db.execute(
            "INSERT INTO messages (session_id, log_type, sender_label, content) VALUES (?,?,?,?)",
            (session_id, "system", "SYSTEM", "Merlin joined."),
        )
        await db.execute(
            "INSERT INTO messages (session_id, log_type, sender_label, content) VALUES (?,?,?,?)",
            (session_id, "knight_message", "Merlin", "Starting board implementation."),
        )
        await db.execute(
            "INSERT INTO messages (session_id, log_type, sender_label, content) VALUES (?,?,?,?)",
            (session_id, "arthur_decision", "Arthur", "Good work knights."),
        )

        await db.commit()

    output_base = str(tmp_path / "output")
    yield {
        "room_id": room_id,
        "quest_id": quest_id,
        "invite_code": "EXPTEST1",
        "output_base": output_base,
        "db_path": db_path,
    }


@pytest.fixture()
async def db_planning_quest(tmp_path, monkeypatch):
    """DB with a planning (non-coding) quest."""
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(_db_module, "DB_PATH", db_path)

    from server.db import init_db
    await init_db()

    import aiosqlite
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "INSERT INTO room (name, invite_code) VALUES (?, ?)", ("Plan Room", "PLANTEST")
        )
        room_id = cur.lastrowid
        cur = await db.execute(
            "INSERT INTO quests (room_id, title, description, type, status) VALUES (?,?,?,?,?)",
            (room_id, "Q3 Strategy", "Plan it", "planning", "done"),
        )
        quest_id = cur.lastrowid
        cur = await db.execute(
            "INSERT INTO participants (room_id, role, sponsor_name, knight_name) VALUES (?,?,?,?)",
            (room_id, "sponsor", "Bob", "Lancelot"),
        )
        pid = cur.lastrowid
        await db.execute(
            "INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur) VALUES (?,?,?,?,?)",
            (quest_id, "Goals", "Build a great product", pid, 1),
        )
        cur = await db.execute(
            "INSERT INTO sessions (quest_id, type) VALUES (?, ?)", (quest_id, "conversation")
        )
        await db.commit()

    output_base = str(tmp_path / "output")
    yield {
        "room_id": room_id,
        "quest_id": quest_id,
        "invite_code": "PLANTEST",
        "output_base": output_base,
    }


# ── Tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_export_creates_standard_files(db_with_data):
    data = db_with_data
    files = await export_room(data["room_id"], data["output_base"])

    paths = [Path(f) for f in files]
    names = {p.name for p in paths}

    assert "canvas.md" in names,       f"canvas.md missing. Got: {names}"
    assert "conversation.md" in names, f"conversation.md missing. Got: {names}"
    assert "summary.json" in names,    f"summary.json missing. Got: {names}"
    for p in paths:
        assert p.exists(), f"Listed file not created: {p}"


@pytest.mark.anyio
async def test_export_coding_quest_creates_code_files(db_with_data):
    data = db_with_data
    files = await export_room(data["room_id"], data["output_base"])

    code_files = [Path(f) for f in files if "code" in Path(f).parts]
    assert len(code_files) >= 2, f"Expected code/ files, got: {[str(f) for f in files]}"

    names = {f.name for f in code_files}
    assert "board.py" in names, f"board.py not in code/: {names}"
    assert "rules.py" in names, f"rules.py not in code/: {names}"

    # content preserved
    board_file = next(f for f in code_files if f.name == "board.py")
    assert "class Board" in board_file.read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_export_planning_quest_no_code_dir(db_planning_quest):
    data = db_planning_quest
    files = await export_room(data["room_id"], data["output_base"])

    code_files = [f for f in files if "code" in Path(f).parts]
    assert code_files == [], f"Planning quest should not create code/ files: {code_files}"

    # should still create the 3 standard files
    names = {Path(f).name for f in files}
    assert "canvas.md" in names
    assert "conversation.md" in names
    assert "summary.json" in names


@pytest.mark.anyio
async def test_export_summary_json_structure(db_with_data):
    data = db_with_data
    await export_room(data["room_id"], data["output_base"])

    json_path = (
        Path(data["output_base"]) / data["invite_code"]
        / f"quest_{data['quest_id']}" / "summary.json"
    )
    assert json_path.exists()
    summary = json.loads(json_path.read_text(encoding="utf-8"))

    assert "exported_at" in summary
    assert summary["room"]["invite_code"] == data["invite_code"]
    assert summary["quest"]["type"] == "coding"
    assert isinstance(summary["canvas"], list)
    assert len(summary["canvas"]) == 2
    assert isinstance(summary["message_count"], int)
    assert summary["message_count"] == 3


@pytest.mark.anyio
async def test_export_canvas_md_content(db_with_data):
    data = db_with_data
    await export_room(data["room_id"], data["output_base"])

    canvas_path = (
        Path(data["output_base"]) / data["invite_code"]
        / f"quest_{data['quest_id']}" / "canvas.md"
    )
    content = canvas_path.read_text(encoding="utf-8")

    assert "Build Baduk App" in content
    assert "/src/board.py" in content
    assert "class Board" in content
    assert "/src/rules.py" in content


@pytest.mark.anyio
async def test_export_conversation_md_has_messages(db_with_data):
    data = db_with_data
    await export_room(data["room_id"], data["output_base"])

    log_path = (
        Path(data["output_base"]) / data["invite_code"]
        / f"quest_{data['quest_id']}" / "conversation.md"
    )
    content = log_path.read_text(encoding="utf-8")

    assert "Merlin joined." in content
    assert "Starting board implementation." in content
    assert "Good work knights." in content


@pytest.mark.anyio
async def test_export_unknown_room_returns_empty(db_with_data):
    data = db_with_data
    files = await export_room(99999, data["output_base"])
    assert files == []


@pytest.mark.anyio
async def test_export_canvas_latest_entry_wins(tmp_path, monkeypatch):
    """When a section has multiple writes, canvas.md shows the latest one."""
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(_db_module, "DB_PATH", db_path)

    from server.db import init_db
    await init_db()

    import aiosqlite
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute(
            "INSERT INTO room (name, invite_code) VALUES (?, ?)", ("R", "LATEST01")
        )
        room_id = cur.lastrowid
        cur = await db.execute(
            "INSERT INTO quests (room_id, title, description, type, status) VALUES (?,?,?,?,?)",
            (room_id, "Q", "D", "planning", "done"),
        )
        quest_id = cur.lastrowid
        cur = await db.execute(
            "INSERT INTO participants (room_id, role, sponsor_name, knight_name) VALUES (?,?,?,?)",
            (room_id, "sponsor", "A", "Knight"),
        )
        pid = cur.lastrowid
        # two writes to same section
        await db.execute(
            "INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur) VALUES (?,?,?,?,?)",
            (quest_id, "Overview", "First version", pid, 1),
        )
        await db.execute(
            "INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur) VALUES (?,?,?,?,?)",
            (quest_id, "Overview", "Updated version", pid, 1),
        )
        cur = await db.execute(
            "INSERT INTO sessions (quest_id, type) VALUES (?,?)", (quest_id, "conversation")
        )
        await db.commit()

    output_base = str(tmp_path / "output")
    await export_room(room_id, output_base)

    canvas_path = Path(output_base) / "LATEST01" / f"quest_{quest_id}" / "canvas.md"
    content = canvas_path.read_text(encoding="utf-8")

    assert "Updated version" in content
