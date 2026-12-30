"""
Duplicate detection (database-backed, so it also works across separate imports).

  * SAME sender + SAME normalised text + SAME event type within `dedup_window_minutes`
        -> "duplicate": the same update sent twice. Stored, flagged, excluded from reports/progress.
  * a DIFFERENT sender with the same text in that window
        -> "possible_duplicate": two people may be describing the same delivery, or two real ones.
           Kept (never silently dropped) and flagged for review.
  * everything else is a genuinely separate update - e.g. 50 bags at 10:00 and 50 bags at 15:30, or
    50 bags vs 20 bags within minutes (the quantity is part of the normalised text).

Re-importing the same export is handled earlier, per message, by the unique message key.
"""

from __future__ import annotations

from typing import Optional

from app.db import repositories as repo
from app.models.events import ConstructionEvent


def classify_duplicate(conn, project_id: str, event: ConstructionEvent, window_minutes: int
                       ) -> tuple[Optional[str], Optional[str]]:
    similar = repo.find_similar_events(conn, project_id, event, window_minutes)
    for s in similar:
        if s["sender"] == event.sender:
            return "duplicate", s["id"]
    if similar:
        return "possible_duplicate", similar[0]["id"]
    return None, None
