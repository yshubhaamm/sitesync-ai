"""
SiteSync AI - WhatsApp Export Parser
------------------------------------
Parses raw text exported from WhatsApp ("Export chat" -> without media)
into a list of `WhatsAppMessage` objects.

Supports the two common export line formats:

    Android:  12/08/24, 9:41 am - Ramesh: brickwork ho gya
    iOS:      [12/08/2024, 9:41:03 AM] Ramesh: brickwork ho gya

Multi-line messages (a sender hits enter without WhatsApp starting a new
timestamped line) are merged into the previous message's text.

System messages ("Messages and calls are end-to-end encrypted...",
"X added Y", "You created group ...") are flagged via
`is_system_message=True` so downstream stages can skip them, but they
are NOT dropped here - Phase 1 keeps parsing lossless and lets later
stages decide what to do with each message.

This module does NOT attempt to be a fully general WhatsApp-export
parser for every locale/date format in existence - it covers the common
patterns seen in Indian-locale exports, and is written so new patterns
can be added to `_LINE_PATTERNS` without touching the rest of the
pipeline.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from app.models.events import WhatsAppMessage

# ---------------------------------------------------------------------------
# Line patterns
# ---------------------------------------------------------------------------
# Each pattern must expose named groups: date, time, sender, message.
# Ordered from most to least specific.

_LINE_PATTERNS = [
    # Android: "12/08/24, 9:41 am - Ramesh Kumar: brickwork ho gya"
    re.compile(
        r"^(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*"
        r"(?P<time>\d{1,2}:\d{2}(?:\s?[APap][Mm])?)\s*-\s*"
        r"(?P<sender>[^:]+):\s*(?P<message>.*)$"
    ),
    # iOS: "[12/08/2024, 9:41:03 AM] Ramesh Kumar: brickwork ho gya"
    re.compile(
        r"^\[(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*"
        r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?)\]\s*"
        r"(?P<sender>[^:]+):\s*(?P<message>.*)$"
    ),
]

# A timestamped line with no ":" sender split is a system message, e.g.:
# "12/08/24, 9:41 am - Ramesh Kumar added Suresh"
# "12/08/24, 9:41 am - Messages and calls are end-to-end encrypted."
_SYSTEM_LINE_PATTERN = re.compile(
    r"^\[?(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?)\]?\s*-?\s*"
    r"(?P<message>.*)$"
)

_SYSTEM_MESSAGE_HINTS = [
    "end-to-end encrypted",
    "added",
    "removed",
    "created group",
    "changed the subject",
    "changed this group's icon",
    "left",
    "changed the group description",
    "security code changed",
    "you were added",
]

# Invisible direction/BOM marks that WhatsApp (esp. iOS) puts at the start of lines. Without
# stripping them a real message line is not recognised and gets glued onto the previous message.
_INVISIBLE = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\ufeff"

_HEADER_DATE_RE = re.compile(r"^\[?(\d{1,2})/(\d{1,2})/(\d{2,4})")


def _formats(date_order: str) -> list[str]:
    first, second = ("%d", "%m") if date_order == "dmy" else ("%m", "%d")
    out = []
    for year in ("%y", "%Y"):
        for clock in ("%I:%M %p", "%H:%M", "%I:%M:%S %p", "%H:%M:%S"):
            out.append(f"{first}/{second}/{year} {clock}")
    return out


def detect_date_order(raw_text: str) -> tuple[str, bool]:
    """
    Decide whether the export is day-first ("dmy") or month-first ("mdy").
    Returns (order, ambiguous). A date like 25/08 or 08/25 settles it; if every date is
    <= 12 in both positions it cannot be known, so we assume day-first (the Indian default)
    and report ambiguous=True so the caller can warn instead of silently guessing.
    """
    first_gt12 = second_gt12 = False
    for line in raw_text.splitlines():
        m = _HEADER_DATE_RE.match(line.strip(_INVISIBLE + " \t"))
        if m:
            first_gt12 |= int(m.group(1)) > 12
            second_gt12 |= int(m.group(2)) > 12
    if first_gt12 and not second_gt12:
        return "dmy", False
    if second_gt12 and not first_gt12:
        return "mdy", False
    return "dmy", not (first_gt12 and second_gt12)


def _parse_timestamp(date_str: str, time_str: str, date_order: str = "dmy") -> Optional[datetime]:
    combined = f"{date_str} {time_str}".replace("\u202f", " ").replace("\u00a0", " ").strip()
    combined = re.sub(r"(?<=\d)\s*([APap][Mm])$", r" \1", combined)      # "9:41am" -> "9:41 am"
    for fmt in _formats(date_order):
        try:
            return datetime.strptime(combined, fmt)
        except ValueError:
            continue
    return None


def _looks_like_system_message(message: str) -> bool:
    lowered = message.lower()
    return any(hint in lowered for hint in _SYSTEM_MESSAGE_HINTS)


def parse_line(line: str, date_order: str = "dmy") -> Optional[WhatsAppMessage]:
    """
    Parse one exported line into a WhatsAppMessage, or None if it does not start a new
    message (i.e. it is a continuation line of a multi-line message).
    """
    line = line.strip(_INVISIBLE)
    for pattern in _LINE_PATTERNS:
        match = pattern.match(line)
        if match:
            ts = _parse_timestamp(match.group("date"), match.group("time"), date_order)
            return WhatsAppMessage(
                raw_line=line,
                timestamp=ts,
                sender=match.group("sender").strip(),
                text=match.group("message").strip().strip(_INVISIBLE).strip(),
                is_system_message=False,
            )

    sys_match = _SYSTEM_LINE_PATTERN.match(line)
    if sys_match and _looks_like_system_message(sys_match.group("message")):
        ts = _parse_timestamp(sys_match.group("date"), sys_match.group("time"), date_order)
        return WhatsAppMessage(
            raw_line=line,
            timestamp=ts,
            sender=None,
            text=sys_match.group("message").strip().strip(_INVISIBLE).strip(),
            is_system_message=True,
        )
    return None


def parse_export(raw_text: str, date_order: str = "auto") -> list[WhatsAppMessage]:
    """
    Parse a whole exported/pasted chat. Lines that do not start with a timestamp are
    continuation lines of the previous message (WhatsApp does this for multi-line messages).
    `date_order`: "auto" (detect, see detect_date_order), "dmy" or "mdy".
    """
    order = detect_date_order(raw_text)[0] if date_order == "auto" else date_order
    messages: list[WhatsAppMessage] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip(_INVISIBLE + "\r\n")
        if not line.strip():
            continue
        parsed = parse_line(line, order)
        if parsed is not None:
            messages.append(parsed)
        elif messages:
            prev = messages[-1]
            prev.text = f"{prev.text}\n{line.strip()}".strip()
            prev.is_continuation = True
        # a non-matching line before any message is export header noise - skipped
    return messages


def parse_export_file(path: str, encoding: str = "utf-8-sig", date_order: str = "auto") -> list[WhatsAppMessage]:
    with open(path, "r", encoding=encoding, errors="replace") as f:
        return parse_export(f.read(), date_order)
