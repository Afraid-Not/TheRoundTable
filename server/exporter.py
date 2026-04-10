"""
Exporter — saves room data to local files on dissolve

Output structure:
  output/{invite_code}/
    quest_{id}/
      canvas.md          — Canvas content by section (Markdown)
      conversation.md    — full conversation log (Markdown)
      summary.json       — metadata + Canvas JSON
      code/              — actual file structure for coding quests
        src/main.py
        src/api.py
        ...
"""

import json
from datetime import datetime
from pathlib import Path

from server.db import get_db


async def export_room(room_id: int, output_base: str = "./output") -> list[str]:
    """Export all room data to files. Returns a list of created file paths."""

    async with get_db() as db:
        cur = await db.execute("SELECT * FROM room WHERE id = ?", (room_id,))
        room = await cur.fetchone()
        cur = await db.execute(
            "SELECT * FROM quests WHERE room_id = ? ORDER BY created_at",
            (room_id,),
        )
        quests = await cur.fetchall()

    if not room:
        return []

    invite_code = room["invite_code"]
    output_dir = Path(output_base) / invite_code
    output_dir.mkdir(parents=True, exist_ok=True)

    created: list[str] = []

    for quest in quests:
        quest_id = quest["id"]

        async with get_db() as db:
            cur = await db.execute(
                "SELECT * FROM canvas WHERE quest_id = ? ORDER BY created_at",
                (quest_id,),
            )
            canvas_entries = await cur.fetchall()

            cur = await db.execute(
                """SELECT m.* FROM messages m
                   JOIN sessions s ON m.session_id = s.id
                   WHERE s.quest_id = ? ORDER BY m.id""",
                (quest_id,),
            )
            messages = await cur.fetchall()

            cur = await db.execute(
                "SELECT * FROM sessions WHERE quest_id = ? ORDER BY created_at",
                (quest_id,),
            )
            sessions = await cur.fetchall()

        quest_dir = output_dir / f"quest_{quest_id}"
        quest_dir.mkdir(parents=True, exist_ok=True)

        # coding quest → actual file structure
        if quest["type"] == "coding":
            for entry in canvas_entries:
                section = entry["section"].lstrip("/")
                file_path = quest_dir / "code" / section
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(entry["content"], encoding="utf-8")
                created.append(str(file_path))

        # Canvas Markdown output
        canvas_path = quest_dir / "canvas.md"
        canvas_path.write_text(
            _build_canvas_md(quest, canvas_entries), encoding="utf-8"
        )
        created.append(str(canvas_path))

        # Conversation log Markdown output
        log_path = quest_dir / "conversation.md"
        log_path.write_text(
            _build_log_md(quest, sessions, messages), encoding="utf-8"
        )
        created.append(str(log_path))

        # summary.json
        json_path = quest_dir / "summary.json"
        json_path.write_text(
            json.dumps(
                {
                    "exported_at": datetime.utcnow().isoformat(),
                    "room": {"id": room_id, "name": room["name"], "invite_code": invite_code},
                    "quest": dict(quest),
                    "canvas": [dict(e) for e in canvas_entries],
                    "sessions": [dict(s) for s in sessions],
                    "message_count": len(messages),
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        created.append(str(json_path))

    return created


# ---------------------------------------------------------------------------
# Markdown builders
# ---------------------------------------------------------------------------

def _build_canvas_md(quest, canvas_entries) -> str:
    lines = [
        f"# Canvas: {quest['title']}",
        f"*Type: {quest['type']} | Status: {quest['status']}*",
        "",
    ]

    # latest entry per section only
    latest: dict[str, object] = {}
    for entry in canvas_entries:
        latest[entry["section"]] = entry

    for section, entry in latest.items():
        mark = "✓" if entry["approved_by_arthur"] else "⏳"
        lines += [f"## {section} {mark}", "", entry["content"], ""]

    return "\n".join(lines)


def _build_log_md(quest, sessions, messages) -> str:
    lines = [
        f"# Conversation Log: {quest['title']}",
        f"*Type: {quest['type']}*",
        "",
    ]

    session_map = {s["id"]: s for s in sessions}
    current_sid = None

    for msg in messages:
        sid = msg["session_id"]
        if sid != current_sid:
            current_sid = sid
            s = session_map.get(sid)
            if s:
                lines += [f"## Session {sid} — {s['type']}", ""]

        log_type = msg["log_type"]
        sender = msg["sender_label"] or ""
        content = msg["content"] or ""

        if log_type == "system":
            lines += [f"> {content}", ""]
        elif log_type == "whisper":
            lines += [f"*[Whisper] {sender} → {content}*", ""]
        elif log_type in ("arthur_decision", "arthur_summary"):
            lines += [f"**[Arthur]** {content}", ""]
        else:
            lines += [f"**{sender}**: {content}", ""]

    return "\n".join(lines)
