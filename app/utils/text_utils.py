"""
SiteSync AI - low level text utilities
---------------------------------------
Small, dependency-light helpers shared by the normalizer and extractor:
  * number extraction (including simple Hindi/Hinglish number words)
  * unit detection
  * loose date/time phrase detection ("kal", "aaj", "parso", "10 baje")

These are intentionally simple, rule-based helpers for Phase 1 - not a
general-purpose NLP/date-parsing library.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Optional

# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

# Hinglish/Hindi number words -> int, for small counts commonly used when
# talking about labour headcount, bags, etc. Not exhaustive by design.
_WORD_NUMBERS = {
    "ek": 1, "one": 1,
    "do": 2, "two": 2,
    "teen": 3, "three": 3,
    "char": 4, "chaar": 4, "four": 4,
    "paanch": 5, "panch": 5, "five": 5,
    "chhe": 6, "che": 6, "six": 6,
    "saat": 7, "seven": 7,
    "aath": 8, "eight": 8,
    "nau": 9, "nine": 9,
    "das": 10, "dus": 10, "ten": 10,
}

_NUMBER_RE = re.compile(r"(?<!\w)(\d+(?:\.\d+)?)(?!\w)")


def find_first_number(text: str) -> Optional[float]:
    """
    Return the first standalone numeric quantity found in the text,
    checking digits first, then a small Hinglish number-word table.
    Returns None if nothing is found - never guesses.
    """
    match = _NUMBER_RE.search(text)
    if match:
        return float(match.group(1))

    lowered = text.lower()
    for word, value in _WORD_NUMBERS.items():
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            return float(value)
    return None


def find_number_near(text: str, keyword_pattern: str, window: int = 4) -> Optional[float]:
    """
    Find a number that appears within `window` words of a keyword match
    (e.g. a unit like "bags" or "labour"). Falls back to None - never
    guesses a quantity that isn't actually near the relevant word.
    """
    words = text.split()
    lowered_words = [w.lower() for w in words]
    keyword_re = re.compile(keyword_pattern)

    for i, w in enumerate(lowered_words):
        if keyword_re.search(w):
            lo = max(0, i - window)
            hi = min(len(words), i + window + 1)
            snippet = " ".join(words[lo:hi])
            n = find_first_number(snippet)
            if n is not None:
                return n
    return None


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

# Canonical unit -> variants seen in informal English/Hindi/Hinglish text.
UNIT_VARIANTS: dict[str, list[str]] = {
    "bag": ["bag", "bags", "bori", "boriyan", "boriya"],
    "truck": ["truck", "trucks", "trolley", "trolleys"],
    "ton": ["ton", "tons", "tonne", "tonnes"],
    "kg": ["kg", "kgs", "kilogram", "kilograms"],
    "cft": ["cft", "cu.ft", "cubic feet"],
    "brass": ["brass"],
    "piece": ["piece", "pieces", "pcs", "pc"],
    "sqft": ["sqft", "sq.ft", "square feet", "square foot"],
    "labour": ["labour", "labor", "labourer", "labourers", "workers", "worker"],
}

_UNIT_LOOKUP: dict[str, str] = {
    variant: canonical
    for canonical, variants in UNIT_VARIANTS.items()
    for variant in variants
}


def find_unit(text: str) -> Optional[str]:
    """Return the canonical unit name if any known unit variant appears."""
    lowered = text.lower()
    for variant, canonical in sorted(_UNIT_LOOKUP.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(variant)}\b", lowered):
            return canonical
    return None


# ---------------------------------------------------------------------------
# Loose date / time phrases
# ---------------------------------------------------------------------------

_TIME_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje)\b", re.IGNORECASE
)

# Words that mark an event as still to happen / already happened. Used to decide
# what Hindi "kal" (yesterday OR tomorrow) means - we never guess without one.
FUTURE_MARKERS = [
    "will", "shall", "going to", "tomorrow", "expected", "planned", "scheduled",
    "hoga", "hogi", "honge", "jayega", "jayegi", "jaayega", "karenge", "karunga", "karna hai", "karna hoga",
    "ayega", "aayega", "aaega", "ayenge", "aayenge", "kar denge", "shuru karenge",
]
PAST_MARKERS = [
    "aaya", "aayi", "aaye", "arrived", "received", "delivered", "completed", "started", "stopped",
    "hua", "hui", "hue", "kiya", "kar diya", "gaya", "gayi", "tha", "thi", "mila", "mili", "done", "finished",
]


def _has_any(text: str, phrases: list[str]) -> bool:
    return bool(find_all(text, phrases))


def has_future_marker(text: str) -> bool:
    return _has_any(text, FUTURE_MARKERS)


def has_past_marker(text: str) -> bool:
    return _has_any(text, PAST_MARKERS)


def resolve_relative_date(text: str, reference: Optional[date], future_hint: bool = False):
    """
    Resolve "today/aaj", "yesterday", "tomorrow" and the ambiguous Hindi "kal"/"parso"
    against `reference` (the message's own date - never the server clock).

    Returns (date_or_None, flag_or_None):
      * no relative word            -> (None, None)
      * relative word, no reference -> (None, "date_unresolved")
      * "kal"/"parso" with only future cues -> +1/+2 days; only past cues -> -1/-2 days;
        both or neither -> (None, "ambiguous_date")   (we do not guess)
    """
    lowered = text.lower()

    def has(word: str) -> bool:
        return bool(re.search(rf"\b{word}\b", lowered))

    explicit = [("today", 0), ("aaj", 0), ("yesterday", -1), ("tomorrow", 1)]
    for word, offset in explicit:
        if has(word):
            return (reference + timedelta(days=offset), None) if reference else (None, "date_unresolved")

    for word, step in (("kal", 1), ("parso", 2)):
        if has(word):
            if reference is None:
                return None, "date_unresolved"
            future = future_hint or has_future_marker(lowered)
            past = has_past_marker(lowered)
            if future and not past:
                return reference + timedelta(days=step), None
            if past and not future:
                return reference - timedelta(days=step), None
            return None, "ambiguous_date"
    return None, None


def find_time(text: str) -> Optional[time]:
    """Detect a simple explicit time phrase like '10 baje' or '4pm'."""
    match = _TIME_RE.search(text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = match.group(3).lower()

    if suffix == "pm" and hour != 12:
        hour += 12
    if suffix == "am" and hour == 12:
        hour = 0
    # "baje" alone (no am/pm) - keep as given, 24h clock assumption for
    # anything >12, otherwise leave as-is (ambiguous, so no shifting).
    if hour > 23:
        return None
    return time(hour=hour, minute=minute)


def contains_any(text: str, phrases: list[str]) -> Optional[str]:
    """Return the first phrase from `phrases` found in text (word-boundary
    aware), or None. Case-insensitive."""
    lowered = text.lower()
    for phrase in phrases:
        pattern = r"\b" + r"\s+".join(re.escape(p) for p in phrase.split()) + r"\b"
        if re.search(pattern, lowered):
            return phrase
    return None


def find_all(text: str, phrases: list[str]) -> list[str]:
    """Return every phrase from `phrases` found in text."""
    lowered = text.lower()
    found = []
    for phrase in phrases:
        pattern = r"\b" + r"\s+".join(re.escape(p) for p in phrase.split()) + r"\b"
        if re.search(pattern, lowered):
            found.append(phrase)
    return found
