# SiteSync AI — Backend (standalone AI service)

WhatsApp site chats (exported `.txt` or pasted) → construction events → milestone progress → daily site report.
Python · FastAPI · SQLite · Pydantic. Rules first; an optional LLM can help with lines the rules cannot read.

**What this is not:** it is not a WhatsApp Business API integration (input is an *exported or pasted* chat),
there is no voice transcription (deferred), and no Flutter / Spring Boot integration in this phase.

## 1. Two workflows

**A. Chat → daily report.** `import` → validate → parse (date, time, sender) → normalise English/Hinglish →
extract events (a paragraph yields every fact) → confidence routing (`accepted` / `needs_review` / `rejected`) →
duplicate detection → **SQLite** → **daily report**. The report lists work completed / started / in progress,
material received / expected / delayed, labour, site issues and messages needing supervisor review —
from extracted evidence only (every line quotes the chat text it came from).

**B. Events → milestones.** After every import the events are folded, in time order, into milestone state
(`not_started`, `in_progress`, `completed`, `delayed`) with a history of every change, and overall progress is recomputed.

Both `import` endpoints call the same function (`app/services/import_service.py`).

## 2. Windows setup (PowerShell)

> Tested on Linux with Python 3.12 only. **Not yet run on Windows** — the commands below are the standard equivalents.

```powershell
cd C:\path\to\sitesync-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked:  Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env             # optional; defaults work without it
uvicorn app.main:app --reload --port 8000
```
Open <http://127.0.0.1:8000/docs> (Swagger UI). Run the tests: `pytest tests/ -q`

Try the sample chat:
```powershell
curl.exe -X POST "http://127.0.0.1:8000/api/v1/whatsapp/import-file" -F "project_id=site-a" -F "file=@sample_data\sample_chat_site_a.txt"
curl.exe "http://127.0.0.1:8000/api/v1/reports/daily?project_id=site-a&date=2024-08-13&format=markdown"
curl.exe "http://127.0.0.1:8000/api/v1/projects/site-a/state"

# pasted text (PowerShell builds the JSON for you):
$chat = Get-Content .\sample_data\sample_chat_site_a.txt -Raw -Encoding UTF8
$body = @{ project_id = "site-b"; chat_text = $chat } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/whatsapp/import -ContentType "application/json; charset=utf-8" -Body $body
```

## 3. SQLite database

* The file `data/sitesync.db` (path: `SITESYNC_DB_PATH`) and all tables are **created automatically at startup** (`init_db`, schema version stored in `PRAGMA user_version`).
  Manual initialisation: `python -c "from app.db.database import init_db; print(init_db('data/sitesync.db'))"`
* Reset everything: stop the server and delete `data\sitesync.db*`.
* Tables: `projects`, `import_batches`, `messages` (unique key per message → re-imports are idempotent), `events` (append-only; includes
  duplicates, review items and not-understood text), `milestones` (current state), `milestone_history`, `daily_reports`.
* Quick look: `python -c "import sqlite3;c=sqlite3.connect('data/sitesync.db');print(c.execute('select event_type,review_status,count(*) from events group by 1,2').fetchall())"`

## 4. API (6 endpoints)

| Method & path | Purpose |
|---|---|
| `GET /health` | service + database + LLM status |
| `POST /api/v1/whatsapp/import` | JSON `{project_id, chat_text, reference_date?}` — pasted chat |
| `POST /api/v1/whatsapp/import-file` | multipart `project_id`, `file` (`.txt`), `reference_date?` — exported chat |
| `GET /api/v1/reports/daily?project_id=&date=&format=` | daily report; `date` defaults to the latest day with updates; `format=json` (default) or `markdown` |
| `GET /api/v1/projects/{project_id}/state?include_history=` | milestone states + overall progress (+ full change history) |
| `POST /api/v1/projects/{project_id}/milestones/recompute` | rebuild milestone state/history from stored events (e.g. after changing settings) |

A project is created automatically on its first import (`project_id`: 1–64 letters, digits, `-`, `_`).

### Import — request / response (real output, trimmed)
```json
{"project_id": "site-a", "chat_text": "12/08/24, 9:15 am - Ramesh Kumar: ground floor brickwork shuru ho gaya\n12/08/24, 9:40 am - Suresh Contractor: cement kal ayega\n12/08/24, 10:05 am - Site Supervisor: 22 labour aaye\n12/08/24, 4:30 pm - Ramesh Kumar: Waterproofing 50% complete hai\n"}
```
```json
{
  "project_id": "site-a",
  "batch_id": 1,
  "source": "paste",
  "date_order": "dmy",
  "date_order_ambiguous": true,
  "messages": {
    "parsed": 4,
    "system": 0,
    "media_or_deleted": 0,
    "already_imported": 0,
    "processed": 4,
    "no_timestamp": 0
  },
  "events": {
    "created": 4,
    "accepted": 4,
    "needs_review": 0,
    "not_understood": 0,
    "duplicates_ignored": 0,
    "possible_duplicates": 0
  },
  "llm": {
    "enabled": false,
    "used": false,
    "calls": 0,
    "failures": 0,
    "events": 0,
    "mode": "rules"
  },
  "warnings": [
    "Date format is ambiguous (every date has day and month <= 12); day-first (DD/MM) was assumed."
  ],
  "dates_affected": [
    "2024-08-12"
  ],
  "milestone_changes": [
    {
      "milestone_id": "brickwork",
      "name": "Brickwork",
      "old_status": "not_started",
      "new_status": "in_progress",
      "old_progress": 0.0,
      "new_progress": 0.0
    },
    {
      "milestone_id": "waterproofing",
      "name": "Waterproofing",
      "old_status": "not_started",
      "new_status": "in_progress",
      "old_progress": 0.0,
      "new_progress": 50.0
    }
  ],
  "latest_report": "{ ...DailyReport, see GET /api/v1/reports/daily... }",
  "project_state": "{ ...ProjectState, see GET /api/v1/projects/{id}/state... }"
}
```
The response also contains `latest_report` (the report below) and the full `project_state`.

### Daily report (`GET /api/v1/reports/daily?project_id=site-a&date=2024-08-12`, trimmed)
```json
{
  "project_id": "site-a",
  "report_date": "2024-08-12",
  "overall_progress_percent": 4.55,
  "counts": {
    "accepted_events": 4,
    "needs_review": 0,
    "messages": 4
  },
  "work_started": [
    {
      "description": "Work started — ground floor brickwork",
      "sender": "Ramesh Kumar",
      "time": "09:15",
      "confidence": 0.85,
      "evidence": "ground floor brickwork shuru ho gaya",
      "milestone": "Brickwork",
      "milestone_effect": "Brickwork: not_started -> in_progress"
    }
  ],
  "work_in_progress": [
    {
      "milestone_id": "brickwork",
      "name": "Brickwork",
      "progress_percent": 0.0,
      "progress_basis": "not_reported",
      "notes": []
    },
    {
      "milestone_id": "waterproofing",
      "name": "Waterproofing",
      "progress_percent": 50.0,
      "progress_basis": "reported",
      "notes": []
    }
  ],
  "material_expected": [
    {
      "description": "Material expected — cement (13 Aug)",
      "sender": "Suresh Contractor",
      "time": "09:40",
      "evidence": "cement kal ayega"
    }
  ],
  "labour": {
    "reports": 1,
    "max_workers": 22,
    "latest_workers": 22
  },
  "needs_review": [],
  "duplicates_ignored": 0,
  "extraction_method": "rules",
  "(other sections)": "work_completed, work_planned, material_received, material_delays, material_requested, site_issues, markdown"
}
```
`format=markdown` returns the same report as readable Markdown (sections: Work completed · Work started · Work currently in progress ·
Planned/upcoming · Material received · Material expected · Material delays or shortages · Material requested · Labour updates ·
Important site issues · Messages requiring supervisor review).

### Project state (`GET /api/v1/projects/site-a/state`, trimmed)
```json
{
  "project_id": "site-a",
  "overall_progress_percent": 4.55,
  "summary": {
    "total": 11,
    "completed": 0,
    "in_progress": 2,
    "delayed": 0,
    "not_started": 9
  },
  "events_pending_review": 0,
  "messages_not_understood": 0,
  "milestones": [
    {
      "milestone_id": "brickwork",
      "name": "Brickwork",
      "status": "in_progress",
      "progress_percent": 0.0,
      "started_at": "2024-08-12T09:15:00",
      "completed_at": null,
      "scopes_completed": [],
      "notes": [],
      "last_event_id": "e73e2b63-38c6-40fc-ad33-55a8ec8286be"
    },
    {
      "milestone_id": "waterproofing",
      "name": "Waterproofing",
      "status": "in_progress",
      "progress_percent": 50.0,
      "started_at": "2024-08-12T16:30:00",
      "completed_at": null,
      "scopes_completed": [],
      "notes": [],
      "last_event_id": "7d26d692-defb-4822-8c9e-d3795965cafd"
    },
    "... 9 more milestones, status not_started ..."
  ]
}
```

### Errors
All errors are `{"detail": {"code": "...", "message": "..."}}`:

| HTTP | code | when |
|---|---|---|
| 422 | `empty_input` | empty / whitespace text or file |
| 422 | `no_whatsapp_messages_found` | text has no recognisable WhatsApp lines |
| 422 | `invalid_project_id` / `unsupported_file_type` / `invalid_encoding` | bad id / not `.txt` / not UTF-8 |
| 413 | `input_too_large` / `file_too_large` | over `SITESYNC_MAX_TEXT_CHARS` / `SITESYNC_MAX_UPLOAD_BYTES` |
| 404 | `project_not_found` / `no_events` | unknown project / report requested before any dated event |

Example: `{
  "detail": {
    "code": "no_whatsapp_messages_found",
    "message": "No WhatsApp messages recognised. Expected lines like '12/08/24, 9:15 am - Ramesh: text' (Android) or '[12/08/2024, 9:15:03 AM] Ramesh: text' (iOS)."
  }
}`

A failed import changes nothing (single transaction).

## 5. How the rules behave

* **Dates.** The message timestamp is the reference. Day-first vs month-first is detected from the chat (`25/08` vs `08/25`); if it cannot be known,
  day-first is assumed and the response says so (`date_order_ambiguous`). `kal`/`parso` are resolved **only** when the tense is clear
  (`kal cement ayega` → tomorrow, `kal cement aaya` → yesterday); otherwise the date stays empty and the event is flagged `ambiguous_date`.
  Relative dates never use the server clock.
* **Negation.** `cement abhi tak nahi aaya`, `cement aaya nahi`, `cement nahi mila` → *Material NOT received* (a delay), never a delivery.
  `brickwork complete nahi hua` is not turned into any event; it appears under "needs supervisor review" with the reason.
* **Future work.** `Kal brickwork start hoga`, `plastering complete ho jayega` → *Work planned*. A planned activity never changes milestone status or progress.
* **Partial completion.** `Waterproofing 50% complete hai` → progress 50 (milestone `in_progress`, 50%). Only an explicit 100% or a completion message completes it.
* **Several updates in one message.** Lines, numbered items, sentences and clauses (`aur`, `,`) are split; each fact becomes its own event.
  A shared-verb list (`cement 50 bags, sand 20 bags chahiye`) gives one event per item, flagged for review. Questions (`cement aaya?`) are never facts.
  Text that looks like construction information but cannot be read (negation, Devanagari, typo) is stored as `UNKNOWN` and shown for review — never silently dropped.
* **Duplicates.** Same sender + same text within `SITESYNC_DEDUP_WINDOW_MINUTES` (default 10) → stored, flagged `is_duplicate`, excluded from reports/progress and counted.
  Same text from a *different* sender in that window → kept and flagged `possible_duplicate` for review. A delivery repeated hours later, or with a different quantity, is a separate event.
  Re-importing the same export adds nothing (unique message key).
* **Confidence** (`app/services/confidence.py`, an application heuristic — not a calibrated probability): start 0.50, +0.25 subject present, +0.10 clear status keyword,
  small bonuses for quantity / explicit % / resolved date / reason, penalties for ambiguous date, inferred verb, partial capture, missing worker count.
  `>= 0.80` accepted · `0.60–0.79` needs_review · `< 0.60` rejected. Reports use **accepted** events as facts; milestones use accepted events
  (`SITESYNC_MILESTONES_INCLUDE_NEEDS_REVIEW=true` changes that).

### Milestone rules (`app/services/milestone_engine.py`)
* 11 default milestones (Excavation & Foundation, Structure, Brickwork, Roofing, Plastering, Waterproofing, Electrical, Plumbing, Flooring, Tiling, Painting). Replace them with a JSON file via `SITESYNC_MILESTONES_FILE` (same shape as `DEFAULT_MILESTONES`).
* Started → `in_progress` (progress `SITESYNC_STARTED_MILESTONE_PERCENT`, default **0** — progress is not invented). A reported percentage sets the progress.
* `completed` only on a completion of the milestone's completion activity for the whole scope. `ground floor brickwork complete` completes that floor only → milestone stays `in_progress`.
  Finishing a *supporting* activity (e.g. shuttering) never completes the Structure milestone.
* `delayed` only from an explicit delay message naming a mapped activity (with its reason); a later start/progress message resumes it. A generic `kaam ruk gaya` is counted but not pinned on any milestone.
* A completed milestone is final. History is rebuilt from the append-only events, so earlier transitions are never lost.
* Overall progress = average of milestone progress. It therefore counts only completed milestones and percentages actually reported in the chat.

## 6. Optional LLM assist (off by default)
Set `SITESYNC_LLM_ENABLED=true` and `SITESYNC_LLM_API_KEY` (any OpenAI-compatible endpoint, including a local server via `SITESYNC_LLM_BASE_URL`).
It is asked **only** about lines the rules could not understand. Output must match a strict schema; numbers and an evidence quote must literally appear
in the message; activity/material must be known vocabulary — otherwise it is discarded. LLM events are **never auto-accepted** (capped at `needs_review`),
are labelled `extraction_method="llm"` and `[LLM-assisted]` in the report, and the import response/report say `rules+llm` only if an LLM really produced an event.
Any failure (disabled, no key, timeout, bad output) falls back to the rules result. **Chat text is sent to that endpoint** — enable only if that is acceptable.
Verified only with a mocked HTTP endpoint; no real model has been called.

## 7. Tests
```powershell
pytest tests/ -q
```
198 tests at delivery (parser 8, normaliser 17, extraction 14 + risks 31 + regression 40, paragraph analyzer 37, milestone engine 14, LLM 13, end-to-end API workflows 24). Tests use a real SQLite file and the real HTTP app (`TestClient`), fixed dates in every chat,
and cover the 10 verification scenarios in `tests/test_workflows_api.py`.
Accuracy on **your real chats** is not measured by these tests — use `evaluation/inspect_export.py` and `evaluation/evaluate_events.py` (human-labelled sample → precision/recall).

## 8. Before / after endpoints

| Before (17) | After (6) |
|---|---|
| `GET /health` | `GET /health` (now reports database + LLM status) |
| `POST /events/from-text`, `/events/from-whatsapp-export`, `/messages/analyze`, `/messages/analyze-whatsapp-export` | → `POST /api/v1/whatsapp/import` and `/import-file` (one pipeline, persisted) |
| `POST /reports/daily`, `/reports/weekly`, `/reports/from-whatsapp-export/daily`, `/reports/from-whatsapp-export/weekly` | → `GET /api/v1/reports/daily` (weekly report **removed**, not required) |
| `POST /project/state`, `/project/daily-summary`, `/project/weekly-summary` | → `GET /api/v1/projects/{id}/state`, `POST /api/v1/projects/{id}/milestones/recompute` |
| `POST /voice/transcribe`, `/voice/process`, `/voice/process-upload`, `/voice/process-batch`, `/events/from-whatsapp-export-with-voice` | **removed** (voice deferred) |

Removal check: the old routes were stateless and only used by their own tests. Removed code: `daily_summary.py`, `weekly_summary.py`, `report_generator.py`, `speech_to_text.py`,
`voice_pipeline.py`, `models/project.py`, `models/voice.py`, `requirements-voice.txt`, and the tests of those modules. They remain in the earlier ZIPs (`sitesync-ai-paragraph-fix.zip`) if voice or weekly summaries are needed later.
Kept and reused: WhatsApp parser (fixed), normaliser, event extractor (extended), message analyzer (paragraph splitting), and their tests.

## 9. Known limitations / not implemented
* Rule-based vocabulary: Roman Hinglish/English only. Devanagari and misspellings (`brickwrk`) are **flagged for review, not understood**. Unknown activities are listed as `unmapped_activities`.
* No supervisor "approve/reject" endpoint: `needs_review` events do not move progress unless you enable `SITESYNC_MILESTONES_INCLUDE_NEEDS_REVIEW`.
* Events are reported on the day the message was *sent*; the day an update *refers to* (e.g. resolved `kal`) is stored in `event_date` but not used for grouping.
* Floors recognised as partial scope: ground / first / second / third / fourth floor, basement, terrace, top floor.
* Duplicate detection is exact-text based (same normalised sentence); paraphrased repeats are separate events.
* Single process, SQLite, no authentication, no multi-user concurrency tests. Throughput on synthetic chats ≈ 1,000 messages/s (Linux sandbox) — not a load test.
* The LLM path is untested against a real model. Accuracy on real site chats is **not measured**.
* Voice, weekly summaries, Flutter/Spring Boot integration, WhatsApp Business API: not implemented.
* The project report was not available while building this; scope follows the two requested workflows.

## 10. Project layout
```
app/
  main.py                 app factory (uvicorn app.main:app) + startup DB init
  config.py               settings (SITESYNC_* env vars)
  api/                    routes.py (6 endpoints), schemas.py
  db/                     database.py (schema, init, transactions), repositories.py (all SQL)
  models/                 events.py (ConstructionEvent), analysis.py, report.py
  services/
    whatsapp_parser.py    export/paste parsing (date order, invisible marks, multi-line)
    text_normalizer.py    Hinglish -> normalised English
    event_extractor.py    rules: type, activity, material, quantity, %, tense, negation
    message_analyzer.py   splits paragraphs into pieces, accounts for every piece
    confidence.py         scoring + routing
    llm_assist.py         optional, validated, mock-tested
    deduplication.py      duplicate / possible-duplicate decision
    milestone_engine.py   pure fold of events -> milestone state + history
    report_service.py     daily report (JSON + Markdown)
    import_service.py     THE pipeline used by both import endpoints
sample_data/              sample chats      evaluation/  real-chat accuracy + throughput tools     tests/
```
