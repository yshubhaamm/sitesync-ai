"""
Daily site report - built ONLY from stored, extracted events.

  * facts (completed / started / material / labour / issues) come from `accepted` events only
  * uncertain events and text that was not understood go to "Messages requiring supervisor review"
  * nothing is inferred: no quantity, activity or progress that is not in the chat evidence
  * duplicates are excluded (and counted)
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Optional

from app.config import Settings
from app.db import repositories as repo
from app.models.events import EventType
from app.models.report import DailyReport, InProgressItem, LabourSummary, ReportItem, ReviewItem
from app.services.message_analyzer import describe_event
from app.services.milestone_engine import find_milestone, fold_events

_BY_TYPE = {
    EventType.WORK_COMPLETED: "work_completed", EventType.WORK_STARTED: "work_started",
    EventType.WORK_PLANNED: "work_planned", EventType.MATERIAL_RECEIVED: "material_received",
    EventType.MATERIAL_EXPECTED: "material_expected", EventType.MATERIAL_DELAYED: "material_delays",
    EventType.MATERIAL_REQUEST: "material_requested", EventType.SITE_ISSUE: "site_issues",
    EventType.WORK_DELAYED: "site_issues",
}


def _hhmm(row: dict) -> Optional[str]:
    return row["occurred_at"][11:16] if row["occurred_at"] and len(row["occurred_at"]) >= 16 else None


def build_daily_report(conn, settings: Settings, project_id: str, day: date) -> DailyReport:
    start, end = f"{day.isoformat()}T00:00:00", f"{day.isoformat()}T23:59:59.999999"
    day_rows = repo.fetch_events(conn, project_id, start=start, end=end)
    defs = repo.load_milestones(conn, project_id)

    # cumulative milestone picture as of the end of this day
    upto = [repo.row_to_event(r) for r in repo.fetch_events(conn, project_id, end=end) if r["event_type"] != "UNKNOWN"]
    fold = fold_events(upto, defs, settings, as_of=datetime.combine(day, time.max))
    transition_by_event = {t["event_id"]: t for t in fold.transitions}
    names = {m["milestone_id"]: m["name"] for m in defs}
    lookup_defs = [dict(m, order=m["ord"]) for m in defs]

    sections: dict[str, list[ReportItem]] = {k: [] for k in set(_BY_TYPE.values())}
    labour_items: list[ReportItem] = []
    review: list[ReviewItem] = []
    llm_events = 0

    for row in day_rows:
        ev = repo.row_to_event(row)
        status = row["review_status"]
        if row["extraction_method"] == "llm":
            llm_events += 1
        if row["event_type"] == "UNKNOWN":
            review.append(ReviewItem(kind="not_understood", text=row["original_text"], sender=row["sender"],
                                     time=_hhmm(row), reason=row["note"], flags=ev.review_flags))
            continue
        if status != "accepted":
            review.append(ReviewItem(kind="low_confidence", text=row["original_text"], sender=row["sender"],
                                     time=_hhmm(row), reason=row["note"] or "Confidence below the accept threshold.",
                                     proposed=describe_event(ev), flags=ev.review_flags))
            continue
        if "possible_duplicate" in ev.review_flags:
            review.append(ReviewItem(kind="low_confidence", text=row["original_text"], sender=row["sender"], time=_hhmm(row),
                                     reason="Same update was also reported by someone else shortly before.",
                                     proposed=describe_event(ev), flags=ev.review_flags))
        desc = describe_event(ev)
        item = ReportItem(event_id=row["id"], description=desc + (" [LLM-assisted]" if row["extraction_method"] == "llm" else ""),
                          sender=row["sender"], time=_hhmm(row), confidence=row["confidence"], evidence=row["original_text"],
                          extraction_method=row["extraction_method"])
        if ev.activity:
            hit = find_milestone(ev.activity, lookup_defs)
            if hit:
                item.milestone = hit[0]["name"]
                t = transition_by_event.get(row["id"])
                if t and t["old_status"] != t["new_status"]:
                    item.milestone_effect = f"{names[t['milestone_id']]}: {t['old_status']} -> {t['new_status']}"
        if ev.event_type == EventType.LABOR_UPDATE:
            labour_items.append(item)
        elif ev.event_type == EventType.WORK_PROGRESS:
            pass                                    # shown through "work in progress" with its reported percentage
        elif ev.event_type in _BY_TYPE:
            sections[_BY_TYPE[ev.event_type]].append(item)

    in_progress = [
        InProgressItem(milestone_id=s["milestone_id"], name=s["name"], progress_percent=s["progress_percent"],
                       progress_basis="reported" if s["progress_percent"] > 0 else "not_reported", notes=s["notes"][-3:])
        for s in fold.states if s["status"] == "in_progress"
    ]
    counts_workers = [i for i in labour_items]
    workers = [repo.row_to_event(r).worker_count for r in day_rows
               if r["event_type"] == "LABOR_UPDATE" and r["review_status"] == "accepted" and r["worker_count"] is not None]
    labour = LabourSummary(reports=len(counts_workers), max_workers=max(workers) if workers else None,
                           latest_workers=workers[-1] if workers else None, items=labour_items)

    report = DailyReport(
        project_id=project_id, report_date=day.isoformat(), generated_at=datetime.now().isoformat(timespec="seconds"),
        overall_progress_percent=fold.overall_progress_percent,
        counts={"accepted_events": sum(1 for r in day_rows if r["review_status"] == "accepted" and r["event_type"] != "UNKNOWN"),
                "needs_review": len(review), "messages": len({r["message_id"] for r in day_rows})},
        work_in_progress=in_progress, labour=labour, needs_review=review,
        duplicates_ignored=repo.count_duplicates(conn, project_id, start, end),
        extraction_method="rules+llm" if llm_events else "rules",
        **{k: v for k, v in sections.items()},
    )
    report.markdown = render_markdown(report, project_id)
    return report


def _bullets(items, fmt) -> list[str]:
    return [fmt(i) for i in items] or ["- None reported."]


def render_markdown(r: DailyReport, project_name: str) -> str:
    def work(i: ReportItem) -> str:
        extra = f" — _{i.milestone_effect}_" if i.milestone_effect else ""
        who = f" ({i.sender}{', ' + i.time if i.time else ''})" if i.sender else ""
        return f"- {i.description}{extra}{who}\n  - Evidence: “{i.evidence}”"

    L = [f"# Daily Site Report — {project_name} — {r.report_date}", "",
         f"**Overall project progress (as of this date): {r.overall_progress_percent:g}%**  ", ""]
    for title, items in (("Work completed", r.work_completed), ("Work started", r.work_started)):
        L += [f"## {title}", *_bullets(items, work), ""]
    L += ["## Work currently in progress"]
    L += _bullets(r.work_in_progress, lambda m: f"- {m.name}: " + (f"{m.progress_percent:g}% (reported)" if m.progress_basis == "reported" else "started, no percentage reported")
                  + (f" — {m.notes[-1]}" if m.notes else ""))
    L += ["", "## Planned / upcoming work", *_bullets(r.work_planned, work), ""]
    for title, items in (("Material received", r.material_received), ("Material expected", r.material_expected),
                         ("Material delays or shortages", r.material_delays), ("Material requested", r.material_requested)):
        L += [f"## {title}", *_bullets(items, work), ""]
    L += ["## Labour updates"]
    if r.labour.items:
        L += [f"- {r.labour.reports} report(s); latest: {r.labour.latest_workers} workers; highest: {r.labour.max_workers}"]
        L += [f"  - {i.description} ({i.sender}{', ' + i.time if i.time else ''})" for i in r.labour.items]
    else:
        L += ["- None reported."]
    L += ["", "## Important site issues", *_bullets(r.site_issues, work), "", "## Messages requiring supervisor review"]
    L += _bullets(r.needs_review, lambda v: (f"- “{v.text}” ({v.sender or 'unknown'}{', ' + v.time if v.time else ''}) — "
                                             + (f"possibly: {v.proposed}. " if v.proposed else "") + (v.reason or "")))
    L += ["", "---",
          f"_Based only on {r.counts.get('accepted_events', 0)} accepted event(s) extracted from chat messages "
          f"({r.counts.get('needs_review', 0)} item(s) need review; {r.duplicates_ignored} duplicate(s) ignored). "
          f"Extraction: {r.extraction_method}. Nothing was inferred beyond the chat text._"]
    return "\n".join(L).strip() + "\n"
