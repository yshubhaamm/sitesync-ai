"""
THE single processing pipeline. Pasted chat text and uploaded .txt exports both end up here.

  validate -> parse messages (date/time/sender) -> skip system/media/already-imported ->
  normalise + extract events (paragraph-safe) -> optional LLM for lines the rules missed ->
  confidence routing -> duplicate detection -> SQLite -> milestone recompute -> daily reports
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, time
from typing import Optional

import httpx

from app.config import Settings
from app.db import repositories as repo
from app.db.database import transaction
from app.models.analysis import SegmentStatus
from app.models.events import ConfidenceLabel, ConstructionEvent, EventType
from app.services import llm_assist
from app.services.deduplication import classify_duplicate
from app.services.message_analyzer import analyze_message
from app.services.milestone_engine import fold_events, load_template
from app.services.report_service import build_daily_report
from app.services.text_normalizer import normalize
from app.services.whatsapp_parser import detect_date_order, parse_export

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_MEDIA_RE = re.compile(
    r"^(?:<media omitted>|<attached:.*>|.*\(file attached\)|(?:image|video|audio|sticker|document|gif) omitted"
    r"|this message was deleted|you deleted this message|null)$", re.IGNORECASE)


class ImportValidationError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def validate_project_id(project_id: str) -> str:
    if not PROJECT_ID_RE.match(project_id or ""):
        raise ImportValidationError("invalid_project_id", "project_id must be 1-64 characters: letters, digits, '-' or '_'.", 422)
    return project_id


# --------------------------------------------------------------------------- milestones
def recompute_milestones(conn, settings: Settings, project_id: str):
    """Rebuild milestone state + history from ALL stored events. Returns (fold_result, changes)."""
    before = {m["milestone_id"]: m for m in repo.load_milestones(conn, project_id)}
    events = [repo.row_to_event(r) for r in repo.fetch_events(conn, project_id) if r["event_type"] != "UNKNOWN"]
    result = fold_events(events, list(before.values()), settings)
    meta = {"unmapped_activities": result.unmapped_activities, "general_delay_events": result.general_delays}
    repo.save_milestone_states(conn, project_id, result.states, result.transitions, meta)
    changes = [
        {"milestone_id": s["milestone_id"], "name": s["name"],
         "old_status": before[s["milestone_id"]]["status"], "new_status": s["status"],
         "old_progress": before[s["milestone_id"]]["progress_percent"], "new_progress": s["progress_percent"]}
        for s in result.states
        if (s["status"], s["progress_percent"]) != (before[s["milestone_id"]]["status"], before[s["milestone_id"]]["progress_percent"])
    ]
    return result, changes


def project_state(conn, project_id: str, include_history: bool = False) -> dict:
    project = repo.get_project(conn, project_id)
    rows = repo.load_milestones(conn, project_id)
    total_w = sum(r["weight"] for r in rows) or 1.0
    meta = json.loads(project["state_meta"] or "{}")
    counts = Counter(r["status"] for r in rows)
    event_stats = conn.execute(
        """SELECT SUM(review_status='needs_review' AND event_type!='UNKNOWN') AS review,
                  SUM(event_type='UNKNOWN') AS unknown, COUNT(*) AS total
           FROM events WHERE project_id=? AND is_duplicate=0""", (project_id,)).fetchone()
    state = {
        "project_id": project_id,
        "overall_progress_percent": round(sum(r["progress_percent"] * r["weight"] for r in rows) / total_w, 2),
        "summary": {"total": len(rows), "completed": counts["completed"], "in_progress": counts["in_progress"],
                    "delayed": counts["delayed"], "not_started": counts["not_started"]},
        "milestones": [{
            "milestone_id": r["milestone_id"], "name": r["name"], "status": r["status"],
            "progress_percent": r["progress_percent"], "started_at": r["started_at"], "completed_at": r["completed_at"],
            "scopes_completed": r["scopes_completed"], "notes": r["notes"], "last_event_id": r["last_event_id"]} for r in rows],
        "unmapped_activities": meta.get("unmapped_activities", []),
        "general_delay_events": meta.get("general_delay_events", 0),
        "events_pending_review": event_stats["review"] or 0,
        "messages_not_understood": event_stats["unknown"] or 0,
        "events_total": event_stats["total"] or 0,
        "progress_note": ("Progress counts only completed milestones and percentages explicitly reported in the chat; "
                          "a milestone that merely started shows its configured start value (default 0)."),
    }
    if include_history:
        state["history"] = repo.load_history(conn, project_id)
    return state


# --------------------------------------------------------------------------- import
def import_chat(conn, settings: Settings, *, project_id: str, raw_text: str, source: str,
                filename: Optional[str] = None, reference_date: Optional[date] = None,
                http_client: Optional[httpx.Client] = None) -> dict:
    validate_project_id(project_id)
    if raw_text is None or not raw_text.strip():
        raise ImportValidationError("empty_input", "The chat text is empty.")
    if len(raw_text) > settings.max_text_chars:
        raise ImportValidationError("input_too_large", f"Chat is longer than {settings.max_text_chars} characters.", 413)

    order, ambiguous = (detect_date_order(raw_text) if settings.date_order == "auto" else (settings.date_order, False))
    messages = parse_export(raw_text, order)
    if not messages:
        raise ImportValidationError(
            "no_whatsapp_messages_found",
            "No WhatsApp messages recognised. Expected lines like '12/08/24, 9:15 am - Ramesh: text' (Android) "
            "or '[12/08/2024, 9:15:03 AM] Ramesh: text' (iOS).")

    warnings: list[str] = []
    if ambiguous:
        warnings.append("Date format is ambiguous (every date has day and month <= 12); day-first (DD/MM) was assumed.")
    stats: Counter = Counter()
    event_stats: Counter = Counter()
    llm = {"enabled": llm_assist.is_configured(settings), "used": False, "calls": 0, "failures": 0, "events": 0}
    affected_dates: set[str] = set()

    with transaction(conn):
        repo.ensure_project(conn, project_id, load_template(settings))
        batch_id = repo.insert_batch(conn, project_id, source, filename)

        for m in messages:
            stats["parsed"] += 1
            if m.is_system_message:
                stats["system"] += 1
                continue
            if _MEDIA_RE.match(m.text.strip()):
                stats["media_or_deleted"] += 1
                continue
            occurred = m.timestamp or (datetime.combine(reference_date, time(0, 0)) if reference_date else None)
            if occurred is None:
                stats["no_timestamp"] += 1
            key = hashlib.sha1(f"{project_id}|{occurred.isoformat() if occurred else ''}|{m.sender}|{m.text}".encode("utf-8")).hexdigest()
            msg_id, created = repo.insert_message(conn, project_id, batch_id, key, occurred, m.sender, m.text)
            if not created:
                stats["already_imported"] += 1
                continue
            stats["processed"] += 1

            analysis = analyze_message(m.text, sender=m.sender, timestamp=occurred, source="whatsapp",
                                       reference_date=reference_date)
            for seg in analysis.segments:
                if seg.status == SegmentStatus.IGNORED:
                    continue
                candidates: list[tuple[ConstructionEvent, Optional[str]]] = []
                if seg.status == SegmentStatus.EXTRACTED and seg.event is not None:
                    candidates.append((seg.event, seg.note))
                else:                                                      # needs_attention: try the optional LLM
                    rescued: list[ConstructionEvent] = []
                    if llm["enabled"] and llm["calls"] < settings.llm_max_calls_per_import:
                        llm["calls"] += 1
                        try:
                            rescued = llm_assist.extract_with_llm(seg.text, settings=settings, sender=m.sender, timestamp=occurred,
                                                                  reference_date=reference_date, client=http_client)
                        except llm_assist.LLMUnavailable:
                            llm["failures"] += 1
                    if rescued:
                        llm["used"], llm["events"] = True, llm["events"] + len(rescued)
                        candidates += [(e, "Extracted with LLM assistance - please verify.") for e in rescued]
                    else:
                        unknown = ConstructionEvent(
                            timestamp=occurred, sender=m.sender, original_text=seg.text,
                            normalized_text=normalize(seg.text).normalized_text, event_type=EventType.UNKNOWN,
                            confidence=0.0, confidence_label=ConfidenceLabel.REJECTED, review_flags=["not_understood"])
                        candidates.append((unknown, seg.note))

                for event, note in candidates:
                    kind, other = classify_duplicate(conn, project_id, event, settings.dedup_window_minutes)
                    if kind == "possible_duplicate":
                        event.review_flags.append("possible_duplicate")
                    repo.insert_event(conn, project_id, msg_id, seg.index, event,
                                      review_status=event.confidence_label.value, is_duplicate=(kind == "duplicate"),
                                      duplicate_of=other if kind in ("duplicate", "possible_duplicate") else None, note=note)
                    if kind == "duplicate":
                        event_stats["duplicates_ignored"] += 1
                        continue
                    event_stats["created"] += 1
                    event_stats["possible_duplicates"] += kind == "possible_duplicate"
                    if event.event_type == EventType.UNKNOWN:
                        event_stats["not_understood"] += 1
                    else:
                        event_stats[event.confidence_label.value] += 1
                    if occurred:
                        affected_dates.add(occurred.date().isoformat())

        result, changes = recompute_milestones(conn, settings, project_id)
        reports = {d: build_daily_report(conn, settings, project_id, date.fromisoformat(d)) for d in sorted(affected_dates)}
        for d, rep in reports.items():
            repo.save_daily_report(conn, project_id, d, rep.model_dump_json(), rep.generated_at)
        state = project_state(conn, project_id)
        summary = {"messages": dict(stats), "events": dict(event_stats), "llm": llm, "dates_affected": sorted(reports)}
        repo.finish_batch(conn, batch_id, summary)

    if stats["no_timestamp"]:
        warnings.append(f"{stats['no_timestamp']} message(s) had no usable date; pass reference_date to place them on a day.")
    if llm["enabled"] and llm["failures"]:
        warnings.append(f"LLM unavailable for {llm['failures']} line(s); rules-only result kept for those.")
    latest = reports[max(reports)] if reports else None
    return {
        "project_id": project_id, "batch_id": batch_id, "source": source, "filename": filename,
        "date_order": order, "date_order_ambiguous": ambiguous,
        "messages": {k: stats.get(k, 0) for k in ("parsed", "system", "media_or_deleted", "already_imported", "processed", "no_timestamp")},
        "events": {k: event_stats.get(k, 0) for k in ("created", "accepted", "needs_review", "not_understood", "duplicates_ignored", "possible_duplicates")},
        "llm": llm | {"mode": "rules+llm" if llm["used"] else "rules"},
        "warnings": warnings, "dates_affected": sorted(reports),
        "latest_report": latest, "milestone_changes": changes, "project_state": state,
    }
