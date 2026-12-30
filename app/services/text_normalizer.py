"""
SiteSync AI - Text Normalization
--------------------------------
Converts informal English / Hindi / Hinglish construction-site text into
a more consistent, English-leaning normalized form that the extractor
can pattern-match against reliably.

Design principles:
  * Purely rule-based (dictionary + regex substitution) for Phase 1 -
    no ML model, no translation service.
  * MODULAR: all mappings live in plain dictionaries/lists below so they
    can be extended (or swapped for a smarter implementation) later
    without touching the extractor or pipeline code.
  * NEVER discard the original text - callers must keep `original_text`
    alongside whatever `normalize()` returns.
  * Normalization only rewrites vocabulary/spelling; it must not invent
    information that wasn't in the source text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class NormalizationResult:
    original_text: str
    normalized_text: str


# ---------------------------------------------------------------------------
# Phrase-level replacements.
# These capture common multi-word Hinglish constructions.
#
# ORDER MATTERS: patterns are applied top to bottom, and the first one to
# rewrite a span of text wins. "ho gaya" is a generic perfective ("it has
# happened"); its meaning comes from the verb before it. So:
#   1. verb-specific "<verb> ho gaya" idioms come FIRST
#   2. other specific phrases come next
#   3. the generic bare "ho gaya" -> "completed" fallback comes LAST
# Previously the generic rule sat at the top, which meant "shuru ho gaya"
# and "start ho gaya" were rewritten to "...completed" before the specific
# "started" rule could ever run (that rule was unreachable).
# ---------------------------------------------------------------------------
_HO_GAYA = r"ho\s*(?:gaya|gya|gayi|gyi)"

PHRASE_REPLACEMENTS: list[tuple[str, str]] = [
    # --- 1. Verb-specific "<verb> ho gaya" idioms (must precede section 3) ---
    (rf"\baaj\s*se\s*(?:start|shuru|begin)\s*{_HO_GAYA}(?:\s*hai)?\b", "started today"),
    (rf"\b(?:start|shuru|begin)\s*{_HO_GAYA}(?:\s*hai)?\b", "started"),
    (rf"\bkaam\s*band\s*{_HO_GAYA}\b", "work stopped"),
    (rf"\bband\s*{_HO_GAYA}\b", "stopped"),

    (r"(?<=\d)\s*(?:percent|pct|prati?shat)\b", "%"),
    (rf"\bkhatam\s*(?:{_HO_GAYA})?\b", "khatam"),
    (r"\b(?:aa|pahunch)\s*(?:gaya|gya|gayi|gyi|gaye)\b", "arrived"),
    # --- 2. Other specific phrases ---
    (r"\bkaam\s*ruk\s*gaya\b", "work stopped"),
    (r"\babhi\s*tak\s*nh?i\s*aaya\b", "has not arrived yet"),
    (r"\babhi\s*tak\s*nh?i\s*aaye\b", "have not arrived yet"),
    (r"\baaj\s*se\s*shuru\b", "started today"),
    (r"\bshuru\s*kar\s*diya\b", "started"),
    (r"\bkal\s*tak\s*aa\s*jayega\b", "expected to arrive by tomorrow"),
    (r"\bkal\s*ayega\b", "expected to arrive tomorrow"),
    (r"\bkal\s*aayega\b", "expected to arrive tomorrow"),
    (r"\bkal\s*aa\s*jayega\b", "expected to arrive tomorrow"),
    (r"\bbaarish\s*ki\s*wajah\s*se\b", "due to rain"),
    (r"\bbarish\s*ki\s*wajah\s*se\b", "due to rain"),
    (r"\bwajah\s*se\b", "due to"),
    (r"\bkaam\s*nahi\s*ho\s*paya\b", "work could not be done"),

    # --- 3. Generic completion idiom - LAST, only for a bare "ho gaya" ---
    (r"\bho\s*gya\b", "completed"),
    (r"\bho\s*gaya\s*hai\b", "completed"),
    (r"\bho\s*gaya\b", "completed"),
    (r"\bho\s*gyi\b", "completed"),
    (r"\bho\s*gayi\b", "completed"),
]

# ---------------------------------------------------------------------------
# Word-level replacements (single informal token -> normalized token).
# Applied after phrase replacements.
# ---------------------------------------------------------------------------
WORD_REPLACEMENTS: dict[str, str] = {
    # completion
    "gya": "done",
    "gaya": "done",
    "gyi": "done",
    "gayi": "done",
    "complete": "completed",
    # negation / spelling variants
    "nhi": "not",
    "nahi": "not",
    "nai": "not",
    # arrival / receiving
    "aaya": "arrived",
    "aaye": "arrived",
    "aayi": "arrived",
    "aa": "arrive",
    "ayega": "will arrive",
    "aayega": "will arrive",
    "milgaya": "received",
    "mil": "received",
    "pahunch": "arrived",
    "pahuncha": "arrived",
    "pahunchi": "arrived",
    # requesting
    "chahiye": "needed",
    "mangwao": "order",
    "mangwa": "order",
    "bhejo": "send",
    "bhej": "send",
    # stopping / delay
    "ruk": "stopped",
    "ruka": "stopped",
    "ruki": "stopped",
    "rukna": "stop",
    "band": "stopped",
    "der": "delay",
    "late": "delayed",
    "delay": "delayed",
    # cause
    "baarish": "rain",
    "barish": "rain",
    "wajah": "reason",
    "karan": "reason",
    # people / labour
    "majdoor": "labour",
    "mazdoor": "labour",
    "labor": "labour",
    "aadmi": "workers",
    # time
    "aaj": "today",
    "abhi": "now",
    # work
    "kaam": "work",
    "shuru": "started",
    # material generic
    "saman": "material",
    "samaan": "material",
    "maal": "material",
    "mila": "received",
    "mili": "received",
    "mile": "received",
    "aadha": "half",
    "adha": "half",
    "aadhe": "half",
}

# Precompile phrase patterns once.
_COMPILED_PHRASES = [(re.compile(p, re.IGNORECASE), r) for p, r in PHRASE_REPLACEMENTS]

_WORD_TOKEN_RE = re.compile(r"[A-Za-z]+")


def _apply_phrase_replacements(text: str) -> str:
    for pattern, replacement in _COMPILED_PHRASES:
        text = pattern.sub(replacement, text)
    return text


def _apply_word_replacements(text: str) -> str:
    def _sub(match: re.Match) -> str:
        token = match.group(0)
        replacement = WORD_REPLACEMENTS.get(token.lower())
        if replacement is None:
            return token
        # Preserve simple capitalization of the original token.
        if token[0].isupper():
            return replacement[0].upper() + replacement[1:]
        return replacement

    return _WORD_TOKEN_RE.sub(_sub, text)


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_REPEATED_WORD_RE = re.compile(r"\b(\w+)([.,!?]?)\s+\1\b(?!\w)", re.IGNORECASE)


def _collapse_repeated_words(text: str) -> str:
    """
    Collapse immediately-repeated identical words that can arise when a
    phrase replacement and a word replacement both normalize to the same
    term, e.g. "complete ho gaya" -> "complete completed" -> "completed".
    """
    prev = None
    while prev != text:
        prev = text
        text = _REPEATED_WORD_RE.sub(r"\1\2", text)
    return text


def normalize(text: str) -> NormalizationResult:
    """
    Normalize a single message's text.

    Returns a NormalizationResult carrying BOTH the original and the
    normalized text - the original must always be preserved by callers.
    """
    original = text
    working = text.strip()

    working = _apply_phrase_replacements(working)
    working = _apply_word_replacements(working)
    working = _collapse_whitespace(working)
    working = _collapse_repeated_words(working)

    return NormalizationResult(original_text=original, normalized_text=working)


def normalize_text(text: str) -> str:
    """Convenience wrapper returning only the normalized string."""
    return normalize(text).normalized_text
