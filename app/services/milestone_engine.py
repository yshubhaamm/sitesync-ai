"""
Milestone engine (pure functions - no database access).

Folds a project's events, in time order, into milestone states + a history of
transitions. The database layer stores the result; because the events table is
append-only, the whole picture can always be recomputed.

Rules (evidence only - nothing is invented):
  * not_started -> in_progress   on WORK_STARTED, or on partial progress (WORK_PROGRESS)
  * progress_percent             = last explicitly reported percentage; a milestone that merely started
                                   shows `started_milestone_percent` (default 0 - no invented progress)
  * completed                    only on a completion of the milestone's COMPLETION activity for the whole
                                   scope ("brickwork complete"), or an explicit 100%
  * scoped completion            "ground floor brickwork complete" completes that floor only -> the milestone
                                   stays in_progress (other floors are unknown)
  * supporting activities        e.g. shuttering/curing: starting/finishing them marks the structure milestone
                                   in_progress but never completed
  * delayed                      only from a WORK_DELAYED event that names an activity mapped to the milestone;
                                   a later start/progress event resumes it
  * future work (WORK_PLANNED)   never changes status or progress (only a note)
  * a completed milestone is final; later events are kept as history but do not reopen it
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.config import Settings
from app.models.events import ConfidenceLabel, ConstructionEvent, EventType

# Default template for small/mid residential-commercial builds. Replace per deployment with a JSON file
# (SITESYNC_MILESTONES_FILE, same shape). Activity names are the canonical keys of the extractor vocabulary.
DEFAULT_MILESTONES: list[dict] = [
    {"milestone_id": "excavation_foundation", "name": "Excavation & Foundation", "order": 1,
     "completion_activities": ["foundation work"], "supporting_activities": ["excavation"]},
    {"milestone_id": "structure", "name": "Structure (Shuttering, Slab, Concreting)", "order": 2,
     "completion_activities": ["slab work"], "supporting_activities": ["shuttering", "concreting", "curing"]},
    {"milestone_id": "brickwork", "name": "Brickwork", "order": 3, "completion_activities": ["brickwork"]},
    {"milestone_id": "roofing", "name": "Roofing", "order": 4, "completion_activities": ["roofing"]},
    {"milestone_id": "plastering", "name": "Plastering", "order": 5, "completion_activities": ["plastering"]},
    {"milestone_id": "waterproofing", "name": "Waterproofing", "order": 6, "completion_activities": ["waterproofing"]},
    {"milestone_id": "electrical", "name": "Electrical Wiring", "order": 7, "completion_activities": ["wiring"]},
    {"milestone_id": "plumbing", "name": "Plumbing", "order": 8, "completion_activities": ["plumbing"]},
    {"milestone_id": "flooring", "name": "Flooring", "order": 9, "completion_activities": ["flooring"]},
    {"milestone_id": "tiling", "name": "Tiling", "order": 10, "completion_activities": ["tiling"]},
    {"milestone_id": "painting", "name": "Painting & Finishing", "order": 11, "completion_activities": ["painting"]},
]

_WORK_TYPES = {EventType.WORK_STARTED, EventType.WORK_COMPLETED, EventType.WORK_DELAYED,
               EventType.WORK_PLANNED, EventType.WORK_PROGRESS}
_SCOPE_PREFIXES = ["ground floor", "first floor", "second floor", "third floor", "fourth floor",
                   "basement", "terrace", "top floor"]


def load_template(settings: Settings) -> list[dict]:
    path = getattr(settings, "milestones_file", None)
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return DEFAULT_MILESTONES


def split_scope(activity: str) -> tuple[Optional[str], str]:
    """'ground floor brickwork' -> ('ground floor', 'brickwork'); 'brickwork' -> (None, 'brickwork')."""
    low = activity.lower()
    for prefix in _SCOPE_PREFIXES:
        if low.startswith(prefix + " "):
            return prefix, low[len(prefix) + 1:]
    return None, low


def find_milestone(activity: str, defs: list[dict]) -> Optional[tuple[dict, bool]]:
    """Map an activity to (milestone_def, is_completion_activity), or None if it matches no milestone."""
    _, base = split_scope(activity)
    best: Optional[tuple[int, dict, bool]] = None
    for m in defs:
        for is_completion, names in ((True, m["completion_activities"]), (False, m.get("supporting_activities", []))):
            for name in names:
                if name.lower() in base and (best is None or len(name) > best[0]):
                    best = (len(name), m, is_completion)
    return (best[1], best[2]) if best else None


@dataclass
class FoldResult:
    states: list[dict]
    transitions: list[dict] = field(default_factory=list)
    unmapped_activities: list[str] = field(default_factory=list)
    general_delays: int = 0

    @property
    def overall_progress_percent(self) -> float:
        total = sum(s["weight"] for s in self.states) or 1.0
        return round(sum(s["progress_percent"] * s["weight"] for s in self.states) / total, 2)


def _eligible(e: ConstructionEvent, settings: Settings) -> bool:
    ok = {ConfidenceLabel.ACCEPTED}
    if settings.milestones_include_needs_review:
        ok.add(ConfidenceLabel.NEEDS_REVIEW)
    return e.confidence_label in ok


def fold_events(events: list[ConstructionEvent], defs: list[dict], settings: Settings,
                as_of: Optional[datetime] = None) -> FoldResult:
    states = {
        m["milestone_id"]: {
            "milestone_id": m["milestone_id"], "name": m["name"], "ord": m["ord"] if "ord" in m else m["order"],
            "weight": m.get("weight", 1.0), "status": "not_started", "progress_percent": 0.0,
            "started_at": None, "completed_at": None, "last_event_id": None, "notes": [], "scopes_completed": [],
        }
        for m in defs
    }
    result = FoldResult(states=list(states.values()))
    unmapped: set[str] = set()
    lookup_defs = [dict(m, order=m.get("order", m.get("ord"))) for m in defs]

    def when(e: ConstructionEvent) -> Optional[str]:
        return e.timestamp.isoformat() if e.timestamp else None

    result.general_delays = sum(
        1 for e in events if e.event_type == EventType.WORK_DELAYED and not e.activity
        and e.confidence_label != ConfidenceLabel.REJECTED and (as_of is None or (e.timestamp and e.timestamp <= as_of)))

    ordered = sorted(
        (e for e in events if e.event_type in _WORK_TYPES and _eligible(e, settings)
         and (as_of is None or (e.timestamp is not None and e.timestamp <= as_of))),
        key=lambda e: (e.timestamp is None, e.timestamp or datetime.min),
    )

    for e in ordered:
        if not e.activity:
            continue                               # e.g. "kaam ruk gaya": counted above, cannot be pinned on a milestone
        hit = find_milestone(e.activity, lookup_defs)
        if hit is None:
            unmapped.add(e.activity)
            continue
        mdef, is_completion = hit
        st = states[mdef["milestone_id"]]
        old_status, old_progress = st["status"], st["progress_percent"]
        scope, _ = split_scope(e.activity)
        note: Optional[str] = None
        et = e.event_type

        if st["status"] == "completed":
            continue                                   # final; the event stays in the events table

        if et == EventType.WORK_PLANNED:
            when_txt = f" for {e.date.isoformat()}" if e.date else ""
            st["notes"].append(f"Planned{when_txt}: {e.activity} (not started)")
            st["last_event_id"] = e.event_id
            continue

        if et == EventType.WORK_STARTED:
            st["status"] = "in_progress"
            st["progress_percent"] = max(st["progress_percent"], settings.started_milestone_percent)
        elif et == EventType.WORK_PROGRESS:
            st["status"] = "in_progress"
            if scope or not is_completion:
                note = f"{e.activity}: {e.percent_complete:g}% reported (partial scope - milestone percentage unchanged)"
            else:
                st["progress_percent"] = float(e.percent_complete or 0.0)
        elif et == EventType.WORK_DELAYED:
            st["status"] = "delayed"
            note = f"Delayed: {e.reason}" if e.reason else "Delayed (no reason given)"
        elif et == EventType.WORK_COMPLETED:
            if scope:
                st["status"] = "in_progress"
                if scope not in st["scopes_completed"]:
                    st["scopes_completed"].append(scope)
                note = f"{scope} {split_scope(e.activity)[1]} completed - other areas not reported, milestone stays in progress"
            elif not is_completion:
                st["status"] = "in_progress"
                note = f"{e.activity} completed (supporting activity) - milestone not complete"
            else:
                st["status"] = "completed"
                st["progress_percent"] = 100.0
                st["completed_at"] = when(e)

        if st["status"] in ("in_progress", "delayed", "completed") and st["started_at"] is None:
            st["started_at"] = when(e)
        st["last_event_id"] = e.event_id
        if note:
            st["notes"].append(note)
        if (st["status"], st["progress_percent"]) != (old_status, old_progress) or note:
            result.transitions.append({
                "milestone_id": mdef["milestone_id"], "event_id": e.event_id, "at": when(e),
                "old_status": old_status, "new_status": st["status"],
                "old_progress": old_progress, "new_progress": st["progress_percent"], "note": note,
            })

    result.unmapped_activities = sorted(unmapped)
    return result
