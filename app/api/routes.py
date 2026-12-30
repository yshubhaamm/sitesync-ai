"""The whole HTTP surface (6 endpoints). Routes only validate input and call the services."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse

from app import __version__
from app.api.schemas import ImportResponse, ImportTextRequest, ProjectStateOut, RecomputeResponse
from app.config import Settings
from app.db import repositories as repo
from app.db.database import SCHEMA_VERSION, connect, transaction
from app.models.report import DailyReport
from app.services import import_service, llm_assist
from app.services.import_service import ImportValidationError
from app.services.report_service import build_daily_report

router = APIRouter()


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_conn(settings: Settings = Depends(get_settings_dep)) -> Iterator[sqlite3.Connection]:
    conn = connect(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _fail(exc: ImportValidationError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


def _require_project(conn, project_id: str) -> None:
    try:
        import_service.validate_project_id(project_id)
    except ImportValidationError as exc:
        raise _fail(exc)
    if repo.get_project(conn, project_id) is None:
        raise HTTPException(404, detail={"code": "project_not_found", "message": f"No project '{project_id}'. Import a chat first."})


@router.get("/health", tags=["system"])
def health(settings: Settings = Depends(get_settings_dep)) -> dict:
    try:
        conn = connect(settings.db_path)
        conn.execute("SELECT 1")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        db = {"ok": True, "schema_version": version, "expected_schema_version": SCHEMA_VERSION}
    except Exception as exc:                                        # health must report, not crash
        db = {"ok": False, "error": str(exc)}
    return {"status": "ok" if db["ok"] else "degraded", "version": __version__, "database": db,
            "llm": {"enabled": settings.llm_enabled, "configured": llm_assist.is_configured(settings),
                    "note": "Rules always run; the LLM is only used for unparseable lines when enabled."}}


@router.post("/api/v1/whatsapp/import", response_model=ImportResponse, tags=["whatsapp"])
def import_pasted_chat(body: ImportTextRequest, conn=Depends(get_conn), settings: Settings = Depends(get_settings_dep)):
    """Import a pasted WhatsApp chat: save events, update milestones, generate the daily report(s)."""
    try:
        return import_service.import_chat(conn, settings, project_id=body.project_id, raw_text=body.chat_text,
                                          source="paste", reference_date=body.reference_date)
    except ImportValidationError as exc:
        raise _fail(exc)


@router.post("/api/v1/whatsapp/import-file", response_model=ImportResponse, tags=["whatsapp"])
async def import_chat_file(project_id: str = Form(...), file: UploadFile = File(...),
                           reference_date: Optional[date] = Form(default=None),
                           conn=Depends(get_conn), settings: Settings = Depends(get_settings_dep)):
    """Import an exported WhatsApp `.txt` file. Uses exactly the same pipeline as the pasted-text endpoint."""
    name = file.filename or ""
    if not name.lower().endswith(".txt"):
        raise HTTPException(422, detail={"code": "unsupported_file_type", "message": "Upload the exported chat as a .txt file."})
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, detail={"code": "file_too_large", "message": f"File is larger than {settings.max_upload_bytes} bytes."})
    if not data.strip():
        raise HTTPException(422, detail={"code": "empty_input", "message": "The uploaded file is empty."})
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, detail={"code": "invalid_encoding", "message": "File is not valid UTF-8 text. Re-export the chat without media."})
    try:
        return import_service.import_chat(conn, settings, project_id=project_id, raw_text=text, source="file",
                                          filename=name, reference_date=reference_date)
    except ImportValidationError as exc:
        raise _fail(exc)


@router.get("/api/v1/reports/daily", response_model=DailyReport, tags=["reports"])
def get_daily_report(project_id: str, report_date: Optional[date] = Query(default=None, alias="date"),
                     format: str = Query(default="json", pattern="^(json|markdown)$"),
                     conn=Depends(get_conn), settings: Settings = Depends(get_settings_dep)):
    """Daily site report for one date (default: the latest date with chat updates). `format=markdown` returns plain Markdown."""
    _require_project(conn, project_id)
    if report_date is None:
        dates = repo.event_dates(conn, project_id)
        if not dates:
            raise HTTPException(404, detail={"code": "no_events", "message": "This project has no dated events yet."})
        report_date = date.fromisoformat(dates[-1])
    with transaction(conn):
        report = build_daily_report(conn, settings, project_id, report_date)
        repo.save_daily_report(conn, project_id, report.report_date, report.model_dump_json(), report.generated_at)
    if format == "markdown":
        return PlainTextResponse(report.markdown, media_type="text/markdown; charset=utf-8")
    return report


@router.get("/api/v1/projects/{project_id}/state", response_model=ProjectStateOut, tags=["projects"])
def get_project_state(project_id: str, include_history: bool = False, conn=Depends(get_conn)):
    """Current milestone statuses and overall progress (add `include_history=true` for the full change history)."""
    _require_project(conn, project_id)
    return import_service.project_state(conn, project_id, include_history)


@router.post("/api/v1/projects/{project_id}/milestones/recompute", response_model=RecomputeResponse, tags=["projects"])
def recompute(project_id: str, conn=Depends(get_conn), settings: Settings = Depends(get_settings_dep)):
    """Rebuild milestone state and history from all stored events (e.g. after changing settings)."""
    _require_project(conn, project_id)
    with transaction(conn):
        _, changes = import_service.recompute_milestones(conn, settings, project_id)
    return {"project_state": import_service.project_state(conn, project_id), "milestone_changes": changes}
