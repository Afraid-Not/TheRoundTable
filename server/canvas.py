"""
Canvas management module

Principles:
- append-only: content is appended to existing sections
- overwrite is only permitted after Arthur's approval
- each section is managed independently
"""

from server.db import get_db


async def append_canvas(
    quest_id: int,
    section: str,
    content: str,
    author_id: int,
    approved_by_arthur: bool = False,
) -> int:
    """Add content to a Canvas section. Returns the new row id."""
    async with get_db() as db:
        cur = await db.execute(
            """INSERT INTO canvas (quest_id, section, content, author_id, approved_by_arthur)
               VALUES (?, ?, ?, ?, ?)""",
            (quest_id, section, content, author_id, 1 if approved_by_arthur else 0),
        )
        await db.commit()
        return cur.lastrowid


async def get_canvas(quest_id: int) -> list[dict]:
    """Return the full Canvas content for a quest (latest order per section)"""
    async with get_db() as db:
        cur = await db.execute(
            """SELECT section, content, author_id, approved_by_arthur, created_at
               FROM canvas WHERE quest_id = ? ORDER BY id""",
            (quest_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_canvas_summary(quest_id: int) -> list[dict]:
    """Return only the latest entry per section (for Canvas status overview)"""
    async with get_db() as db:
        cur = await db.execute(
            """SELECT section, content, approved_by_arthur, created_at
               FROM canvas
               WHERE quest_id = ? AND id IN (
                   SELECT MAX(id) FROM canvas WHERE quest_id = ? GROUP BY section
               )
               ORDER BY section""",
            (quest_id, quest_id),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def approve_canvas_entry(canvas_id: int):
    """Arthur approves a Canvas entry"""
    async with get_db() as db:
        await db.execute(
            "UPDATE canvas SET approved_by_arthur = 1 WHERE id = ?",
            (canvas_id,),
        )
        await db.commit()


async def get_canvas_history(quest_id: int) -> list[dict]:
    """Return full canvas history with author labels (for diff view)"""
    async with get_db() as db:
        cur = await db.execute(
            """SELECT c.section, c.content, c.approved_by_arthur, c.created_at,
                      COALESCE(p.knight_name, p.sponsor_name, 'Unknown') as author_name
               FROM canvas c
               LEFT JOIN participants p ON c.author_id = p.id
               WHERE c.quest_id = ?
               ORDER BY c.id""",
            (quest_id,),
        )
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_section_owner(quest_id: int, section: str) -> str | None:
    """Return the assigned Knight owner of a section from Arthur's placeholder.
    Arthur writes placeholders in the format: '[KnightName] description\\n(pending)'
    """
    async with get_db() as db:
        cur = await db.execute(
            """SELECT content FROM canvas
               WHERE quest_id = ? AND section = ? AND approved_by_arthur = 1
               ORDER BY id ASC LIMIT 1""",
            (quest_id, section),
        )
        row = await cur.fetchone()
    if not row:
        return None
    content = row["content"]
    if content.startswith("["):
        end = content.find("]")
        if end > 0:
            return content[1:end]
    return None
