"""Pure milestone engine - no database."""
from datetime import datetime

import pytest

from app.config import Settings
from app.models.events import ConstructionEvent, ConfidenceLabel, EventType
from app.services.milestone_engine import DEFAULT_MILESTONES, fold_events
from app.services.event_extractor import extract_event

DEFS = [dict(m, ord=m["order"]) for m in DEFAULT_MILESTONES]
SETTINGS = Settings(_env_file=None)


def run(*messages, settings=SETTINGS, as_of=None):
    events = []
    for i, (text, ts) in enumerate(messages):
        e = extract_event(text, timestamp=datetime.fromisoformat(ts))
        assert e is not None, text
        events.append(e)
    return fold_events(events, DEFS, settings, as_of=as_of)


def state(result, mid):
    return next(s for s in result.states if s["milestone_id"] == mid)


def test_nothing_happened_nothing_started():
    r = fold_events([], DEFS, SETTINGS)
    assert {s["status"] for s in r.states} == {"not_started"} and r.overall_progress_percent == 0


def test_started_means_in_progress_with_no_invented_percentage():
    s = state(run(("brickwork shuru ho gaya", "2024-08-12T09:00")), "brickwork")
    assert s["status"] == "in_progress" and s["progress_percent"] == 0.0 and s["started_at"]


def test_partial_completion_never_becomes_completed():
    r = run(("waterproofing 50% complete hai", "2024-08-12T09:00"))
    s = state(r, "waterproofing")
    assert s["status"] == "in_progress" and s["progress_percent"] == 50.0 and s["completed_at"] is None


def test_progress_updates_to_the_latest_report():
    r = run(("waterproofing 30% complete", "2024-08-12T09:00"), ("waterproofing 60% complete", "2024-08-13T09:00"))
    assert state(r, "waterproofing")["progress_percent"] == 60.0


def test_future_work_is_not_marked_started_or_completed():
    r = run(("Kal brickwork start hoga", "2024-08-12T09:00"), ("plastering complete ho jayega", "2024-08-12T10:00"))
    assert state(r, "brickwork")["status"] == "not_started" and state(r, "plastering")["status"] == "not_started"
    assert any("Planned" in n for n in state(r, "brickwork")["notes"])
    assert r.overall_progress_percent == 0


def test_completion_is_final_and_100_percent():
    r = run(("slab shuru ho gaya", "2024-08-12T09:00"), ("slab complete ho gaya", "2024-08-13T09:00"),
            ("slab delayed due to rain", "2024-08-14T09:00"))
    s = state(r, "structure")
    assert s["status"] == "completed" and s["progress_percent"] == 100.0


def test_one_floor_done_does_not_complete_the_whole_milestone():
    r = run(("ground floor brickwork complete ho gaya", "2024-08-12T09:00"))
    s = state(r, "brickwork")
    assert s["status"] == "in_progress" and s["scopes_completed"] == ["ground floor"]
    r = run(("ground floor brickwork complete ho gaya", "2024-08-12T09:00"), ("brickwork complete ho gaya", "2024-08-14T09:00"))
    assert state(r, "brickwork")["status"] == "completed"


def test_supporting_activity_does_not_complete_the_milestone():
    r = run(("shuttering complete ho gaya", "2024-08-12T09:00"))
    assert state(r, "structure")["status"] == "in_progress"


def test_delay_needs_evidence_naming_an_activity_and_can_resume():
    r = run(("kaam ruk gaya due to rain", "2024-08-12T09:00"))                    # generic: no milestone is blamed
    assert all(s["status"] == "not_started" for s in r.states) and r.general_delays == 1
    r = run(("plastering shuru ho gaya", "2024-08-12T09:00"), ("plastering delayed due to rain", "2024-08-13T09:00"))
    assert state(r, "plastering")["status"] == "delayed" and "rain" in state(r, "plastering")["notes"][-1]
    r = run(("plastering shuru ho gaya", "2024-08-12T09:00"), ("plastering delayed due to rain", "2024-08-13T09:00"),
            ("plastering 40% complete", "2024-08-14T09:00"))
    assert state(r, "plastering")["status"] == "in_progress"


def test_multiple_updates_keep_a_full_history():
    r = run(("brickwork shuru ho gaya", "2024-08-12T09:00"), ("brickwork 40% complete", "2024-08-13T09:00"),
            ("brickwork delayed due to rain", "2024-08-14T09:00"), ("brickwork 70% complete", "2024-08-15T09:00"),
            ("brickwork complete ho gaya", "2024-08-16T09:00"))
    steps = [(t["old_status"], t["new_status"]) for t in r.transitions if t["milestone_id"] == "brickwork"]
    assert steps == [("not_started", "in_progress"), ("in_progress", "in_progress"), ("in_progress", "delayed"),
                     ("delayed", "in_progress"), ("in_progress", "completed")]


def test_as_of_gives_a_point_in_time_view():
    msgs = [("brickwork shuru ho gaya", "2024-08-12T09:00"), ("brickwork complete ho gaya", "2024-08-20T09:00")]
    assert state(run(*msgs, as_of=datetime(2024, 8, 15)), "brickwork")["status"] == "in_progress"
    assert state(run(*msgs), "brickwork")["status"] == "completed"


def test_unmapped_activity_is_reported_not_forced_into_a_milestone():
    e = ConstructionEvent(original_text="x", normalized_text="x", event_type=EventType.WORK_STARTED, activity="scaffolding",
                          timestamp=datetime(2024, 8, 12), confidence=0.9, confidence_label=ConfidenceLabel.ACCEPTED)
    r = fold_events([e], DEFS, SETTINGS)
    assert r.unmapped_activities == ["scaffolding"] and all(s["status"] == "not_started" for s in r.states)


def test_only_accepted_events_move_milestones_unless_configured():
    e = ConstructionEvent(original_text="x", normalized_text="x", event_type=EventType.WORK_COMPLETED, activity="brickwork",
                          timestamp=datetime(2024, 8, 12), confidence=0.7, confidence_label=ConfidenceLabel.NEEDS_REVIEW)
    assert state(fold_events([e], DEFS, SETTINGS), "brickwork")["status"] == "not_started"
    loose = Settings(_env_file=None, milestones_include_needs_review=True)
    assert state(fold_events([e], DEFS, loose), "brickwork")["status"] == "completed"


def test_overall_progress_is_the_weighted_average():
    r = run(("brickwork complete ho gaya", "2024-08-12T09:00"), ("plastering 50% complete", "2024-08-12T10:00"))
    assert r.overall_progress_percent == pytest.approx((100 + 50) / len(DEFS), abs=0.01)
