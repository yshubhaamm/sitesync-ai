"""SQLite connection + schema initialisation (stdlib sqlite3, no ORM)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    state_meta  TEXT NOT NULL DEFAULT '{}'          -- unmapped activities, generic delays (JSON)
);

CREATE TABLE IF NOT EXISTS import_batches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   TEXT NOT NULL REFERENCES projects(id),
    source       TEXT NOT NULL,                      -- 'paste' | 'file'
    filename     TEXT,
    imported_at  TEXT NOT NULL,
    summary_json TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    batch_id    INTEGER REFERENCES import_batches(id),
    message_key TEXT NOT NULL,                       -- sha1(project|timestamp|sender|text): makes re-imports idempotent
    sent_at     TEXT,
    sender      TEXT,
    text        TEXT NOT NULL,
    UNIQUE (project_id, message_key)
);

CREATE TABLE IF NOT EXISTS events (
    id                TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(id),
    message_id        INTEGER REFERENCES messages(id),
    segment_index     INTEGER NOT NULL DEFAULT 0,
    occurred_at       TEXT,                          -- when the message was sent (ISO, local time of the chat)
    sender            TEXT,
    event_type        TEXT NOT NULL,                 -- UNKNOWN = construction-looking text that was not understood
    activity          TEXT,
    material          TEXT,
    quantity          REAL,
    unit              TEXT,
    worker_count      INTEGER,
    percent_complete  REAL,
    status            TEXT,
    event_date        TEXT,                          -- date the update refers to (e.g. "kal" resolved)
    event_time        TEXT,
    location          TEXT,
    reason            TEXT,
    original_text     TEXT NOT NULL,
    normalized_text   TEXT NOT NULL,
    confidence        REAL NOT NULL,
    review_status     TEXT NOT NULL,                 -- accepted | needs_review | rejected
    review_flags      TEXT NOT NULL DEFAULT '[]',
    note              TEXT,                          -- human-readable reason for review / not understood
    extraction_method TEXT NOT NULL DEFAULT 'rules', -- rules | llm
    is_duplicate      INTEGER NOT NULL DEFAULT 0,
    duplicate_of      TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_project_time ON events(project_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_events_dedup ON events(project_id, sender, normalized_text);

CREATE TABLE IF NOT EXISTS milestones (
    project_id             TEXT NOT NULL REFERENCES projects(id),
    milestone_id           TEXT NOT NULL,
    name                   TEXT NOT NULL,
    ord                    INTEGER NOT NULL,
    weight                 REAL NOT NULL DEFAULT 1.0,
    completion_activities  TEXT NOT NULL,            -- JSON list: completing one of these completes the milestone
    supporting_activities  TEXT NOT NULL DEFAULT '[]',
    status                 TEXT NOT NULL DEFAULT 'not_started',
    progress_percent       REAL NOT NULL DEFAULT 0,
    started_at             TEXT,
    completed_at           TEXT,
    last_event_id          TEXT,
    notes                  TEXT NOT NULL DEFAULT '[]',
    scopes_completed       TEXT NOT NULL DEFAULT '[]',
    updated_at             TEXT,
    PRIMARY KEY (project_id, milestone_id)
);

CREATE TABLE IF NOT EXISTS milestone_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    milestone_id  TEXT NOT NULL,
    event_id      TEXT,
    changed_at    TEXT,
    old_status    TEXT,
    new_status    TEXT,
    old_progress  REAL,
    new_progress  REAL,
    note          TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_project ON milestone_history(project_id, milestone_id);

CREATE TABLE IF NOT EXISTS daily_reports (
    project_id    TEXT NOT NULL REFERENCES projects(id),
    report_date   TEXT NOT NULL,
    report_json   TEXT NOT NULL,
    generated_at  TEXT NOT NULL,
    PRIMARY KEY (project_id, report_date)
);
"""


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    """All-or-nothing unit of work (BEGIN IMMEDIATE serialises concurrent imports)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_db(db_path: str) -> int:
    """Create the database/tables if needed. Safe to call on every start. Returns the schema version."""
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"Database schema v{version} is newer than this code (v{SCHEMA_VERSION}).")
        if version < SCHEMA_VERSION:
            if db_path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return SCHEMA_VERSION
    finally:
        conn.close()
