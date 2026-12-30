"""All SQL lives here. Functions take an open connection; callers own the transaction."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from typing import Any, Optional

from app.models.events import ConfidenceLabel, ConstructionEvent, EventType

_NOW = lambda: datetime.now().isoformat(timespec="seconds")   # noqa: E731  (bookkeeping timestamps only)


# ----------------------------------------------------------------- projects / milestones
def get_project(conn, project_id: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return dict(row) if row else None


def ensure_project(conn, project_id: str, milestone_template: list[dict]) -> bool:
    """Create the project (and its milestone rows) on first use. Returns True if it was created."""
    if get_project(conn, project_id):
        return False
    conn.execute("INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)", (project_id, project_id, _NOW()))
    for m in milestone_template:
        conn.execute(
            """INSERT INTO milestones (project_id, milestone_id, name, ord, weight, completion_activities, supporting_activities)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (project_id, m["milestone_id"], m["name"], m["order"], m.get("weight", 1.0),
             json.dumps(m["completion_activities"]), json.dumps(m.get("supporting_activities", []))),
        )
    return True


def load_milestones(conn, project_id: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM milestones WHERE project_id = ? ORDER BY ord", (project_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for key in ("completion_activities", "supporting_activities", "notes", "scopes_completed"):
            d[key] = json.loads(d[key] or "[]")
        out.append(d)
    return out


def save_milestone_states(conn, project_id: str, states: list[dict], transitions: list[dict], meta: dict) -> None:
    for s in states:
        conn.execute(
            """UPDATE milestones SET status=?, progress_percent=?, started_at=?, completed_at=?, last_event_id=?,
                      notes=?, scopes_completed=?, updated_at=? WHERE project_id=? AND milestone_id=?""",
            (s["status"], s["progress_percent"], s["started_at"], s["completed_at"], s["last_event_id"],
             json.dumps(s["notes"]), json.dumps(s["scopes_completed"]), _NOW(), project_id, s["milestone_id"]),
        )
    # History is derived from the (append-only) events, so it is rebuilt deterministically on every recompute.
    conn.execute("DELETE FROM milestone_history WHERE project_id = ?", (project_id,))
    for t in transitions:
        conn.execute(
            """INSERT INTO milestone_history (project_id, milestone_id, event_id, changed_at, old_status, new_status,
                                              old_progress, new_progress, note) VALUES (?,?,?,?,?,?,?,?,?)""",
            (project_id, t["milestone_id"], t["event_id"], t["at"], t["old_status"], t["new_status"],
             t["old_progress"], t["new_progress"], t["note"]),
        )
    conn.execute("UPDATE projects SET state_meta = ? WHERE id = ?", (json.dumps(meta), project_id))


def load_history(conn, project_id: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM milestone_history WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------- batches / messages
def insert_batch(conn, project_id: str, source: str, filename: Optional[str]) -> int:
    cur = conn.execute("INSERT INTO import_batches (project_id, source, filename, imported_at) VALUES (?,?,?,?)",
                       (project_id, source, filename, _NOW()))
    return cur.lastrowid


def finish_batch(conn, batch_id: int, summary: dict) -> None:
    conn.execute("UPDATE import_batches SET summary_json = ? WHERE id = ?", (json.dumps(summary, default=str), batch_id))


def insert_message(conn, project_id, batch_id, key, sent_at: Optional[datetime], sender, text) -> tuple[Optional[int], bool]:
    cur = conn.execute(
        "INSERT OR IGNORE INTO messages (project_id, batch_id, message_key, sent_at, sender, text) VALUES (?,?,?,?,?,?)",
        (project_id, batch_id, key, sent_at.isoformat() if sent_at else None, sender, text),
    )
    return (cur.lastrowid, True) if cur.rowcount else (None, False)


# ----------------------------------------------------------------- events
def insert_event(conn, project_id: str, message_id: int, segment_index: int, e: ConstructionEvent, *,
                 review_status: str, is_duplicate: bool = False, duplicate_of: Optional[str] = None,
                 note: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO events (id, project_id, message_id, segment_index, occurred_at, sender, event_type, activity,
               material, quantity, unit, worker_count, percent_complete, status, event_date, event_time, location,
               reason, original_text, normalized_text, confidence, review_status, review_flags, note,
               extraction_method, is_duplicate, duplicate_of, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (e.event_id, project_id, message_id, segment_index, e.timestamp.isoformat() if e.timestamp else None,
         e.sender, e.event_type.value, e.activity, e.material, e.quantity, e.unit, e.worker_count,
         e.percent_complete, e.status, e.date.isoformat() if e.date else None,
         e.time.isoformat() if e.time else None, e.location, e.reason, e.original_text, e.normalized_text,
         e.confidence, review_status, json.dumps(e.review_flags), note, e.extraction_method,
         1 if is_duplicate else 0, duplicate_of, _NOW()),
    )


def find_similar_events(conn, project_id: str, e: ConstructionEvent, window_minutes: int) -> list[dict]:
    """Earlier non-duplicate events with the same normalised text + type inside the time window."""
    if e.timestamp is None:
        return []
    rows = conn.execute(
        """SELECT id, sender, quantity, material FROM events
           WHERE project_id = ? AND normalized_text = ? AND event_type = ? AND is_duplicate = 0
             AND occurred_at IS NOT NULL
             AND ABS(julianday(occurred_at) - julianday(?)) * 1440.0 <= ?
           ORDER BY occurred_at, rowid""",
        (project_id, e.normalized_text, e.event_type.value, e.timestamp.isoformat(), window_minutes),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_events(conn, project_id: str, *, start: Optional[str] = None, end: Optional[str] = None,
                 include_duplicates: bool = False) -> list[dict]:
    sql = "SELECT * FROM events WHERE project_id = ?"
    args: list[Any] = [project_id]
    if not include_duplicates:
        sql += " AND is_duplicate = 0"
    if start:
        sql += " AND occurred_at >= ?"
        args.append(start)
    if end:
        sql += " AND occurred_at <= ?"
        args.append(end)
    sql += " ORDER BY occurred_at IS NULL, occurred_at, rowid"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def count_duplicates(conn, project_id: str, start: str, end: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM events WHERE project_id=? AND is_duplicate=1 AND occurred_at BETWEEN ? AND ?",
                        (project_id, start, end)).fetchone()[0]


def event_dates(conn, project_id: str) -> list[str]:
    rows = conn.execute("SELECT DISTINCT substr(occurred_at,1,10) d FROM events WHERE project_id=? AND occurred_at IS NOT NULL ORDER BY d",
                        (project_id,)).fetchall()
    return [r["d"] for r in rows]


def row_to_event(row: dict) -> ConstructionEvent:
    return ConstructionEvent(
        event_id=row["id"],
        timestamp=datetime.fromisoformat(row["occurred_at"]) if row["occurred_at"] else None,
        sender=row["sender"],
        original_text=row["original_text"], normalized_text=row["normalized_text"],
        event_type=EventType(row["event_type"]),
        activity=row["activity"], material=row["material"], quantity=row["quantity"], unit=row["unit"],
        worker_count=row["worker_count"], percent_complete=row["percent_complete"], status=row["status"],
        date=date.fromisoformat(row["event_date"]) if row["event_date"] else None,
        location=row["location"], reason=row["reason"],
        confidence=row["confidence"], confidence_label=ConfidenceLabel(row["review_status"]),
        review_flags=json.loads(row["review_flags"] or "[]"), extraction_method=row["extraction_method"],
    )


# ----------------------------------------------------------------- reports
def save_daily_report(conn, project_id: str, report_date: str, report_json: str, generated_at: str) -> None:
    conn.execute(
        """INSERT INTO daily_reports (project_id, report_date, report_json, generated_at) VALUES (?,?,?,?)
           ON CONFLICT(project_id, report_date) DO UPDATE SET report_json=excluded.report_json, generated_at=excluded.generated_at""",
        (project_id, report_date, report_json, generated_at),
    )
