"""
Regression tests for the "<verb> ho gaya" classification bug.

Bug: the normalizer rewrote the generic idiom "ho gaya" to "completed"
BEFORE the verb-specific idioms could run, so "brickwork start ho gaya" and
"brickwork shuru ho gaya" were classified WORK_COMPLETED (the specific
"shuru ho gaya" -> "started" rule was unreachable dead code).

Also covered: a started/completed keyword that is negated ("... nahi hua")
must not be turned into a positive WORK_STARTED / WORK_COMPLETED fact.
"""

import pytest

from app.models.events import EventType
from app.services.event_extractor import _has_unnegated_occurrence, extract_event


# ---------------------------------------------------------------------------
# The four required examples
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected_type,expected_activity,expected_status", [
    ("brickwork start ho gaya", EventType.WORK_STARTED, "brickwork", "started"),
    ("brickwork shuru ho gaya", EventType.WORK_STARTED, "brickwork", "started"),
    ("brickwork complete ho gaya", EventType.WORK_COMPLETED, "brickwork", "completed"),
    ("ground floor brickwork complete ho gaya", EventType.WORK_COMPLETED,
     "ground floor brickwork", "completed"),
])
def test_required_examples(text, expected_type, expected_activity, expected_status):
    event = extract_event(text)
    assert event is not None
    assert event.event_type == expected_type
    assert event.activity == expected_activity
    assert event.status == expected_status
    # The original message is always preserved verbatim.
    assert event.original_text == text


# ---------------------------------------------------------------------------
# Spelling variants of the same idioms
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected_type", [
    ("plastering shuru ho gya", EventType.WORK_STARTED),
    ("excavation start ho gya", EventType.WORK_STARTED),
    ("tiling shuru ho gayi", EventType.WORK_STARTED),
    ("tiling shuru ho gyi", EventType.WORK_STARTED),
    ("plastering shuru ho gaya hai", EventType.WORK_STARTED),
    ("painting complete ho gayi", EventType.WORK_COMPLETED),
    ("Brickwork SHURU HO GAYA", EventType.WORK_STARTED),          # case-insensitive
    ("brickwork   shuru   ho   gaya", EventType.WORK_STARTED),    # extra whitespace
])
def test_spelling_and_case_variants(text, expected_type):
    event = extract_event(text)
    assert event is not None
    assert event.event_type == expected_type
    assert event.original_text == text


# ---------------------------------------------------------------------------
# Existing supported expressions must keep working unchanged
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected_type", [
    ("brickwork ho gya", EventType.WORK_COMPLETED),               # bare "ho gya" = completed
    ("brickwork ho gaya hai", EventType.WORK_COMPLETED),
    ("Ground floor brickwork complete ho gaya.", EventType.WORK_COMPLETED),
    ("slab ka kaam complete", EventType.WORK_COMPLETED),
    ("foundation work shuru", EventType.WORK_STARTED),
    ("brickwork started", EventType.WORK_STARTED),
    ("brickwork start", EventType.WORK_STARTED),
    ("plastering will start tomorrow", EventType.WORK_PLANNED),
    ("baarish ki wajah se kaam ruk gaya", EventType.WORK_DELAYED),
    ("cement kal ayega", EventType.MATERIAL_EXPECTED),
    ("cement abhi tak nhi aaya", EventType.MATERIAL_DELAYED),
    ("22 labour aaye", EventType.LABOR_UPDATE),
])
def test_existing_supported_expressions_unchanged(text, expected_type):
    event = extract_event(text)
    assert event is not None
    assert event.event_type == expected_type


def test_band_ho_gaya_is_stopped_not_completed():
    # Same ordering bug class: previously normalized to "work stopped completed".
    event = extract_event("kaam band ho gaya")
    assert event is not None
    assert event.event_type == EventType.WORK_DELAYED
    assert event.normalized_text == "work stopped"
    assert event.activity is None            # nothing invented

    event = extract_event("brickwork band ho gaya")
    assert event.event_type == EventType.WORK_DELAYED
    assert event.activity == "brickwork"
    assert event.normalized_text == "brickwork stopped"


# ---------------------------------------------------------------------------
# Negation: never convert "did NOT start/complete" into a positive fact
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "brickwork start nahi hua",
    "brickwork shuru nhi hua",
    "brickwork complete nahi hua",
    "brickwork complete nhi ho paya",
    "brickwork not completed",
    "brickwork not started yet",
    "brickwork never started",
])
def test_negated_start_or_completion_produces_no_positive_event(text):
    assert extract_event(text) is None


def test_negation_far_from_keyword_does_not_cancel_it():
    # "not" belongs to the material clause, several tokens away from "started".
    assert _has_unnegated_occurrence("cement not arrived yet and brickwork started", "started") is True
    assert _has_unnegated_occurrence("brickwork completed not hua", "completed") is False
    assert _has_unnegated_occurrence("brickwork not completed", "completed") is False


def test_bare_no_is_not_treated_as_negation():
    # "no" here means "number", not "not".
    event = extract_event("block no 3 brickwork complete ho gaya")
    assert event is not None
    assert event.event_type == EventType.WORK_COMPLETED


# ---------------------------------------------------------------------------
# Ambiguous / underspecified messages: no invented facts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["ho gaya", "shuru ho gaya", "start ho gaya", "good morning sir", ""])
def test_messages_without_an_identifiable_activity_yield_no_event(text):
    assert extract_event(text) is None


def test_started_event_invents_no_other_fields():
    event = extract_event("brickwork shuru ho gaya")
    assert event.material is None
    assert event.quantity is None
    assert event.unit is None
    assert event.worker_count is None
    assert event.location is None
    assert event.reason is None
    assert event.date is None
