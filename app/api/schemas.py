"""Request/response models for the HTTP API."""

from __future__ import annotations

from datetime import date
from typing import Optional

from pydantic import BaseModel, Field

from app.models.report import DailyReport


class ImportTextRequest(BaseModel):
    project_id: str = Field(examples=["site-a"])
    chat_text: str = Field(description="Pasted WhatsApp chat (same format as an exported .txt).")
    reference_date: Optional[date] = Field(default=None, description="Only used for lines that carry no date.")


class MilestoneOut(BaseModel):
    milestone_id: str
    name: str
    status: str
    progress_percent: float
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    scopes_completed: list[str] = []
    notes: list[str] = []
    last_event_id: Optional[str] = None


class ProjectStateOut(BaseModel):
    project_id: str
    overall_progress_percent: float
    summary: dict[str, int]
    milestones: list[MilestoneOut]
    unmapped_activities: list[str] = []
    general_delay_events: int = 0
    events_pending_review: int = 0
    messages_not_understood: int = 0
    events_total: int = 0
    progress_note: str = ""
    history: Optional[list[dict]] = None


class MilestoneChange(BaseModel):
    milestone_id: str
    name: str
    old_status: str
    new_status: str
    old_progress: float
    new_progress: float


class ImportResponse(BaseModel):
    project_id: str
    batch_id: int
    source: str
    filename: Optional[str] = None
    date_order: str
    date_order_ambiguous: bool
    messages: dict[str, int]
    events: dict[str, int]
    llm: dict
    warnings: list[str]
    dates_affected: list[str]
    latest_report: Optional[DailyReport] = None
    milestone_changes: list[MilestoneChange]
    project_state: ProjectStateOut


class RecomputeResponse(BaseModel):
    project_state: ProjectStateOut
    milestone_changes: list[MilestoneChange]


class ErrorBody(BaseModel):
    code: str
    message: str
