"""
SiteSync AI - Construction Event Extraction
--------------------------------------------
Rule-based (keyword + regex) extraction of structured construction
events from normalized text. Phase 1 deliberately avoids a trained
ML/NLP model - the goal is a practical, explainable, easily-extended
baseline for common English/Hinglish site-update messages.

Extraction never invents information: every field is either found
explicitly in the text (`original_text` or `normalized_text`) or left
as `None`. Confidence is a simple, documented application-level score
(see `app/config.py`), not a calibrated probability.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from app.services.confidence import apply_confidence
from app.models.events import ConstructionEvent, ConfidenceLabel, EventType
from app.services.text_normalizer import normalize
from app.utils.text_utils import (
    find_all,
    find_first_number,
    find_number_near,
    find_time,
    has_future_marker,
    resolve_relative_date,
    find_unit,
)

# ---------------------------------------------------------------------------
# Vocabulary (kept as plain data so it's easy to extend later)
# ---------------------------------------------------------------------------

MATERIAL_KEYWORDS: dict[str, list[str]] = {
    "cement": ["cement"],
    "sand": ["sand", "bajri", "retha"],
    "aggregate": ["aggregate", "gitti", "gravel"],
    "steel": ["steel", "tmt", "tmt bars", "rebar", "reinforcement bars"],
    "bricks": ["bricks", "brick", "eent", "ईंट"],
    "paint": ["paint", "primer"],
    "tiles": ["tiles", "tile"],
    "pipes": ["pipes", "pipe", "pvc pipe"],
    "wire": ["wire", "cable", "wiring cable"],
    "plywood": ["plywood", "shuttering ply", "ply"],
    "bitumen": ["bitumen", "tar"],
}

ACTIVITY_KEYWORDS: dict[str, list[str]] = {
    "brickwork": ["brickwork", "brick work"],
    "plastering": ["plastering", "plaster work", "plaster"],
    "slab work": ["slab work", "slab casting", "slab"],
    "shuttering": ["shuttering", "formwork"],
    "tiling": ["tiling", "tile work", "tile fitting"],
    "painting": ["painting", "paint work"],
    "wiring": ["wiring", "electrical work", "electrical wiring"],
    "plumbing": ["plumbing", "plumbing work"],
    "excavation": ["excavation", "digging"],
    "foundation work": ["foundation work", "foundation"],
    "flooring": ["flooring", "floor work"],
    "roofing": ["roofing", "roof work"],
    "concreting": ["concreting", "concrete work", "concrete pouring"],
    "curing": ["curing"],
    "waterproofing": ["waterproofing", "water proofing"],
}

FLOOR_PREFIXES = [
    "ground floor", "first floor", "second floor", "third floor",
    "fourth floor", "basement", "terrace", "top floor",
]

# ---------------------------------------------------------------------------
# Status / completion vocabulary
# ---------------------------------------------------------------------------

COMPLETED_WORDS = ["completed", "complete", "done", "finished", "khatam"]
STARTED_WORDS = ["started", "start", "begun", "begin", "commenced"]
STOPPED_WORDS = ["stopped", "halted", "paused", "on hold"]
DELAYED_WORDS = ["delayed", "delay", "late", "not arrived", "not received",
                 "has not arrived", "have not arrived", "pending"]
EXPECTED_WORDS = ["will arrive", "expected to arrive", "expected", "arriving"]
RECEIVED_WORDS = ["received", "arrived", "delivered"]
REQUEST_WORDS = ["needed", "required", "need", "require", "order", "send",
                 "please send", "requested"]
PLANNED_WORDS = ["planned", "scheduled", "will start", "starting tomorrow",
                 "to start"]
ISSUE_WORDS = ["issue", "problem", "damage", "damaged", "leak", "leakage",
               "crack", "cracked", "accident", "injury", "safety concern",
               "collapsed", "flooding", "flooded"]
LABOUR_WORDS = ["labour", "labor", "workers", "worker"]
ARRIVAL_WORDS = ["arrived", "arrive", "received", "delivered"]
SHORTAGE_WORDS = ["shortage", "khatam", "out of stock"]
_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")

REASON_PATTERN = re.compile(r"\bdue to ([a-z0-9 ,'-]+?)(?:[.,\n]|$)", re.IGNORECASE)
LOCATION_PATTERN = re.compile(r"\bat\s+((?:[A-Z][\w'-]*\s*){1,3})")

# Words that should never be swallowed into a `reason` phrase - if one of
# these appears after "due to", the reason phrase stops right before it.
# (e.g. "due to rain work stopped" -> reason is "rain", not "rain work stopped".)
_REASON_STOP_WORDS = set(
    w.lower() for w in (
        COMPLETED_WORDS + STARTED_WORDS + STOPPED_WORDS + DELAYED_WORDS
        + ["work", "kaam", "labour", "labor"]
    )
)


_REASON_BOUNDARY_WORDS = {"ka", "ki", "ke", "ko"} | {
    w for table in (MATERIAL_KEYWORDS, ACTIVITY_KEYWORDS) for variants in table.values()
    for v in variants for w in v.lower().split()
}

# ---------------------------------------------------------------------------
# Field extractors
# ---------------------------------------------------------------------------

def extract_material(text: str) -> Optional[str]:
    lowered = text.lower()
    for canonical, variants in MATERIAL_KEYWORDS.items():
        for variant in variants:
            if re.search(rf"\b{re.escape(variant)}\b", lowered):
                return canonical
    return None


def extract_activity(text: str) -> Optional[str]:
    lowered = text.lower()
    for canonical, variants in ACTIVITY_KEYWORDS.items():
        for variant in variants:
            match = re.search(rf"\b{re.escape(variant)}\b", lowered)
            if match:
                # Check for an immediately preceding floor/location prefix,
                # e.g. "ground floor brickwork".
                prefix_window = lowered[: match.start()].strip()
                for prefix in FLOOR_PREFIXES:
                    if prefix_window.endswith(prefix):
                        return f"{prefix} {canonical}"
                return canonical
    return None


def extract_reason(text: str) -> Optional[str]:
    match = REASON_PATTERN.search(text)
    if not match:
        return None
    words = match.group(1).strip().split()
    kept: list[str] = []
    for w in words:
        lw = w.lower().strip(",.")
        if lw in _REASON_STOP_WORDS:
            break
        # After the first word, stop at a Hindi postposition or an activity/material
        # word: "due to rain slab ka work stopped" -> reason "rain", not "rain slab ka".
        if kept and (lw in _REASON_BOUNDARY_WORDS):
            break
        kept.append(w)
    if not kept:
        return None
    return " ".join(kept)


def extract_location(original_text: str) -> Optional[str]:
    match = LOCATION_PATTERN.search(original_text)
    if match:
        loc = match.group(1).strip().rstrip(".,!?")
        if loc:
            return loc
    return None


def extract_worker_count(text: str) -> Optional[int]:
    n = find_number_near(text, r"labour|labor|worker")
    if n is not None:
        return int(n)
    return None


def extract_quantity_and_unit(text: str, material: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    unit = find_unit(text)
    quantity: Optional[float] = None
    if material:
        quantity = find_number_near(text, re.escape(material))
    if quantity is None and unit:
        quantity = find_number_near(text, re.escape(unit))
    if quantity is None:
        quantity = find_first_number(text)
        # Don't attach a bare number with no material/unit/labour context -
        # that would be guessing what it refers to.
        if unit is None and material is None:
            quantity = None
    return quantity, unit


# ---------------------------------------------------------------------------
# Event-type classification rules
# ---------------------------------------------------------------------------

def extract_percent(text: str) -> Optional[float]:
    """Explicit percentage ("50% complete") or "half done" -> 50. Never inferred otherwise."""
    m = _PERCENT_RE.search(text)
    if m:
        value = float(m.group(1))
        return value if 0 <= value <= 100 else None
    if re.search(r"\bhalf\b", text.lower()) and find_all(text, COMPLETED_WORDS):
        return 50.0
    return None


# Negation guard -----------------------------------------------------------
# A "completed"/"started" keyword must not produce a WORK_COMPLETED /
# WORK_STARTED event when the message actually says the opposite, e.g.
# "brickwork complete nahi hua" (-> "brickwork completed not hua").
# Hinglish negation is usually post-verbal ("complete nahi hua"), English
# is pre-verbal ("not completed"), so a negation word within
# _NEGATION_WINDOW tokens either side of the keyword cancels that keyword.
# Deliberately NOT included: bare "no" - it commonly means "number"
# ("block no 3 completed").
# When the guard cancels the only keyword, no WORK_* event is produced at all
# (Phase 1 has no "not completed" event type, and inventing one - or a
# wrong positive fact - is worse than extracting nothing).

_NEGATION_TOKENS = {
    "not", "never", "cannot",
    "didnt", "didn't", "hasnt", "hasn't", "havent", "haven't",
    "isnt", "isn't", "wasnt", "wasn't", "couldnt", "couldn't",
}
_NEGATION_WINDOW = 2
_TOKEN_RE = re.compile(r"[a-z']+")


def _has_unnegated_occurrence(text: str, phrase: str) -> bool:
    """True if `phrase` occurs in `text` at least once with no negation word
    within _NEGATION_WINDOW tokens before or after it."""
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    phrase_len = len(phrase.split())
    pattern = r"\b" + r"\s+".join(re.escape(p) for p in phrase.split()) + r"\b"
    for match in re.finditer(pattern, lowered):
        idx = len(_TOKEN_RE.findall(lowered[: match.start()]))
        window = (
            tokens[max(0, idx - _NEGATION_WINDOW): idx]
            + tokens[idx + phrase_len: idx + phrase_len + _NEGATION_WINDOW]
        )
        if not any(tok in _NEGATION_TOKENS for tok in window):
            return True
    return False


def _has_negated_occurrence(text: str, phrase: str) -> bool:
    """True if `phrase` occurs with a negation word within _NEGATION_WINDOW tokens ("aaya nahi")."""
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    phrase_len = len(phrase.split())
    pattern = r"\b" + r"\s+".join(re.escape(p) for p in phrase.split()) + r"\b"
    for match in re.finditer(pattern, lowered):
        idx = len(_TOKEN_RE.findall(lowered[: match.start()]))
        window = (tokens[max(0, idx - _NEGATION_WINDOW): idx]
                  + tokens[idx + phrase_len: idx + phrase_len + _NEGATION_WINDOW])
        if any(tok in _NEGATION_TOKENS for tok in window):
            return True
    return False


class _Rule:
    """A single classification rule: predicate + resulting event type/status."""

    def __init__(self, event_type: EventType, status: str, keywords: list[str],
                 requires_material: bool = False, requires_activity: bool = False,
                 requires_labour: bool = False, base_confidence: float = 0.5,
                 skip_if_negated: bool = False):
        self.event_type = event_type
        self.status = status
        self.keywords = keywords
        self.requires_material = requires_material
        self.requires_activity = requires_activity
        self.requires_labour = requires_labour
        self.base_confidence = base_confidence
        self.skip_if_negated = skip_if_negated

    def matches(self, text: str, material: Optional[str], activity: Optional[str]) -> Optional[list[str]]:
        if self.requires_material and not material:
            return None
        if self.requires_activity and not activity:
            return None
        if self.requires_labour and not find_all(text, LABOUR_WORDS):
            return None
        found = find_all(text, self.keywords)
        if self.skip_if_negated:
            found = [k for k in found if _has_unnegated_occurrence(text, k)]
        if not found:
            return None
        return found


# Ordered by priority - more specific rules first so e.g. a delayed
# material message isn't mis-classified as a generic site issue.
_RULES: list[_Rule] = [
    _Rule(EventType.MATERIAL_DELAYED, "delayed", DELAYED_WORDS, requires_material=True, base_confidence=0.55),
    _Rule(EventType.MATERIAL_EXPECTED, "expected", EXPECTED_WORDS, requires_material=True, base_confidence=0.55),
    _Rule(EventType.MATERIAL_RECEIVED, "received", RECEIVED_WORDS, requires_material=True, base_confidence=0.55),
    _Rule(EventType.MATERIAL_REQUEST, "requested", REQUEST_WORDS, requires_material=True, base_confidence=0.5),

    _Rule(EventType.LABOR_UPDATE, "reported", LABOUR_WORDS, requires_labour=True, base_confidence=0.5),

    _Rule(EventType.SITE_ISSUE, "reported", ISSUE_WORDS, base_confidence=0.5),

    _Rule(EventType.WORK_DELAYED, "delayed", STOPPED_WORDS + DELAYED_WORDS, requires_activity=True, base_confidence=0.55),
    _Rule(EventType.WORK_COMPLETED, "completed", COMPLETED_WORDS, requires_activity=True, base_confidence=0.55,
          skip_if_negated=True),
    _Rule(EventType.WORK_PLANNED, "planned", PLANNED_WORDS, requires_activity=True, base_confidence=0.5),
    _Rule(EventType.WORK_STARTED, "started", STARTED_WORDS, requires_activity=True, base_confidence=0.55,
          skip_if_negated=True),

    # Generic fallbacks: work stopped/delayed even without a matched
    # "known" activity keyword (activity stays None - never guessed).
    _Rule(EventType.WORK_DELAYED, "delayed", STOPPED_WORDS + DELAYED_WORDS, base_confidence=0.35),
]


def _classify(text: str, material: Optional[str], activity: Optional[str], percent: Optional[float]
              ) -> Optional[tuple[EventType, str, list[str]]]:
    """Return (event_type, status, matched_keywords), or None when nothing is reported."""
    future = has_future_marker(text)

    if material:
        # "cement aaya nahi" / "cement nahi mila": NOT received.
        for kw in ARRIVAL_WORDS:
            if _has_negated_occurrence(text, kw):
                return EventType.MATERIAL_DELAYED, "not_received", [f"not {kw}"]
        found = find_all(text, SHORTAGE_WORDS)
        if found:
            return EventType.MATERIAL_DELAYED, "shortage", found
        if future:
            found = find_all(text, ARRIVAL_WORDS + EXPECTED_WORDS)
            if found:
                return EventType.MATERIAL_EXPECTED, "expected", found

    if activity and future:
        # "kal brickwork start hoga": still to happen - never "started"/"completed".
        found = find_all(text, STARTED_WORDS + COMPLETED_WORDS + PLANNED_WORDS)
        if found or percent is not None:
            return EventType.WORK_PLANNED, "planned", found or [f"{percent:g}%"]

    if activity and percent is not None:
        if percent <= 0:
            return None                      # "0% complete": nothing has happened yet
        if percent >= 100:
            return EventType.WORK_COMPLETED, "completed", [f"{percent:g}%"]
        return EventType.WORK_PROGRESS, "in_progress", [f"{percent:g}%"]

    for rule in _RULES:
        found = rule.matches(text, material, activity)
        if found:
            return rule.event_type, rule.status, found
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_event(
    text: str,
    *,
    sender: Optional[str] = None,
    timestamp: Optional[datetime] = None,
    source: str = "whatsapp",
    reference_date: Optional[date] = None,
) -> Optional[ConstructionEvent]:
    """
    Run the full normalize -> classify -> extract-fields pipeline on a
    single message and return a ConstructionEvent, or None if no
    recognizable construction event is present in the text at all
    (e.g. small talk, greetings).
    """
    if not text or not text.strip():
        return None

    norm = normalize(text)
    normalized_text = norm.normalized_text

    material = extract_material(normalized_text)
    activity = extract_activity(normalized_text)
    percent = extract_percent(normalized_text)

    classification = _classify(normalized_text, material, activity, percent)
    if classification is None:
        return None

    event_type, status, matched_keywords = classification

    quantity, unit = extract_quantity_and_unit(normalized_text, material)
    worker_count = extract_worker_count(normalized_text)
    if event_type == EventType.LABOR_UPDATE:
        # worker_count is the dedicated field for labour headcount - avoid
        # double-reporting the same number as a generic quantity/unit.
        quantity, unit = None, None
    if event_type not in (EventType.WORK_PROGRESS, EventType.WORK_COMPLETED):
        percent = None

    # Relative dates resolve against the message's own date (never the server clock).
    # "kal" is only resolved when the tense makes it clear - otherwise flagged, not guessed.
    reference = reference_date or (timestamp.date() if timestamp else None)
    date_val, date_flag = resolve_relative_date(
        text.lower(), reference,
        future_hint=event_type in (EventType.WORK_PLANNED, EventType.MATERIAL_EXPECTED),
    )
    time_val = find_time(normalized_text)
    reason = extract_reason(normalized_text)
    location = extract_location(text)

    flags: list[str] = []
    if date_flag:
        flags.append(date_flag)
    if event_type in (EventType.MATERIAL_REQUEST, EventType.MATERIAL_RECEIVED) and quantity is None:
        flags.append("quantity_missing")
    if event_type == EventType.LABOR_UPDATE and worker_count is None:
        flags.append("worker_count_missing")
    if event_type in (EventType.WORK_STARTED, EventType.WORK_COMPLETED, EventType.WORK_DELAYED,
                      EventType.WORK_PLANNED, EventType.WORK_PROGRESS) and not activity:
        flags.append("activity_missing")

    event = ConstructionEvent(
        timestamp=timestamp,
        sender=sender,
        source=source,
        original_text=norm.original_text,
        normalized_text=normalized_text,
        event_type=event_type,
        activity=activity,
        material=material,
        quantity=quantity,
        unit=unit,
        worker_count=worker_count,
        percent_complete=percent,
        status=status,
        date=date_val,
        time=time_val,
        location=location,
        reason=reason,
        matched_keywords=matched_keywords,
        review_flags=flags,
    )
    return apply_confidence(event)
