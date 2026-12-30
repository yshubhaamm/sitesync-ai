"""
End-to-end tests through the real HTTP API and a real SQLite file.
Every chat carries explicit dates, so nothing depends on today's date.
Covers the 10 required verification scenarios.
"""
import json

import pytest

from tests.conftest import chat

PROJECT = "site-a"
EXPORT_HEADER = "12/08/24, 9:00 am - Messages and calls are end-to-end encrypted. No one outside of this chat can read them."

# --- realistic chats ---------------------------------------------------------------------------
DAY1 = chat(
    EXPORT_HEADER,
    ("12/08/24, 9:15 am", "Ramesh Kumar", "ground floor brickwork shuru ho gaya"),
    ("12/08/24, 9:40 am", "Suresh Contractor", "cement kal ayega"),
    ("12/08/24, 10:05 am", "Site Supervisor", "22 labour aaye"),
    ("12/08/24, 4:30 pm", "Ramesh Kumar", "Waterproofing 50% complete hai"),
)
PARAGRAPH = chat(
    ("13/08/24, 6:45 pm", "Ramesh Kumar",
     "Aaj ka update:\n1. plastering shuru ho gaya\n2. 18 labour aaye\n3. 50 bags cement aa gaya\n"
     "4. baarish ki wajah se slab ka kaam ruk gaya\n5. crack in the first floor wall"),
)


def import_text(client, text, project=PROJECT, **extra):
    r = client.post("/api/v1/whatsapp/import", json={"project_id": project, "chat_text": text, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def report(client, date, project=PROJECT):
    r = client.get("/api/v1/reports/daily", params={"project_id": project, "date": date})
    assert r.status_code == 200, r.text
    return r.json()


def milestone(state, mid):
    return next(m for m in state["milestones"] if m["milestone_id"] == mid)


# 1 ---------------------------------------------------------------------------------------------
def test_scenario1_export_file_with_work_material_and_labour(make_client):
    c = make_client()
    r = c.post("/api/v1/whatsapp/import-file", data={"project_id": PROJECT},
               files={"file": ("WhatsApp Chat with Site A.txt", DAY1.encode("utf-8"), "text/plain")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "file" and body["filename"] == "WhatsApp Chat with Site A.txt"
    assert body["messages"]["system"] == 1 and body["messages"]["processed"] == 4
    assert body["events"]["accepted"] == 4 and body["events"]["needs_review"] == 0 and body["llm"]["mode"] == "rules"
    rep = report(c, "2024-08-12")
    assert "ground floor brickwork" in rep["work_started"][0]["description"]
    assert "13 Aug" in rep["material_expected"][0]["description"] and "cement" in rep["material_expected"][0]["description"]
    assert rep["labour"]["latest_workers"] == 22 and rep["labour"]["max_workers"] == 22
    state = body["project_state"]
    assert milestone(state, "brickwork")["status"] == "in_progress"
    assert milestone(state, "waterproofing")["progress_percent"] == 50.0
    assert state["overall_progress_percent"] == pytest.approx(50 / 11, abs=0.01)


# 2 ---------------------------------------------------------------------------------------------
def test_scenario2_pasted_chat_with_several_updates_in_one_message(make_client):
    c = make_client()
    body = import_text(c, PARAGRAPH)
    assert body["events"]["accepted"] == 5                      # the paragraph's 5 facts, none discarded
    rep = report(c, "2024-08-13")
    assert "plastering" in rep["work_started"][0]["description"]
    assert rep["labour"]["latest_workers"] == 18
    assert "50 bag cement" in rep["material_received"][0]["description"]
    issues = " | ".join(i["description"] for i in rep["site_issues"])
    assert "slab" in issues and "rain" in issues and "crack" in issues.lower()
    assert milestone(body["project_state"], "structure")["status"] == "delayed"   # explicit delay evidence for slab work


def test_pasted_text_and_uploaded_file_use_the_same_pipeline(make_client):
    c = make_client()
    a = import_text(c, DAY1, project="via-paste")
    b = c.post("/api/v1/whatsapp/import-file", data={"project_id": "via-file"},
               files={"file": ("chat.txt", DAY1.encode(), "text/plain")}).json()
    assert a["events"] == b["events"] and a["messages"] == b["messages"]
    strip = lambda s: [{k: m[k] for k in ("milestone_id", "status", "progress_percent")} for m in s["milestones"]]   # noqa: E731
    assert strip(a["project_state"]) == strip(b["project_state"])
    ra, rb = report(c, "2024-08-12", "via-paste"), report(c, "2024-08-12", "via-file")
    for section in ("work_started", "material_expected", "work_in_progress"):
        assert [i.get("description", i.get("name")) for i in ra[section]] == [i.get("description", i.get("name")) for i in rb[section]]


# 3 ---------------------------------------------------------------------------------------------
def test_scenario3_duplicates_versus_separate_deliveries(make_client):
    c = make_client()
    body = import_text(c, chat(
        ("14/08/24, 10:00 am", "Ramesh Kumar", "50 bags cement aa gaya"),
        ("14/08/24, 10:03 am", "Ramesh Kumar", "50 bags cement aa gaya"),          # same sender, same text, 3 min -> duplicate
        ("14/08/24, 10:05 am", "Suresh Contractor", "50 bags cement aa gaya"),      # other sender -> possible duplicate (kept)
        ("14/08/24, 3:30 pm", "Ramesh Kumar", "50 bags cement aa gaya"),            # hours later -> a real second delivery
        ("14/08/24, 3:32 pm", "Ramesh Kumar", "20 bags cement aa gaya"),            # different quantity -> separate
    ))
    assert body["events"]["duplicates_ignored"] == 1 and body["events"]["possible_duplicates"] == 1
    rep = report(c, "2024-08-14")
    assert rep["duplicates_ignored"] == 1
    assert [i["time"] for i in rep["material_received"]] == ["10:00", "10:05", "15:30", "15:32"]
    assert sum("also reported" in (v["reason"] or "") for v in rep["needs_review"]) == 1


# 4 ---------------------------------------------------------------------------------------------
def test_scenario4_cement_received_versus_not_received(make_client):
    c = make_client()
    import_text(c, chat(("15/08/24, 9:00 am", "Ramesh Kumar", "cement aa gaya 50 bags"),
                        ("15/08/24, 9:30 am", "Suresh Contractor", "sand abhi tak nahi aaya"),
                        ("15/08/24, 9:45 am", "Suresh Contractor", "cement aaya nahi")))
    rep = report(c, "2024-08-15")
    assert [i["description"] for i in rep["material_received"]] == ["Material received — 50 bag cement"]
    delays = [i["description"] for i in rep["material_delays"]]
    assert delays == ["Material NOT received — sand", "Material NOT received — cement"]


# 5 ---------------------------------------------------------------------------------------------
def test_scenario5_future_work_versus_work_already_started(make_client):
    c = make_client()
    first = import_text(c, chat(("12/08/24, 6:00 pm", "Ramesh Kumar", "Kal brickwork start hoga")))
    assert milestone(first["project_state"], "brickwork")["status"] == "not_started"
    assert first["project_state"]["overall_progress_percent"] == 0
    rep = report(c, "2024-08-12")
    assert rep["work_started"] == [] and "brickwork" in rep["work_planned"][0]["description"] and "13 Aug" in rep["work_planned"][0]["description"]
    second = import_text(c, chat(("13/08/24, 9:00 am", "Ramesh Kumar", "brickwork start ho gaya")))
    assert milestone(second["project_state"], "brickwork")["status"] == "in_progress"
    assert second["milestone_changes"][0]["old_status"] == "not_started" and second["milestone_changes"][0]["new_status"] == "in_progress"


# 6 ---------------------------------------------------------------------------------------------
def test_scenario6_partial_completion_is_not_full_completion(make_client):
    c = make_client()
    s = import_text(c, chat(("12/08/24, 5:00 pm", "Ramesh Kumar", "Waterproofing 50% complete hai")))["project_state"]
    wp = milestone(s, "waterproofing")
    assert wp["status"] == "in_progress" and wp["progress_percent"] == 50.0 and wp["completed_at"] is None
    assert report(c, "2024-08-12")["work_in_progress"][0]["progress_percent"] == 50.0
    s = import_text(c, chat(("14/08/24, 5:00 pm", "Ramesh Kumar", "waterproofing complete ho gaya")))["project_state"]
    assert milestone(s, "waterproofing")["status"] == "completed" and milestone(s, "waterproofing")["progress_percent"] == 100.0


# 7 ---------------------------------------------------------------------------------------------
def test_scenario7_multiple_updates_to_one_milestone_keep_history_across_imports(make_client):
    c = make_client()
    import_text(c, chat(("12/08/24, 9:00 am", "Ramesh Kumar", "brickwork shuru ho gaya"),
                        ("13/08/24, 9:00 am", "Ramesh Kumar", "brickwork 40% complete")))
    import_text(c, chat(("14/08/24, 9:00 am", "Ramesh Kumar", "brickwork delayed due to rain")))
    last = import_text(c, chat(("16/08/24, 9:00 am", "Ramesh Kumar", "brickwork 70% complete"),
                               ("18/08/24, 9:00 am", "Ramesh Kumar", "brickwork complete ho gaya")))
    state = c.get(f"/api/v1/projects/{PROJECT}/state", params={"include_history": True}).json()
    assert milestone(state, "brickwork")["status"] == "completed"
    steps = [(h["old_status"], h["new_status"]) for h in state["history"] if h["milestone_id"] == "brickwork"]
    assert steps == [("not_started", "in_progress"), ("in_progress", "in_progress"), ("in_progress", "delayed"),
                     ("delayed", "in_progress"), ("in_progress", "completed")]
    assert state["events_total"] == 5                                   # nothing from earlier imports was lost
    assert [h["milestone_id"] for h in state["history"]] == ["brickwork"] * 5
    assert last["milestone_changes"][0]["new_status"] == "completed"


# 8 ---------------------------------------------------------------------------------------------
def test_scenario8_daily_report_from_imported_messages(make_client):
    c = make_client()
    import_text(c, DAY1)
    import_text(c, chat(("12/08/24, 6:00 pm", "Ramesh Kumar", "brickwork complete nahi hua"),
                        ("12/08/24, 6:05 pm", "Ramesh Kumar", "kaam ruk gaya"),
                        ("12/08/24, 6:10 pm", "Ramesh Kumar", "ok sir")))
    rep = report(c, "2024-08-12")
    for key in ("work_completed", "work_started", "work_in_progress", "material_received", "material_expected",
                "material_delays", "labour", "site_issues", "needs_review"):
        assert key in rep
    reasons = {v["text"]: v for v in rep["needs_review"]}
    assert reasons["brickwork complete nahi hua"]["kind"] == "not_understood" and "NOT" in reasons["brickwork complete nahi hua"]["reason"]
    assert reasons["kaam ruk gaya"]["kind"] == "low_confidence" and "activity_missing" in reasons["kaam ruk gaya"]["flags"]
    assert all(i["evidence"] for s in ("work_started", "material_expected") for i in rep[s])     # every line cites the chat
    md = c.get("/api/v1/reports/daily", params={"project_id": PROJECT, "date": "2024-08-12", "format": "markdown"})
    assert md.headers["content-type"].startswith("text/markdown")
    for heading in ("## Work completed", "## Work started", "## Work currently in progress", "## Material received",
                    "## Material expected", "## Material delays or shortages", "## Labour updates",
                    "## Important site issues", "## Messages requiring supervisor review"):
        assert heading in md.text
    assert "Extraction: rules" in md.text and "ok sir" not in md.text
    assert c.get("/api/v1/reports/daily", params={"project_id": PROJECT}).json()["report_date"] == "2024-08-12"   # default = latest date


def test_report_never_invents_content(make_client):
    c = make_client()
    import_text(c, chat(("12/08/24, 9:15 am", "Ramesh Kumar", "good morning sir")))
    rep = c.get("/api/v1/reports/daily", params={"project_id": PROJECT}, ).status_code
    assert rep == 404                                                      # no events -> nothing to report
    import_text(c, chat(("13/08/24, 9:15 am", "Ramesh Kumar", "22 labour aaye")))
    rep = report(c, "2024-08-13")
    assert rep["work_completed"] == rep["work_started"] == rep["material_received"] == rep["material_delays"] == []
    assert report(c, "2024-08-20")["counts"]["accepted_events"] == 0        # a day without chat updates is an empty report


# 9 ---------------------------------------------------------------------------------------------
def test_scenario9_sqlite_persistence_across_restart_and_idempotent_reimport(make_client):
    c1 = make_client("persist.db")
    first = import_text(c1, DAY1)
    state1 = c1.get(f"/api/v1/projects/{PROJECT}/state").json()
    rep1 = report(c1, "2024-08-12")

    c2 = make_client("persist.db")                                           # brand-new app instance, same database file
    assert c2.get(f"/api/v1/projects/{PROJECT}/state").json() == state1
    rep2 = report(c2, "2024-08-12")
    assert [i["description"] for i in rep2["work_started"]] == [i["description"] for i in rep1["work_started"]]
    again = import_text(c2, DAY1)                                            # same export imported a second time
    assert again["messages"]["already_imported"] == first["messages"]["processed"] and again["messages"]["processed"] == 0
    assert again["events"]["created"] == 0 and again["milestone_changes"] == []
    assert c2.get(f"/api/v1/projects/{PROJECT}/state").json()["events_total"] == state1["events_total"]


def test_overlapping_exports_only_add_the_new_messages(make_client):
    c = make_client()
    import_text(c, DAY1)
    later = DAY1 + "13/08/24, 8:00 am - Ramesh Kumar: 25 labour aaye\n"
    body = import_text(c, later)
    assert body["messages"]["already_imported"] == 4 and body["messages"]["processed"] == 1 and body["events"]["created"] == 1


# 10 --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,code", [("", "empty_input"), ("   \n\n ", "empty_input"),
                                       ("hello this is not a whatsapp export", "no_whatsapp_messages_found"),
                                       ("random line\nanother line", "no_whatsapp_messages_found")])
def test_scenario10_empty_or_invalid_pasted_input(make_client, text, code):
    c = make_client()
    r = c.post("/api/v1/whatsapp/import", json={"project_id": PROJECT, "chat_text": text})
    assert r.status_code == 422 and r.json()["detail"]["code"] == code
    assert c.get(f"/api/v1/projects/{PROJECT}/state").status_code == 404      # a failed import creates nothing


def test_scenario10_invalid_files_and_ids(make_client):
    c = make_client(max_upload_bytes=200)
    post = lambda name, data, pid=PROJECT: c.post("/api/v1/whatsapp/import-file", data={"project_id": pid},   # noqa: E731
                                                  files={"file": (name, data, "text/plain")})
    assert post("chat.pdf", b"x").json()["detail"]["code"] == "unsupported_file_type"
    assert post("chat.txt", b"").json()["detail"]["code"] == "empty_input"
    assert post("chat.txt", b"\xff\xfe\x00bad").json()["detail"]["code"] == "invalid_encoding"
    assert post("chat.txt", b"x" * 500).status_code == 413
    assert post("chat.txt", DAY1.encode()[:150], pid="bad id!").json()["detail"]["code"] == "invalid_project_id"
    assert c.post("/api/v1/whatsapp/import", json={"project_id": PROJECT}).status_code == 422          # missing chat_text
    assert c.get("/api/v1/reports/daily", params={"project_id": "nope"}).status_code == 404
    assert c.get("/api/v1/projects/nope/state").status_code == 404
    assert c.post("/api/v1/projects/nope/milestones/recompute").status_code == 404
    import_text(make_client(), DAY1)                                                                      # (sanity: valid input still works)


def test_a_failed_import_rolls_back_completely(make_client, monkeypatch):
    c = make_client()
    import_text(c, DAY1)
    before = c.get(f"/api/v1/projects/{PROJECT}/state").json()
    from app.services import import_service
    monkeypatch.setattr(import_service, "recompute_milestones", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        c.post("/api/v1/whatsapp/import", json={"project_id": PROJECT, "chat_text": PARAGRAPH})
    monkeypatch.undo()
    assert c.get(f"/api/v1/projects/{PROJECT}/state").json() == before        # half-saved data would show up here


# date handling -----------------------------------------------------------------------------------
def test_date_order_is_detected_and_ambiguity_is_reported(make_client):
    c = make_client()
    mdy = import_text(c, "08/25/24, 9:15 AM - Mike: brickwork shuru ho gaya\n08/26/24, 9:15 AM - Mike: 20 labour aaye\n", project="us")
    assert mdy["date_order"] == "mdy" and mdy["dates_affected"] == ["2024-08-25", "2024-08-26"] and not mdy["date_order_ambiguous"]
    amb = import_text(c, "08/12/24, 9:15 AM - Ramesh: brickwork shuru ho gaya\n", project="amb")
    assert amb["date_order"] == "dmy" and amb["date_order_ambiguous"] and any("ambiguous" in w for w in amb["warnings"])
    assert amb["dates_affected"] == ["2024-12-08"]


def test_lines_without_a_date_use_the_reference_date(make_client):
    c = make_client()
    body = c.post("/api/v1/whatsapp/import", json={"project_id": PROJECT, "chat_text": "12/08/24, 9:15 am - A: 22 labour aaye\n"}).json()
    assert body["dates_affected"] == ["2024-08-12"]


# recompute + health ---------------------------------------------------------------------------------
def test_recompute_rebuilds_state_from_stored_events(make_client):
    c = make_client("re.db")
    import_text(c, chat(("12/08/24, 9:00 am", "Ramesh Kumar", "brickwork shuru ho gaya")))
    assert c.post(f"/api/v1/projects/{PROJECT}/milestones/recompute").json()["milestone_changes"] == []      # idempotent
    c2 = make_client("re.db", started_milestone_percent=25.0)                                            # a changed rule
    out = c2.post(f"/api/v1/projects/{PROJECT}/milestones/recompute").json()
    assert out["milestone_changes"][0]["new_progress"] == 25.0 and milestone(out["project_state"], "brickwork")["progress_percent"] == 25.0


def test_health_reports_database_and_llm_status(make_client):
    h = make_client().get("/health").json()
    assert h["status"] == "ok" and h["database"]["ok"] and h["database"]["schema_version"] == 1
    assert h["llm"] == {"enabled": False, "configured": False, "note": h["llm"]["note"]}


def test_media_and_deleted_messages_are_skipped_even_with_invisible_marks(make_client):
    c = make_client()
    body = import_text(c, "12/08/24, 9:00 am - Ramesh: \u200e<Media omitted>\n12/08/24, 9:01 am - Ramesh: This message was deleted\n"
                          "12/08/24, 9:02 am - Ramesh: IMG-20240812-WA0003.jpg (file attached)\n12/08/24, 9:03 am - Ramesh: 22 labour aaye\n")
    assert body["messages"]["media_or_deleted"] == 3 and body["events"]["accepted"] == 1


def test_realistic_two_day_chat_end_to_end(make_client):
    """The shipped sample chat: duplicates, paragraph, negation, future work, generic delay, media, ids."""
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "sample_data" / "sample_chat_site_a.txt").read_text(encoding="utf-8")
    c = make_client()
    body = import_text(c, text)
    assert body["messages"]["media_or_deleted"] == 1 and body["events"]["duplicates_ignored"] == 1
    assert body["events"]["accepted"] == 13 and body["events"]["needs_review"] == 1 and body["events"]["not_understood"] == 1
    st = body["project_state"]
    assert milestone(st, "brickwork")["status"] == "in_progress"            # ground-floor completion + a future plan, nothing more
    assert milestone(st, "waterproofing")["progress_percent"] == 50.0
    assert milestone(st, "structure")["status"] == "delayed"
    assert st["messages_not_understood"] == 1 and st["general_delay_events"] == 1
