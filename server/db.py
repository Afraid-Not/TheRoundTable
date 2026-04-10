import aiosqlite
from contextlib import asynccontextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "roundtable.db"


@asynccontextmanager
async def get_db():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        yield db


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        await db.executescript(SCHEMA)
        # migrate existing DB
        for stmt in [
            "ALTER TABLE quests ADD COLUMN time_limit_seconds INTEGER DEFAULT NULL",
            "ALTER TABLE room ADD COLUMN github_repo TEXT DEFAULT NULL",
            "ALTER TABLE room ADD COLUMN github_token TEXT DEFAULT NULL",
            "ALTER TABLE quests ADD COLUMN phase_number INTEGER DEFAULT 1",
        ]:
            try:
                await db.execute(stmt)
                await db.commit()
            except Exception:
                pass  # already exists


SCHEMA = """
-- Round Table session (one server = one room)
CREATE TABLE IF NOT EXISTS room (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    invite_code TEXT    NOT NULL UNIQUE,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    dissolved_at TEXT
);

-- Participants (King, Sponsor+Knight pair)
CREATE TABLE IF NOT EXISTS participants (
    id          INTEGER PRIMARY KEY,
    room_id     INTEGER NOT NULL REFERENCES room(id),
    role        TEXT    NOT NULL CHECK(role IN ('king', 'sponsor', 'arthur')),
    sponsor_name TEXT   NOT NULL,
    knight_name  TEXT,              -- NULL for King
    knight_role  TEXT,
    knight_personality TEXT,
    joined_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    left_at     TEXT
);

-- Quests
CREATE TABLE IF NOT EXISTS quests (
    id                  INTEGER PRIMARY KEY,
    room_id             INTEGER NOT NULL REFERENCES room(id),
    title               TEXT    NOT NULL,
    description         TEXT    NOT NULL,
    type                TEXT    NOT NULL CHECK(type IN ('coding', 'planning', 'research', 'writing')),
    status              TEXT    NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'active', 'done')),
    time_limit_seconds  INTEGER DEFAULT NULL,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    completed_at        TEXT
);

-- Sessions (conversation session / work session)
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    quest_id    INTEGER NOT NULL REFERENCES quests(id),
    type        TEXT    NOT NULL CHECK(type IN ('conversation', 'work')),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'closed')),
    summary     TEXT,               -- summary saved by Arthur at session end
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    closed_at   TEXT
);

-- Full message log
-- log_type: whisper | knight_message | arthur_decision | arthur_summary | canvas_change | system
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY,
    session_id      INTEGER REFERENCES sessions(id),   -- can be NULL for system events
    log_type        TEXT    NOT NULL,
    sender_id       INTEGER REFERENCES participants(id), -- NULL for system events
    sender_label    TEXT    NOT NULL,                  -- display name (Knight A, Arthur, SYSTEM, etc.)
    target_id       INTEGER REFERENCES participants(id), -- whisper recipient
    content         TEXT    NOT NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Canvas (quest output, append-only)
CREATE TABLE IF NOT EXISTS canvas (
    id              INTEGER PRIMARY KEY,
    quest_id        INTEGER NOT NULL REFERENCES quests(id),
    section         TEXT    NOT NULL,   -- e.g. "src/main.py", "Goals", "Chapter 3"
    content         TEXT    NOT NULL,
    author_id       INTEGER REFERENCES participants(id),
    approved_by_arthur INTEGER DEFAULT 0,  -- 1 = approved by Arthur
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Arthur trigger event queue
-- Arthur polls this table to fetch events to process
CREATE TABLE IF NOT EXISTS arthur_events (
    id          INTEGER PRIMARY KEY,
    quest_id    INTEGER NOT NULL REFERENCES quests(id),
    event_type  TEXT    NOT NULL CHECK(event_type IN (
                    'role_proposal',    -- Knight proposes a role
                    'conflict_detected',-- role/work conflict detected
                    'session_closed',   -- session ended
                    'briefing_request', -- King/Sponsor requested a briefing
                    'canvas_overwrite'  -- Canvas overwrite attempt
                )),
    payload     TEXT    NOT NULL DEFAULT '{}',  -- JSON
    status      TEXT    NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'processing', 'done')),
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    processed_at TEXT
);

-- King approval requests
CREATE TABLE IF NOT EXISTS approvals (
    id          INTEGER PRIMARY KEY,
    room_id     INTEGER NOT NULL REFERENCES room(id),
    content     TEXT    NOT NULL,   -- Arthur's proposal content
    context     TEXT,               -- background description
    status      TEXT    NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'approved', 'denied', 'modified')),
    king_response TEXT,             -- King's revision content on partial approval
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    resolved_at TEXT
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_messages_session  ON messages(session_id);
CREATE INDEX IF NOT EXISTS idx_messages_log_type ON messages(log_type);
CREATE INDEX IF NOT EXISTS idx_messages_target   ON messages(target_id);
CREATE INDEX IF NOT EXISTS idx_canvas_quest      ON canvas(quest_id);
CREATE INDEX IF NOT EXISTS idx_arthur_events_status ON arthur_events(status);
CREATE INDEX IF NOT EXISTS idx_approvals_room    ON approvals(room_id);
"""
