from datetime import date, datetime

from app.models.events import EventType
from app.services.event_extractor import extract_event


def test_example_from_spec_ground_floor_brickwork_complete():
    event = extract_event("Ground floor brickwork complete ho gaya.")
    assert event is not None
    assert event.event_type == EventType.WORK_COMPLETED
    assert event.activity == "ground floor brickwork"
    assert event.status == "completed"
    assert event.original_text == "Ground floor brickwork complete ho gaya."


def test_material_expected_cement_kal_ayega():
    # Relative dates resolve against an explicit reference date - never the server clock.
    event = extract_event("cement kal ayega", reference_date=date(2024, 8, 12))
    assert event is not None
    assert event.event_type == EventType.MATERIAL_EXPECTED
    assert event.material == "cement"
    assert event.date == date(2024, 8, 13)


def test_relative_date_without_any_reference_is_not_guessed():
    event = extract_event("cement kal ayega")
    assert event.date is None
    assert "date_unresolved" in event.review_flags


def test_material_delayed_cement_not_arrived():
    event = extract_event("cement abhi tak nhi aaya")
    assert event is not None
    assert event.event_type == EventType.MATERIAL_DELAYED
    assert event.material == "cement"


def test_labor_update_with_worker_count():
    event = extract_event("22 labour aaye")
    assert event is not None
    assert event.event_type == EventType.LABOR_UPDATE
    assert event.worker_count == 22
    # worker_count is the dedicated field - quantity/unit should stay clean.
    assert event.quantity is None
    assert event.unit is None


def test_work_delayed_due_to_rain():
    event = extract_event("baarish ki wajah se kaam ruk gaya")
    assert event is not None
    assert event.event_type == EventType.WORK_DELAYED
    assert event.reason == "rain"


def test_material_request_with_quantity_unit_and_location():
    event = extract_event("50 bags cement chahiye at Site B")
    assert event is not None
    assert event.event_type == EventType.MATERIAL_REQUEST
    assert event.material == "cement"
    assert event.quantity == 50.0
    assert event.unit == "bag"
    assert event.location == "Site B"


def test_work_planned():
    event = extract_event("plastering will start tomorrow", reference_date=date(2024, 8, 12))
    assert event is not None
    assert event.event_type == EventType.WORK_PLANNED
    assert event.activity == "plastering"
    assert event.date == date(2024, 8, 13)


def test_site_issue_detected():
    event = extract_event("crack in the first floor wall, need engineer to check")
    assert event is not None
    assert event.event_type == EventType.SITE_ISSUE


def test_irrelevant_chatter_produces_no_event():
    assert extract_event("good morning sir") is None
    assert extract_event("") is None
    assert extract_event("   ") is None


def test_never_guesses_missing_fields():
    event = extract_event("brickwork ho gya")
    assert event is not None
    assert event.event_type == EventType.WORK_COMPLETED
    # No quantity/material/worker info was in the text - must stay None.
    assert event.material is None
    assert event.quantity is None
    assert event.unit is None
    assert event.worker_count is None
    assert event.location is None
    assert event.reason is None


def test_confidence_is_within_bounds_and_labeled():
    event = extract_event("50 bags cement chahiye at Site B")
    assert event is not None
    assert 0.0 <= event.confidence <= 1.0
    assert event.confidence_label is not None


def test_relative_date_resolves_against_message_timestamp_not_wall_clock():
    ts = datetime(2024, 8, 12, 9, 20)
    event = extract_event("cement kal ayega", timestamp=ts)
    assert event is not None
    assert event.date is not None
    assert event.date.isoformat() == "2024-08-13"


def test_sender_and_timestamp_are_passed_through():
    ts = datetime(2024, 8, 12, 9, 15)
    event = extract_event("brickwork ho gya", sender="Ramesh Kumar", timestamp=ts)
    assert event is not None
    assert event.sender == "Ramesh Kumar"
    assert event.timestamp == ts
