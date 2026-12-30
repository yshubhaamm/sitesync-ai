"""
SiteSync AI - Data models
-------------------------
Pydantic models for:
  * WhatsAppMessage  - a single parsed line from a WhatsApp export
  * ConstructionEvent - the final structured event produced by the pipeline

Design notes:
  - Every field that isn't explicitly present in the source text is `None`.
    Extractors must NEVER guess/fill in values that weren't stated.
  - `original_text` is always preserved, unmodified, alongside
    `normalized_text` so no information is ever lost.
  - `confidence` is an application-level score in [0.0, 1.0] used for
    filtering/review, NOT a calibrated probability.
"""

from __future__ import annotations

import uuid
from datetime import date as date_type
from datetime import datetime
from datetime import time as time_type
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class EventType(str, Enum):
    WORK_STARTED = "WORK_STARTED"
    WORK_COMPLETED = "WORK_COMPLETED"
    WORK_DELAYED = "WORK_DELAYED"
    WORK_PLANNED = "WORK_PLANNED"
    WORK_PROGRESS = "WORK_PROGRESS"   # partial completion, e.g. "waterproofing 50% complete"

    MATERIAL_REQUEST = "MATERIAL_REQUEST"
    MATERIAL_EXPECTED = "MATERIAL_EXPECTED"
    MATERIAL_RECEIVED = "MATERIAL_RECEIVED"
    MATERIAL_DELAYED = "MATERIAL_DELAYED"

    LABOR_UPDATE = "LABOR_UPDATE"

    SITE_ISSUE = "SITE_ISSUE"

    UNKNOWN = "UNKNOWN"


class ConfidenceLabel(str, Enum):
    ACCEPTED = "accepted"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class WhatsAppMessage(BaseModel):
    """A single parsed message from a WhatsApp chat export (.txt)."""

    raw_line: str
    timestamp: Optional[datetime] = None
    sender: Optional[str] = None
    text: str
    is_continuation: bool = False
    is_system_message: bool = False


class ConstructionEvent(BaseModel):
    """
    A structured construction event extracted from a single message
    (or a merged multi-line message).
    """

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: Optional[datetime] = None
    sender: Optional[str] = None
    source: str = "whatsapp"

    original_text: str
    normalized_text: str

    event_type: EventType = EventType.UNKNOWN

    activity: Optional[str] = None
    material: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    worker_count: Optional[int] = None
    percent_complete: Optional[float] = None
    status: Optional[str] = None
    date: Optional[date_type] = None
    time: Optional[time_type] = None
    location: Optional[str] = None
    reason: Optional[str] = None

    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence_label: Optional[ConfidenceLabel] = None

    # Bookkeeping for extraction transparency / debugging. Not part of the
    # "official" schema the backend consumes, but useful for review tooling.
    matched_keywords: list[str] = Field(default_factory=list)
    # Why an event needs a human look (e.g. "ambiguous_date", "quantity_missing") and how it was produced.
    review_flags: list[str] = Field(default_factory=list)
    extraction_method: str = "rules"          # "rules" or "llm" - never "llm" unless an LLM really produced it

    @field_validator("confidence")
    @classmethod
    def _clamp_confidence(cls, v: float) -> float:
        return max(0.0, min(1.0, v))

    model_config = {
        "use_enum_values": False,
    }
