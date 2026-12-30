"""
Paragraph-safe extraction: every fact in a message is extracted, and anything that
is NOT understood is reported - never silently dropped.
"""
import re
from pathlib import Path

import pytest

from app.models.analysis import SegmentStatus
from app.models.events import EventType
from app.services import whatsapp_parser
from app.services.event_extractor import extract_event
from app.services.message_analyzer import analyze_message, extract_events, split_lines_and_sentences

DATA = Path(__file__).resolve().parent.parent / "sample_data"
PARAGRAPH = ("Aaj ka update:\nbrickwork shuru ho gaya\n22 labour aaye\ncement kal ayega\n"
             "baarish ki wajah se slab ka kaam ruk gaya")


def types(analysis):
    return [e.event_type for e in analysis.events]


# ---------------------------------------------------------------------------
# The core bug: a paragraph used to yield ONE event
# ---------------------------------------------------------------------------

def test_paragraph_with_four_facts_yields_four_events_in_order():
    a = analyze_message(PARAGRAPH, sender="Ramesh")
    assert types(a) == [EventType.WORK_STARTED, EventType.LABOR_UPDATE, EventType.MATERIAL_EXPECTED, EventType.WORK_DELAYED]
    assert a.events[1].worker_count == 22
    assert a.events[3].reason == "rain"
    assert a.facts_found == 4 and a.needs_attention == 0
    assert all(e.sender == "Ramesh" for e in a.events)


def test_each_event_keeps_its_own_piece_as_original_text():
    a = analyze_message(PARAGRAPH)
    assert [e.original_text for e in a.events][:2] == ["brickwork shuru ho gaya", "22 labour aaye"]
    assert a.original_text == PARAGRAPH                      # the full message is never lost


def test_numbered_and_bulleted_lists():
    a = analyze_message("1. brickwork shuru ho gaya\n2) 22 labour aaye\n- cement kal ayega\n• plastering complete ho gaya")
    assert types(a) == [EventType.WORK_STARTED, EventType.LABOR_UPDATE, EventType.MATERIAL_EXPECTED, EventType.WORK_COMPLETED]


def test_sentences_on_one_line():
    a = analyze_message("Brickwork complete ho gaya. 22 labour aaye! Cement kal ayega.")
    assert types(a) == [EventType.WORK_COMPLETED, EventType.LABOR_UPDATE, EventType.MATERIAL_EXPECTED]


def test_clauses_joined_by_aur_and_commas():
    a = analyze_message("brickwork complete ho gaya aur plastering shuru ho gaya, 22 labour aaye")
    assert types(a) == [EventType.WORK_COMPLETED, EventType.WORK_STARTED, EventType.LABOR_UPDATE]
    assert [e.activity for e in a.events][:2] == ["brickwork", "plastering"]


def test_decimals_and_dotted_units_are_not_split():
    assert len(split_lines_and_sentences("2.5 ton steel chahiye")) == 1
    assert len(split_lines_and_sentences("500 sq.ft tiling complete ho gaya")) == 1
    assert len(analyze_message("1,000 bricks chahiye").events) == 1


# ---------------------------------------------------------------------------
# Lists that share one verb
# ---------------------------------------------------------------------------

def test_material_list_with_shared_verb_gives_one_request_per_material():
    a = analyze_message("cement 50 bags, sand 20 bags, steel 2 ton chahiye at Site B")
    assert types(a) == [EventType.MATERIAL_REQUEST] * 3
    assert [(e.material, e.quantity, e.unit) for e in a.events] == [("cement", 50.0, "bag"), ("sand", 20.0, "bag"), ("steel", 2.0, "ton")]
    assert all(e.location == "Site B" for e in a.events)
    # Inherited verbs are inferred, so they must be flagged and kept out of "accepted".
    assert a.segments[0].note and "verify" in a.segments[0].note
    assert a.events[0].confidence < 0.80


def test_sand_aur_cement_chahiye_captures_both():
    a = analyze_message("sand aur cement chahiye")
    assert sorted(e.material for e in a.events) == ["cement", "sand"]


def test_clause_that_only_explains_does_not_become_its_own_event():
    a = analyze_message("kaam ruk gaya, baarish ki wajah se")
    assert len(a.events) == 1 and a.events[0].reason == "rain"


# ---------------------------------------------------------------------------
# Nothing is silently dropped
# ---------------------------------------------------------------------------

def test_question_is_not_reported_as_a_fact_but_is_surfaced():
    a = analyze_message("cement aaya?")
    assert a.events == []
    assert a.segments[0].status == SegmentStatus.NEEDS_ATTENTION and "question" in a.segments[0].note


def test_question_mark_only_affects_its_own_clause():
    a = analyze_message("brickwork ho gaya, kya cement aaya?")
    assert types(a) == [EventType.WORK_COMPLETED]
    assert a.needs_attention == 1


def test_negated_statement_is_flagged_not_dropped():
    a = analyze_message("brickwork complete nahi hua")
    assert a.events == [] and a.needs_attention == 1
    assert "NOT" in a.segments[0].note


def test_devanagari_is_flagged_as_unread():
    a = analyze_message("ईंट का काम पूरा हो गया")
    assert a.events == [] and a.needs_attention == 1
    assert "Devanagari" in a.segments[0].note


def test_typo_with_status_word_is_flagged():
    a = analyze_message("brickwrk ho gya")
    assert a.events == [] and a.needs_attention == 1


@pytest.mark.parametrize("chatter", ["ok sir", "Good morning", "👍", "<Media omitted>", "thik hai", "Aaj ka update:", ""])
def test_chatter_and_headings_are_ignored_without_noise(chatter):
    a = analyze_message(chatter)
    assert a.events == [] and a.needs_attention == 0


def test_extra_material_in_one_event_is_reported_as_possible_miss():
    a = analyze_message("cement and sand received at Site B")        # one verb, two materials, no list structure
    notes = " ".join(s.note or "" for s in a.segments)
    assert len(a.events) >= 1
    assert "sand" in notes or sorted(e.material for e in a.events) == ["cement", "sand"]


# ---------------------------------------------------------------------------
# Invariant: splitting never drops text
# ---------------------------------------------------------------------------

def _uncovered(text, segments):
    covered, pos = [False] * len(text), 0
    for seg in segments:
        i = text.find(seg.text, pos)
        assert i >= 0, f"segment not a verbatim slice of the message (in order): {seg.text!r}"
        covered[i:i + len(seg.text)] = [True] * len(seg.text)
        pos = i + len(seg.text)
    rest = "".join(" " if c else ch for ch, c in zip(text, covered))
    rest = re.sub(r"(?m)^\s*(?:[-*\u2022\u2013\u2014]+|\d{1,2}[.)])", "", rest)          # list markers
    rest = re.sub(r"\b(?:aur|and|phir|then|lekin|but|also|plus)\b", "", rest, flags=re.I)  # split words
    return re.sub(r"[\s,;.!?]+", "", rest)


MESSAGES = [PARAGRAPH, "cement 50 bags, sand 20 bags, steel 2 ton chahiye at Site B",
            "brickwork complete ho gaya aur plastering shuru ho gaya, 22 labour aaye",
            "Brickwork complete ho gaya. 22 labour aaye! Cement kal ayega.", "1. a ho gaya\n2) 22 labour aaye\n- cement kal ayega",
            "brickwork complete nahi hua, kal tak ho jayega. kya cement aaya?", "ईंट का काम पूरा हो गया", "ok sir"]


@pytest.mark.parametrize("text", MESSAGES)
def test_no_word_is_dropped_by_splitting(text):
    assert _uncovered(text, analyze_message(text).segments) == ""


def test_no_word_is_dropped_on_the_real_sample_chats():
    for name in ("sample_whatsapp_paragraphs.txt", "sample_whatsapp_week.txt", "sample_whatsapp.txt"):
        for m in whatsapp_parser.parse_export_file(str(DATA / name)):
            if not m.is_system_message:
                assert _uncovered(m.text, analyze_message(m.text).segments) == "", (name, m.text)


# ---------------------------------------------------------------------------
# Backward compatibility: single-line messages behave exactly as Phase 1
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["sample_whatsapp.txt", "sample_whatsapp_week.txt"])
def test_single_line_messages_match_phase1_exactly(name):
    fields = ("event_type", "activity", "material", "quantity", "unit", "worker_count", "date", "reason", "location", "status")
    for m in whatsapp_parser.parse_export_file(str(DATA / name)):
        if m.is_system_message:
            continue
        old, new = extract_event(m.text, timestamp=m.timestamp), extract_events(m.text, timestamp=m.timestamp)
        if old is None:
            assert new == [], m.text
        else:
            assert len(new) == 1, m.text
            assert [getattr(old, f) for f in fields] == [getattr(new[0], f) for f in fields], m.text


# ---------------------------------------------------------------------------
# Phase 1 reason clean-up that made summaries readable
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,reason", [
    ("baarish ki wajah se slab ka kaam ruk gaya", "rain"),
    ("baarish ki wajah se kaam ruk gaya", "rain"),
    ("brickwork delayed due to cement shortage", "cement shortage"),
    ("work stopped due to heavy rain", "heavy rain"),
])
def test_reason_stops_at_the_end_of_the_reason(text, reason):
    assert extract_event(text).reason == reason
