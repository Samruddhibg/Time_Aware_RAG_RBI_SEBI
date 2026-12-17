"""
services/temporal.py — Natural-language point-in-time & change-intent parser.

Parses phrases like:
  - "as on 1 April 2022"
  - "as of 2021-06-30"
  - "in 2019" / "during 2020"
  - "before 1 January 2021"

Also detects "what changed" queries for F2 change-diff augmentation.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Literal

try:
    import dateparser
    _DATEPARSER_AVAILABLE = True
except ImportError:
    _DATEPARSER_AVAILABLE = False

from ingest.extract_metadata import parse_single_date

QueryMode = Literal["current", "as_of", "historical", "naive"]

_AS_OF_PHRASE_RE = re.compile(
    r"(?:as\s+(?:on|of)|effective\s+on|valid\s+(?:on|as\s+of)|prior\s+to|before|on)\s+"
    r"([A-Za-z0-9,/\-\s]{4,30}?)(?=\?|\.|,|;|\band\b|\bunder\b|\bfor\b|\bin\b|$)",
    re.IGNORECASE,
)

_YEAR_IN_QUERY_RE = re.compile(
    r"\b(?:in|during|for|as\s+of|as\s+on)\s+(?:the\s+year\s+)?(199\d|20[0-3]\d)\b",
    re.IGNORECASE,
)

_BEFORE_YEAR_RE = re.compile(
    r"\b(?:before|prior\s+to|pre-)\s*(199\d|20[0-3]\d)\b",
    re.IGNORECASE,
)

_CHANGE_INTENT_RE = re.compile(
    r"\b(?:what\s+changed|changes?\s+(?:in|between|since|from)|"
    r"difference\s+between|revised|amendment|modified|updated\s+from|"
    r"supersede[ds]?|replaced)\b",
    re.IGNORECASE,
)

_NUMERIC_INTENT_RE = re.compile(
    r"\b(?:limit|maximum|minimum|threshold|cap|ratio|percent|%|rs\.?|inr|"
    r"crore|lakh|days|months|years|deadline|within\s+how\s+many|how\s+much|"
    r"how\s+long|frequency)\b",
    re.IGNORECASE,
)


def parse_as_of_date(question: str, explicit_as_of: date | None = None) -> date | None:
    """
    Return the explicit date if provided, else extract a point-in-time date
    from the natural-language question (or None if none detected).
    """
    if explicit_as_of is not None:
        return explicit_as_of

    # 1. "before 2020" / "prior to 2020" -> 31 Dec 2019 (check before general phrase regex)
    m_before = _BEFORE_YEAR_RE.search(question)
    if m_before:
        yr = int(m_before.group(1))
        return date(yr, 1, 1) - timedelta(days=1)

    # 2. Explicit "as on / as of / on <date>" phrase
    m = _AS_OF_PHRASE_RE.search(question)
    if m:
        candidate = m.group(1).strip()
        # Try deterministic parser first
        d = parse_single_date(candidate)
        if d and 1990 <= d.year <= 2035:
            return d
        if _DATEPARSER_AVAILABLE and not re.fullmatch(r"199\d|20[0-3]\d", candidate):
            parsed = dateparser.parse(
                candidate,
                settings={"PREFER_DATES_FROM": "past", "DATE_ORDER": "DMY"},
            )
            if parsed and 1990 <= parsed.year <= 2035:
                return parsed.date()

    # 3. "in 2019" / "during 2021" -> end of that year (31 Dec YYYY) unless today is earlier
    m_yr = _YEAR_IN_QUERY_RE.search(question)
    if m_yr:
        yr = int(m_yr.group(1))
        today = date.today()
        if yr < today.year:
            return date(yr, 12, 31)
        if yr == today.year:
            return today

    return None


def resolve_temporal_params(
    question: str,
    historical: bool = False,
    mode: QueryMode | None = None,
    as_of: date | None = None,
) -> tuple[QueryMode, date | None]:
    """
    Resolve effective retrieval mode and as_of date.
    Supports backward compatibility with `historical=True`.
    """
    if mode == "naive":
        return "naive", None
    if mode == "historical" or (historical and mode is None and as_of is None):
        # If user toggled historical AND didn't specify a date, still check question for date
        inferred = parse_as_of_date(question, None)
        if inferred is not None and mode == "as_of":
            return "as_of", inferred
        return "historical", None

    parsed_date = parse_as_of_date(question, as_of)
    if mode == "as_of" or parsed_date is not None:
        return "as_of", parsed_date or date.today()

    return "current", date.today()


def is_change_query(question: str) -> bool:
    return bool(_CHANGE_INTENT_RE.search(question))


def is_numeric_query(question: str) -> bool:
    return bool(_NUMERIC_INTENT_RE.search(question))
