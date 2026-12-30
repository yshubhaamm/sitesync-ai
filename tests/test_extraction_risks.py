"""The known extraction risks from the requirements, each with a FIXED reference date."""
from datetime import date, datetime

import pytest

from app.models.events import ConfidenceLabel, EventType
from app.services.event_extractor import extract_event
from app.services.message_analyzer import analyze_message

TS = datetime(2024, 8, 12, 9, 15)              # fixed "message time" for every test
REF = date(2024, 8, 12)


def ev(text, **kw):
    return extract_event(text, timestamp=TS, **kw)


# ---- negation --------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["Cement abhi tak nahi aaya.", "cement aaya nahi", "cement nahi mila", "cement nhi aaya"])
def test_cement_not_received_is_a_delay_not_a_delivery(text):
    e = ev(text)
    assert e.event_type == EventType.MATERIAL_DELAYED and e.status == "not_received" and e.material == "cement"


@pytest.mark.parametrize("text", ["cement aa gaya 50 bags", "cement aaya", "cement mil gaya", "cement pahunch gaya"])
def test_cement_received_is_a_delivery(text):
    assert ev(text).event_type == EventType.MATERIAL_RECEIVED


def test_received_quantity_and_unit_are_captured():
    e = ev("50 bags cement aa gaya")
    assert (e.quantity, e.unit) == (50.0, "bag")


def test_stock_finished_is_a_shortage():
    e = ev("cement khatam ho gaya")
    assert e.event_type == EventType.MATERIAL_DELAYED and e.status == "shortage"


# ---- future tense ------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["Kal brickwork start hoga.", "brickwork kal start hoga", "brickwork start ho jayega",
                                  "brickwork shuru karenge", "plastering will start tomorrow", "slab complete ho jayega"])
def test_future_work_is_planned_never_started_or_completed(text):
    assert ev(text).event_type == EventType.WORK_PLANNED


def test_kal_with_future_tense_means_tomorrow():
    e = ev("Kal brickwork start hoga.")
    assert e.date == date(2024, 8, 13) and e.review_flags == []


def test_kal_with_past_tense_means_yesterday():
    e = ev("kal cement aaya")
    assert e.event_type == EventType.MATERIAL_RECEIVED and e.date == date(2024, 8, 11)


def test_kal_without_tense_is_flagged_not_guessed():
    e = ev("kal brickwork shuru")
    assert e.date is None and "ambiguous_date" in e.review_flags
    assert e.confidence < 0.90


def test_relative_dates_ignore_the_server_clock():
    assert extract_event("cement kal ayega", reference_date=date(2030, 1, 1)).date == date(2030, 1, 2)
    assert extract_event("cement kal ayega").date is None


# ---- partial completion --------------------------------------------------------------------------
def test_fifty_percent_is_progress_not_completion():
    e = ev("Waterproofing 50% complete hai.")
    assert e.event_type == EventType.WORK_PROGRESS and e.percent_complete == 50.0 and e.status == "in_progress"


@pytest.mark.parametrize("text,pct", [("waterproofing 75 percent complete", 75.0), ("aadha plastering ho gaya", 50.0),
                                      ("slab 30% done", 30.0)])
def test_partial_completion_variants(text, pct):
    assert ev(text).percent_complete == pct and ev(text).event_type == EventType.WORK_PROGRESS


def test_hundred_percent_is_completed_and_zero_percent_is_nothing():
    assert ev("slab 100% complete").event_type == EventType.WORK_COMPLETED
    assert ev("waterproofing 0% complete") is None


def test_future_percentage_is_a_plan_not_progress():
    e = ev("kal tak plastering 80% ho jayega")
    assert e.event_type == EventType.WORK_PLANNED and e.percent_complete is None


# ---- multiple activities in one message ------------------------------------------------------------
def test_multiple_independent_activities_are_all_extracted():
    a = analyze_message("brickwork complete ho gaya aur plastering shuru ho gaya, 22 labour aaye\ncement kal ayega",
                        sender="R", timestamp=TS, reference_date=REF)
    assert [e.event_type for e in a.events] == [EventType.WORK_COMPLETED, EventType.WORK_STARTED,
                                                EventType.LABOR_UPDATE, EventType.MATERIAL_EXPECTED]


def test_shared_verb_list_is_flagged_for_review_not_auto_accepted():
    a = analyze_message("brickwork, plastering complete ho gaya", timestamp=TS)
    assert len(a.events) == 2
    inferred = [e for e in a.events if "inferred_verb" in e.review_flags]
    assert inferred and all(e.confidence_label == ConfidenceLabel.NEEDS_REVIEW for e in inferred)


# ---- confidence routing ------------------------------------------------------------------------------
def test_clear_messages_are_accepted():
    for t in ["brickwork shuru ho gaya", "22 labour aaye", "cement kal ayega", "crack in the first floor wall"]:
        assert ev(t).confidence_label == ConfidenceLabel.ACCEPTED, t


def test_underspecified_messages_need_review():
    e = ev("kaam ruk gaya")                          # which work? unknown
    assert e.confidence_label == ConfidenceLabel.NEEDS_REVIEW and "activity_missing" in e.review_flags
    assert ev("labour aaye").confidence_label != ConfidenceLabel.ACCEPTED


def test_questions_are_not_facts():
    a = analyze_message("cement aaya?", timestamp=TS)
    assert a.events == [] and a.needs_attention == 1
