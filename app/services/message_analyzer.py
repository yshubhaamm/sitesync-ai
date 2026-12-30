"""
SiteSync AI - Message Analyzer (paragraph-safe extraction)
-----------------------------------------------------------
`extract_event` (Phase 1) returns ONE event per text, so a paragraph such as

    Aaj ka update:
    brickwork shuru ho gaya
    22 labour aaye
    cement kal ayega

used to yield a single event and silently lose the rest. This module fixes that
WITHOUT changing any Phase 1 rule:

  1. split the message into pieces: lines/bullets -> sentences -> clauses
  2. run the unchanged `extract_event` on every piece
  3. account for every piece (extracted / needs_attention / ignored)

Guarantees (and their limits - be honest about them):
  * Splitting never drops text: every piece is a verbatim slice of the original.
  * Nothing construction-looking disappears silently: a piece that mentions
    activities/materials/labour/issues but yields no event is reported as
    `needs_attention` with a reason, instead of vanishing.
  * It does NOT guarantee every fact is understood - the extractor is still
    rule-based. The guarantee is that you can SEE what was and wasn't understood.

Clause splitting (on "," / "aur" / "and" / "phir" / "but" ...) is adaptive: a
line is only split when at least two resulting pieces independently yield an
event, so "sand aur cement chahiye" or "kaam ruk gaya, baarish ki wajah se" are
not torn apart. A bare item list that shares one verb ("cement 50 bags, sand
20 bags chahiye") is handled by letting bare items inherit the neighbouring
event's type, flagged for review.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from app.models.analysis import MessageAnalysis, SegmentResult, SegmentStatus
from app.models.events import ConfidenceLabel, ConstructionEvent, EventType
from app.services.confidence import apply_confidence
from app.services.event_extractor import (
    ACTIVITY_KEYWORDS,
    ISSUE_WORDS,
    LABOUR_WORDS,
    MATERIAL_KEYWORDS,
    extract_activity,
    extract_event,
    extract_material,
    extract_quantity_and_unit,
    extract_reason,
)
from app.services.text_normalizer import normalize
from app.utils.text_utils import find_all, find_unit

# ---------------------------------------------------------------------------
# 1. Splitting
# ---------------------------------------------------------------------------

_BULLET_RE = re.compile(r"^\s*(?:[-*\u2022\u2013\u2014]+|\d{1,2}[.)])\s+")
# Sentence boundary: ". " "! " "? " or ";" (a '.' inside "2.5" or "sq.ft" has no space after it).
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\s*;\s*")
# Clause boundary: comma (but not inside "1,000") or a conjunction word.
_CLAUSE_SPLIT_RE = re.compile(r"\s*,\s*(?=\D)|\s+(?:aur|and|phir|then|lekin|but|also|plus)\s+", re.IGNORECASE)


def split_lines_and_sentences(text: str) -> list[str]:
    """Split a message into lines/bullets and sentences. Pieces are verbatim slices."""
    pieces: list[str] = []
    for line in re.split(r"[\r\n]+", text):
        line = _BULLET_RE.sub("", line).strip()
        if not line:
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            sentence = sentence.strip()
            if sentence:
                pieces.append(sentence)
    return pieces


def _clause_parts(segment: str) -> list[str]:
    return [p.strip() for p in _CLAUSE_SPLIT_RE.split(segment) if p and p.strip()]


# ---------------------------------------------------------------------------
# 2. Helpers: "does this look like construction information?"
# ---------------------------------------------------------------------------

_NEGATION_RE = re.compile(r"\b(?:not|never|cannot|didn'?t|hasn'?t|haven'?t|isn'?t|wasn'?t)\b")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
# Status words strong enough that a line containing one deserves a human glance even if
# no activity/material was recognised. Generic chat words ("done", "send", "need", "start") are excluded on purpose.
_STRONG_STATUS_WORDS = ["completed", "started", "stopped", "delayed", "arrived", "received", "expected", "needed", "required"]
_FILLER_WORDS = {"of", "ka", "ki", "ke", "ko", "aur", "and", "the", "a", "an", "bag", "bags", "pcs", "piece", "pieces"}


def _looks_like_construction(normalized: str) -> bool:
    if extract_activity(normalized) or extract_material(normalized):
        return True
    if find_all(normalized, LABOUR_WORDS) or find_all(normalized, ISSUE_WORDS):
        return True
    if extract_reason(normalized):
        return True
    return bool(re.search(r"\d", normalized) and find_unit(normalized))


def _all_materials(normalized: str) -> list[str]:
    low = normalized.lower()
    return [c for c, variants in MATERIAL_KEYWORDS.items()
            if any(re.search(rf"\b{re.escape(v)}\b", low) for v in variants)]


def _all_activities(normalized: str) -> list[str]:
    low = normalized.lower()
    return [c for c, variants in ACTIVITY_KEYWORDS.items()
            if any(re.search(rf"\b{re.escape(v)}\b", low) for v in variants)]


def _is_bare_item(normalized: str) -> Optional[str]:
    """If the piece is only a noun phrase (a material or an activity, maybe with a
    quantity), return 'material'/'activity'; else None. Used for list inheritance."""
    low = normalized.lower()
    material, activity = extract_material(low), extract_activity(low)
    if not (material or activity):
        return None
    leftover = low
    for table in (MATERIAL_KEYWORDS, ACTIVITY_KEYWORDS):
        for variants in table.values():
            for v in variants:
                leftover = re.sub(rf"\b{re.escape(v)}\b", " ", leftover)
    unit = find_unit(low)
    if unit:
        leftover = re.sub(rf"\b{re.escape(unit)}s?\b", " ", leftover)
    tokens = [t for t in re.findall(r"[a-z]+", re.sub(r"\d+(?:\.\d+)?", " ", leftover)) if t not in _FILLER_WORDS]
    if tokens:
        return None
    return "material" if material else "activity"


# ---------------------------------------------------------------------------
# 3. Readable one-liners
# ---------------------------------------------------------------------------

_TITLES = {
    EventType.WORK_STARTED: "Work started",
    EventType.WORK_COMPLETED: "Work completed",
    EventType.WORK_DELAYED: "Work delayed",
    EventType.WORK_PLANNED: "Work planned",
    EventType.WORK_PROGRESS: "Work in progress",
    EventType.MATERIAL_REQUEST: "Material requested",
    EventType.MATERIAL_EXPECTED: "Material expected",
    EventType.MATERIAL_RECEIVED: "Material received",
    EventType.MATERIAL_DELAYED: "Material delayed",
    EventType.LABOR_UPDATE: "Labour update",
    EventType.SITE_ISSUE: "Site issue",
}


def describe_event(event: ConstructionEvent) -> str:
    """Plain-language one-liner, e.g. 'Material requested — 50 bag cement (at Site B)'."""
    title = _TITLES.get(event.event_type, event.event_type.value)
    if event.event_type == EventType.MATERIAL_DELAYED:
        title = {"not_received": "Material NOT received", "shortage": "Material shortage"}.get(event.status or "", "Material delayed")
    bits: list[str] = []
    if event.event_type == EventType.LABOR_UPDATE and event.worker_count is not None:
        bits.append(f"{event.worker_count} workers")
    if event.activity:
        bits.append(event.activity)
    if event.percent_complete is not None:
        bits.append(f"{event.percent_complete:g}% complete")
    if event.material:
        qty = ""
        if event.quantity is not None:
            qty = f"{event.quantity:g} {event.unit} " if event.unit else f"{event.quantity:g} "
        bits.append(f"{qty}{event.material}")
    if event.event_type == EventType.SITE_ISSUE and not bits:
        bits.append(event.original_text.strip().rstrip("."))
    line = f"{title} — {', '.join(bits)}" if bits else title
    extras = []
    if event.location:
        extras.append(f"at {event.location}")
    if event.reason:
        extras.append(f"reason: {event.reason}")
    if event.date:
        extras.append(event.date.strftime("%d %b"))
    if event.time:
        extras.append(event.time.strftime("%H:%M"))
    return line + (f" ({'; '.join(extras)})" if extras else "")


# ---------------------------------------------------------------------------
# 4. Core: analyze one message
# ---------------------------------------------------------------------------

def _is_question(piece: str) -> bool:
    return piece.rstrip().endswith("?")


def _extract(piece: str, **ctx) -> Optional[ConstructionEvent]:
    # "cement aaya?" asks something; it does not report that cement arrived.
    if _is_question(piece):
        return None
    return extract_event(piece, **ctx)


def _inherit_event(donor: ConstructionEvent, piece: str, kind: str, ctx: dict) -> Optional[ConstructionEvent]:
    """Create an event for a bare item ('sand 20 bags') that shares the neighbouring
    event's verb. Confidence is lowered so it lands in the review bucket."""
    norm = normalize(piece)
    material = extract_material(norm.normalized_text) if kind == "material" else None
    activity = extract_activity(norm.normalized_text) if kind == "activity" else None
    if kind == "material" and donor.event_type not in (
        EventType.MATERIAL_REQUEST, EventType.MATERIAL_EXPECTED, EventType.MATERIAL_RECEIVED, EventType.MATERIAL_DELAYED):
        return None
    if kind == "activity" and donor.event_type not in (
        EventType.WORK_STARTED, EventType.WORK_COMPLETED, EventType.WORK_DELAYED):
        return None
    quantity, unit = (None, None)
    if kind == "material":
        quantity, unit = extract_quantity_and_unit(norm.normalized_text, material)
    event = ConstructionEvent(
        timestamp=ctx.get("timestamp"), sender=ctx.get("sender"), source=ctx.get("source", "whatsapp"),
        original_text=norm.original_text, normalized_text=norm.normalized_text,
        event_type=donor.event_type, status=donor.status,
        activity=activity if kind == "activity" else None, material=material,
        quantity=quantity, unit=unit, date=donor.date, time=donor.time,
        location=donor.location, reason=donor.reason,
        matched_keywords=list(donor.matched_keywords),
        review_flags=[f for f in donor.review_flags if f != "quantity_missing"] + ["inferred_verb"],
    )
    if kind == "material" and quantity is None:
        event.review_flags.append("quantity_missing")
    return apply_confidence(event)


def _segments_for_line(line: str, ctx: dict) -> list[tuple[str, Optional[ConstructionEvent], Optional[str]]]:
    """Return [(piece_text, event_or_None, note_or_None)] for one sentence/line."""
    parts = _clause_parts(line)
    if len(parts) >= 2 and any(_is_question(p) for p in parts):
        # "brickwork ho gaya, kya cement aaya?" - the '?' belongs to the last clause only.
        return [(p, _extract(p, **ctx), None) for p in parts]
    whole = _extract(line, **ctx)
    if len(parts) < 2:
        return [(line, whole, None)]

    events = [_extract(p, **ctx) for p in parts]
    found = [i for i, e in enumerate(events) if e is not None]
    if len(found) < 2:
        # Not two independent facts. Maybe ONE shared verb over a bare item list
        # ("cement 50 bags, sand 20 bags chahiye"): give bare items the donor's type.
        if len(found) == 1:
            donor_i = found[0]
            donor = events[donor_i]
            inherited: dict[int, ConstructionEvent] = {}
            for i, p in enumerate(parts):
                if i == donor_i:
                    continue
                kind = _is_bare_item(normalize(p).normalized_text)
                if kind:
                    ev = _inherit_event(donor, p, kind, ctx)
                    if ev:
                        inherited[i] = ev
            if inherited:
                return [(p, events[i] if i == donor_i else inherited.get(i), None if i == donor_i else
                         "Verb taken from the neighbouring part of the same sentence - please verify.")
                        for i, p in enumerate(parts)]
        return [(line, whole, None)]

    return [(p, events[i], None) for i, p in enumerate(parts)]


def _classify_piece(piece: str, event: Optional[ConstructionEvent], note: Optional[str]) -> tuple[SegmentStatus, Optional[str]]:
    norm = normalize(piece).normalized_text
    if event is not None:
        warnings = [note] if note else []
        extra_materials = [m for m in _all_materials(norm) if m != event.material]
        if event.material and extra_materials:
            warnings.append(f"Also mentions {', '.join(extra_materials)}; only '{event.material}' was captured.")
        extra_acts = [a for a in _all_activities(norm) if event.activity is None or a not in event.activity]
        if extra_acts and event.activity is not None:
            warnings.append(f"Also mentions {', '.join(extra_acts)}; only '{event.activity}' was captured.")
        return SegmentStatus.EXTRACTED, (" ".join(warnings) or None)
    if _DEVANAGARI_RE.search(piece):
        return SegmentStatus.NEEDS_ATTENTION, "Hindi (Devanagari) script is not supported yet - this line was not read."
    if _looks_like_construction(norm):
        if _is_question(piece):
            why = "Looks like a question, not a report - not extracted."
        elif _NEGATION_RE.search(norm):
            why = "Looks like something was NOT done/received (negation) - no event type exists for that, so it was not extracted."
        else:
            why = "Contains construction words but did not match a known pattern - please review."
        return SegmentStatus.NEEDS_ATTENTION, why
    if find_all(norm, _STRONG_STATUS_WORDS):
        return SegmentStatus.NEEDS_ATTENTION, ("Mentions progress/status but no known activity or material was recognised "
                                               "(typo or new word?) - please review.")
    return SegmentStatus.IGNORED, None


def extract_events(
    text: str,
    *,
    sender: Optional[str] = None,
    timestamp: Optional[datetime] = None,
    source: str = "whatsapp",
    reference_date: Optional[date] = None,
) -> list[ConstructionEvent]:
    """All events in a message, in the order they appear (paragraph-safe `extract_event`)."""
    return analyze_message(text, sender=sender, timestamp=timestamp, source=source,
                           reference_date=reference_date).events


def analyze_message(
    text: str,
    *,
    sender: Optional[str] = None,
    timestamp: Optional[datetime] = None,
    source: str = "whatsapp",
    reference_date: Optional[date] = None,
) -> MessageAnalysis:
    ctx = dict(sender=sender, timestamp=timestamp, source=source, reference_date=reference_date)
    segments: list[SegmentResult] = []
    events: list[ConstructionEvent] = []

    for line in split_lines_and_sentences(text or ""):
        for piece, event, note in _segments_for_line(line, ctx):
            status, why = _classify_piece(piece, event, note)
            seg = SegmentResult(
                index=len(segments) + 1, text=piece, status=status, event=event,
                summary=describe_event(event) if event else None, note=why,
            )
            if event is not None and why and "Also mentions" in why:
                event.review_flags.append("partial_capture")
                apply_confidence(event)
            segments.append(seg)
            if event is not None:
                events.append(event)

    analysis = MessageAnalysis(
        original_text=text, sender=sender, timestamp=timestamp, segments=segments, events=events,
        facts_found=len(events),
        needs_attention=sum(1 for s in segments if s.status == SegmentStatus.NEEDS_ATTENTION),
    )
    analysis.summary = render_message_summary(analysis)
    return analysis


# ---------------------------------------------------------------------------
# 5. Readable text (deterministic, report-style - not an LLM call)
# ---------------------------------------------------------------------------

def _who_when(a: MessageAnalysis) -> str:
    who = a.sender or "Unknown sender"
    return f"{who} · {a.timestamp:%d %b %Y, %H:%M}" if a.timestamp else who


def render_message_summary(a: MessageAnalysis) -> str:
    n_fact, n_att = a.facts_found, a.needs_attention
    head = f"Message from {_who_when(a)} — {n_fact} fact{'s' if n_fact != 1 else ''} found"
    head += f", {n_att} need{'s' if n_att == 1 else ''} attention" if n_att else ", every construction-related line understood"
    lines = [head, ""]
    k = 0
    for s in a.segments:
        if s.status == SegmentStatus.EXTRACTED:
            k += 1
            flag = "  (low confidence)" if s.event and s.event.confidence_label == ConfidenceLabel.REJECTED else ""
            lines.append(f"{k}. ✅ {s.summary}{flag}")
            lines.append(f"      ↳ “{s.text}”")
            if s.note:
                lines.append(f"      ⚠ {s.note}")
        elif s.status == SegmentStatus.NEEDS_ATTENTION:
            lines.append(f"⚠ Not understood: “{s.text}”")
            lines.append(f"      {s.note}")
    if k == 0 and n_att == 0:
        lines.append("No construction information in this message.")
    return "\n".join(lines).rstrip() + "\n"


def build_export_report(analyses: list[MessageAnalysis], total_messages: int) -> str:
    """Readable report for a whole chat: facts grouped by day + a 'needs attention' list."""
    useful = [a for a in analyses if a.facts_found or a.needs_attention]
    facts = sum(a.facts_found for a in analyses)
    attn = sum(a.needs_attention for a in analyses)
    ignored = total_messages - len(useful)
    lines = [
        "# Chat analysis", "",
        f"**{total_messages}** messages read · **{facts}** facts extracted · "
        f"**{attn}** item(s) need attention · **{ignored}** message(s) with no construction info", "",
    ]
    current_day = None
    for a in sorted(useful, key=lambda m: (m.timestamp is None, m.timestamp or datetime.min)):
        if not a.facts_found:
            continue
        day = a.timestamp.strftime("%A, %d %b %Y") if a.timestamp else "Date unknown"
        if day != current_day:
            lines += ["", f"## {day}", ""]
            current_day = day
        t = f"{a.timestamp:%H:%M} · " if a.timestamp else ""
        lines.append(f"**{t}{a.sender or 'Unknown sender'}**")
        k = 0
        for s in a.segments:
            if s.status == SegmentStatus.EXTRACTED:
                k += 1
                lines.append(f"{k}. {s.summary}" + (f"  \n   ⚠ {s.note}" if s.note else ""))
        lines.append("")
    needing = [(a, s) for a in useful for s in a.segments if s.status == SegmentStatus.NEEDS_ATTENTION]
    lines += ["", f"## ⚠ Needs attention ({len(needing)})", ""]
    if not needing:
        lines.append("Nothing — every construction-related line was understood.")
    for a, s in needing:
        when = f"{a.timestamp:%d %b %H:%M} · " if a.timestamp else ""
        lines.append(f"- {when}{a.sender or 'Unknown'}: “{s.text}” — {s.note}")
    return "\n".join(lines).rstrip() + "\n"
