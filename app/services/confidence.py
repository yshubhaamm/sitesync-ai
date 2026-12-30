"""
Confidence scoring and review routing.

One small, explicit rule set (no hidden weights). The score is an
application-level heuristic for routing - it is NOT a calibrated probability.

  start                                   0.50
  + subject present                       +0.25   (activity for work events, material for material events,
                                                   worker count for labour, an issue keyword for site issues)
  + a clear status keyword matched        +0.10   (every classified event has one)
  + quantity captured (material events)   +0.05
  + explicit percentage (progress)        +0.05
  + date resolved from a relative word    +0.05
  + reason captured                       +0.05
  - ambiguous "kal"/"parso"               -0.15
  - verb borrowed from a neighbouring part -0.20   ("inferred_verb")
  - other materials/activities mentioned but not captured -0.15 ("partial_capture")
  - labour update without a number        -0.20
  - material received/requested, no qty   -0.05   (still routed on score; flagged for the report)

Routing (thresholds in config): accepted / needs_review / rejected.
"""

from __future__ import annotations

from app.config import Settings, confidence_label, get_settings
from app.models.events import ConfidenceLabel, ConstructionEvent, EventType

_WORK = {EventType.WORK_STARTED, EventType.WORK_COMPLETED, EventType.WORK_DELAYED,
         EventType.WORK_PLANNED, EventType.WORK_PROGRESS}
_MATERIAL = {EventType.MATERIAL_REQUEST, EventType.MATERIAL_EXPECTED,
             EventType.MATERIAL_RECEIVED, EventType.MATERIAL_DELAYED}

_PENALTY = {
    "ambiguous_date": 0.15,
    "inferred_verb": 0.20,
    "partial_capture": 0.15,
    "worker_count_missing": 0.20,
    "quantity_missing": 0.05,
}


def score_event(event: ConstructionEvent) -> float:
    score = 0.50
    et = event.event_type
    has_subject = (
        (et in _WORK and bool(event.activity))
        or (et in _MATERIAL and bool(event.material))
        or (et == EventType.LABOR_UPDATE and event.worker_count is not None)
        or et == EventType.SITE_ISSUE
    )
    if has_subject:
        score += 0.25
    score += 0.10
    if et in _MATERIAL and event.quantity is not None:
        score += 0.05
    if et == EventType.WORK_PROGRESS and event.percent_complete is not None:
        score += 0.05
    if event.date is not None:
        score += 0.05
    if event.reason:
        score += 0.05
    for flag in event.review_flags:
        score -= _PENALTY.get(flag, 0.0)
    return round(max(0.0, min(0.99, score)), 2)


def apply_confidence(event: ConstructionEvent, settings: Settings | None = None) -> ConstructionEvent:
    """Score the event and set `confidence` + `confidence_label` (accepted / needs_review / rejected)."""
    settings = settings or get_settings()
    event.confidence = score_event(event)
    event.confidence_label = ConfidenceLabel(confidence_label(event.confidence, settings))
    return event
