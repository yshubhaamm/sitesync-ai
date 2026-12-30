"""Daily report output models."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class ReportItem(BaseModel):
    event_id: str
    description: str
    sender: Optional[str] = None
    time: Optional[str] = None
    confidence: float
    evidence: str = Field(description="The original chat text this item is based on.")
    extraction_method: str = "rules"
    milestone: Optional[str] = None
    milestone_effect: Optional[str] = None


class InProgressItem(BaseModel):
    milestone_id: str
    name: str
    progress_percent: float
    progress_basis: str = Field(description="'reported' if a percentage was stated in the chat, else 'not_reported'.")
    notes: list[str] = Field(default_factory=list)


class ReviewItem(BaseModel):
    kind: str = Field(description="'low_confidence' (extracted but uncertain) or 'not_understood'.")
    text: str
    sender: Optional[str] = None
    time: Optional[str] = None
    reason: Optional[str] = None
    proposed: Optional[str] = Field(default=None, description="What the system thinks it means (low_confidence only).")
    flags: list[str] = Field(default_factory=list)


class LabourSummary(BaseModel):
    reports: int = 0
    max_workers: Optional[int] = None
    latest_workers: Optional[int] = None
    items: list[ReportItem] = Field(default_factory=list)


class DailyReport(BaseModel):
    project_id: str
    report_date: str
    generated_at: str
    overall_progress_percent: float
    counts: dict[str, int] = Field(default_factory=dict)
    work_completed: list[ReportItem] = Field(default_factory=list)
    work_started: list[ReportItem] = Field(default_factory=list)
    work_in_progress: list[InProgressItem] = Field(default_factory=list)
    work_planned: list[ReportItem] = Field(default_factory=list)
    material_received: list[ReportItem] = Field(default_factory=list)
    material_expected: list[ReportItem] = Field(default_factory=list)
    material_delays: list[ReportItem] = Field(default_factory=list)
    material_requested: list[ReportItem] = Field(default_factory=list)
    labour: LabourSummary = Field(default_factory=LabourSummary)
    site_issues: list[ReportItem] = Field(default_factory=list)
    needs_review: list[ReviewItem] = Field(default_factory=list)
    duplicates_ignored: int = 0
    extraction_method: str = Field(description="'rules' or 'rules+llm' (only if an LLM actually produced events).")
    markdown: str = ""
