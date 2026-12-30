"""
Optional LLM assist for messages the rules could not understand.

OFF by default. The system works fully without it (rules only) and never says an
LLM was used unless one really produced an event. Any failure - disabled, no key,
network error, timeout, bad JSON, invalid output - returns None and the caller keeps
the rules-only result.

Safety rules for model output:
  * strict schema (Pydantic); activity/material must be known vocabulary keys
  * every number (quantity, workers, percent) must literally appear in the message
  * `evidence` must be an exact quote from the message
  * LLM events are NEVER auto-accepted: they are capped below the accept threshold
    (-> needs_review) and carry extraction_method="llm" and the flag "llm_extracted"
Uses any OpenAI-compatible /chat/completions endpoint (a local server works too).
Message text is sent to that endpoint - only enable it if that is acceptable for your data.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Optional

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.config import Settings
from app.models.events import ConfidenceLabel, ConstructionEvent, EventType
from app.services.confidence import apply_confidence
from app.services.event_extractor import ACTIVITY_KEYWORDS, MATERIAL_KEYWORDS
from app.services.text_normalizer import normalize

_ALLOWED_TYPES = [t.value for t in EventType if t != EventType.UNKNOWN]

_SYSTEM_PROMPT = f"""You extract construction-site events from ONE short English/Hinglish WhatsApp message.
Return ONLY JSON: {{"events":[{{"event_type":..., "activity":..., "material":..., "quantity":..., "unit":...,
"worker_count":..., "percent_complete":..., "date_offset_days":..., "reason":..., "evidence":...}}]}}
Rules: use ONLY facts explicitly stated. Never guess missing values - use null. Return {{"events":[]}} if there is no
construction fact. A question, a negated statement ("not done") or future work is NOT a completed/started event
(future work = WORK_PLANNED).
event_type must be one of {_ALLOWED_TYPES}.
activity must be one of {sorted(ACTIVITY_KEYWORDS)} or null. material must be one of {sorted(MATERIAL_KEYWORDS)} or null.
date_offset_days: -1 yesterday, 0 today, 1 tomorrow, else null. evidence: an exact quote from the message."""


class LLMUnavailable(Exception):
    """The LLM could not be used for this message (disabled, network, invalid output...)."""


class _LLMEvent(BaseModel):
    event_type: str
    activity: Optional[str] = None
    material: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    worker_count: Optional[int] = None
    percent_complete: Optional[float] = Field(default=None, ge=0, le=100)
    date_offset_days: Optional[int] = Field(default=None, ge=-7, le=7)
    reason: Optional[str] = None
    evidence: str

    @field_validator("event_type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in _ALLOWED_TYPES:
            raise ValueError(f"unknown event_type {v!r}")
        return v


class _LLMResponse(BaseModel):
    events: list[_LLMEvent] = Field(default_factory=list)


def is_configured(settings: Settings) -> bool:
    return bool(settings.llm_enabled and settings.llm_api_key)


def _numbers_in(text: str) -> set[str]:
    return {f"{float(m):g}" for m in re.findall(r"\d+(?:\.\d+)?", text)}


def _validate_against_message(ev: _LLMEvent, text: str) -> bool:
    squash = lambda s: re.sub(r"\s+", " ", s).strip().lower()          # noqa: E731
    if squash(ev.evidence) not in squash(text):
        return False
    nums = _numbers_in(text)
    for value in (ev.quantity, ev.worker_count, ev.percent_complete):
        if value is not None and (f"{value:g}" not in nums):
            return False
    if ev.activity and ev.activity not in ACTIVITY_KEYWORDS:
        return False
    if ev.material and ev.material not in MATERIAL_KEYWORDS:
        return False
    return True


def extract_with_llm(text: str, *, settings: Settings, sender: Optional[str], timestamp: Optional[datetime],
                     reference_date: Optional[date] = None, client: Optional[httpx.Client] = None
                     ) -> list[ConstructionEvent]:
    """Return validated events, or raise LLMUnavailable. An empty list means 'no events found'."""
    if not is_configured(settings):
        raise LLMUnavailable("LLM disabled or no API key configured")
    ref = reference_date or (timestamp.date() if timestamp else None)
    payload = {
        "model": settings.llm_model, "temperature": 0, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": _SYSTEM_PROMPT},
                     {"role": "user", "content": f"Message date: {ref.isoformat() if ref else 'unknown'}\nMessage: {text}"}],
    }
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
    own_client = client is None
    http = client or httpx.Client(timeout=settings.llm_timeout_seconds)
    try:
        resp = http.post(f"{settings.llm_base_url.rstrip('/')}/chat/completions", json=payload, headers=headers)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = _LLMResponse.model_validate(json.loads(content))
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
        raise LLMUnavailable(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if own_client:
            http.close()

    events: list[ConstructionEvent] = []
    for ev in parsed.events:
        if not _validate_against_message(ev, text):
            continue                                   # hallucinated / unverifiable -> dropped, never trusted
        when = ref + timedelta(days=ev.date_offset_days) if (ref and ev.date_offset_days is not None) else None
        event = ConstructionEvent(
            timestamp=timestamp, sender=sender, source="whatsapp",
            original_text=text, normalized_text=normalize(text).normalized_text,
            event_type=EventType(ev.event_type), activity=ev.activity, material=ev.material,
            quantity=ev.quantity, unit=ev.unit, worker_count=ev.worker_count,
            percent_complete=ev.percent_complete, date=when, reason=ev.reason,
            review_flags=["llm_extracted"], extraction_method="llm", matched_keywords=[ev.evidence[:60]],
        )
        apply_confidence(event, settings)
        cap = min(0.79, settings.confidence_accept_threshold - 0.01)
        if event.confidence > cap:                     # an LLM answer is a suggestion a human confirms
            event.confidence = cap
            event.confidence_label = ConfidenceLabel.NEEDS_REVIEW
        events.append(event)
    return events
