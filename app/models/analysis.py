"""
SiteSync AI - message analysis models
--------------------------------------
A chat message is often a PARAGRAPH carrying several facts. `MessageAnalysis`
is the result of splitting it into small pieces, running the unchanged Phase 1
extractor on each piece, and accounting for EVERY piece:

  extracted        -> a ConstructionEvent was produced
  needs_attention  -> looks like construction information but could not be
                      turned into an event (a human should look at it)
  ignored          -> no construction content (greeting, heading, "ok sir")

It embeds the one and only `ConstructionEvent` schema - no second event schema.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

from app.models.events import ConstructionEvent


class SegmentStatus(str, Enum):
    EXTRACTED = "extracted"
    NEEDS_ATTENTION = "needs_attention"
    IGNORED = "ignored"


class SegmentResult(BaseModel):
    index: int
    text: str
    status: SegmentStatus
    event: Optional[ConstructionEvent] = None
    summary: Optional[str] = Field(default=None, description="Plain-language one-liner for an extracted fact.")
    note: Optional[str] = Field(default=None, description="Why this needs attention / what may be missing.")


class MessageAnalysis(BaseModel):
    original_text: str
    sender: Optional[str] = None
    timestamp: Optional[datetime] = None
    segments: list[SegmentResult] = Field(default_factory=list)
    events: list[ConstructionEvent] = Field(default_factory=list)
    facts_found: int = 0
    needs_attention: int = 0
    summary: str = Field(default="", description="Readable breakdown of the whole message.")
