"""
ingest/extract_metadata.py — Regex-based metadata extractor for RBI/SEBI circulars.

Extracts:
  - document_id, regulator, circular_no, title, doc_type
  - issue_date (preferring "Date:" / letterhead) + date_confidence
  - effective_from (separate from issue_date, with effective_date_inferred flag)
  - supersession / withdrawal / amendment references with normalised circular codes
  - overall meta_confidence score
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

# ── Circular Number Patterns ──────────────────────────────────────────────────
_RBI_CIRCULAR_NO = re.compile(
    r"RBI\s*/\s*(\d{4}-\d{2,4})\s*/\s*(\d+)", re.IGNORECASE
)
_SEBI_CIRCULAR_NO = re.compile(
    r"(SEBI\s*/\s*[\w/\-]+/CIR/(?:P/)?\d{4}/\d+|SEBI/HO/[\w/\-]+/\d{4}/\d+)",
    re.IGNORECASE,
)
_CIRCULAR_REF_TOKEN = (
    r"(?:"
    r"RBI\s*/\s*\d{4}-\d{2,4}\s*/\s*\d+"
    r"|SEBI\s*/\s*[\w/\-]+/CIR/(?:P/)?\d{4}/\d+"
    r"|SEBI/HO/[\w/\-]+/\d{4}/\d+"
    r"|DBOD\.[\w./-]+\d{4}-\d{2}"
    r"|DOR\.[\w./-]+\d{4}-\d{2}"
    r"|Master\s+(?:Direction|Circular)\s+(?:on\s+)?[A-Z][A-Za-z0-9\s,&()-]{4,80}?\d{4}"
    r")"
)

# ── Date Patterns ─────────────────────────────────────────────────────────────
_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

_DATE_TEXT = (
    r"(?:"
    r"\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|"
    r"May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?),?\s+\d{4}"
    r"|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r")"
)

_LABELED_ISSUE_DATE_RE = re.compile(
    rf"(?:Date|Dated|Issue\s+Date)\s*[:\-]?\s*({_DATE_TEXT})",
    re.IGNORECASE,
)

_EFFECTIVE_DATE_RE = re.compile(
    rf"(?:with\s+effect\s+from|shall\s+come\s+into\s+force\s+(?:on|from)|"
    rf"effective\s+from|w\.?e\.?f\.?|applicable\s+from|"
    rf"come\s+into\s+effect\s+(?:on|from))\s*[:\-]?\s*({_DATE_TEXT})",
    re.IGNORECASE,
)

_DMY_MONTH_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r",?\s+(\d{4})\b",
    re.IGNORECASE,
)
_MDY_MONTH_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+(\d{1,2}),?\s+(\d{4})\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")

# ── Supersession / Withdrawal / Amendment Patterns (Fixed Spelling!) ──────────
SUPERSEDES_RE = re.compile(
    r"(?:supersed(?:es|ed|ing)?|in\s+supersession\s+of|"
    r"stands?\s+(?:superseded|replaced)|hereby\s+(?:rescinded|repealed)|"
    r"in\s+partial\s+modification\s+of)",
    re.IGNORECASE,
)
WITHDRAWS_RE = re.compile(
    r"(?:withdraw(?:s|n)?|cancel(?:s|led)?|rescind(?:s|ed)?)",
    re.IGNORECASE,
)
AMENDS_RE = re.compile(
    r"(?:amend(?:s|ed|ment)?|modif(?:y|ies|ied))",
    re.IGNORECASE,
)

_RELATION_SENTENCE_RE = re.compile(
    r"([^.\n]{0,200}?"
    r"(?:supersed(?:es|ed|ing)?|in\s+supersession\s+of|"
    r"stands?\s+(?:superseded|replaced)|hereby\s+(?:rescinded|repealed)|"
    r"in\s+partial\s+modification\s+of|"
    r"withdraw(?:s|n)?|cancel(?:s|led)?|rescind(?:s|ed)?|"
    r"amend(?:s|ed|ment)?|modif(?:y|ies|ied))"
    r"[^.\n]{0,260})",
    re.IGNORECASE,
)

_REF_SEARCH_RE = re.compile(_CIRCULAR_REF_TOKEN, re.IGNORECASE)

_TITLE_PATTERN = re.compile(
    r"(?:Subject|Sub|Re|Dear\s+Sir/Madam)\s*[:\-]\s*([^\n]{10,200})",
    re.IGNORECASE,
)
_DOC_TYPE_KEYWORDS = {
    "master_direction": ["master direction", "master directions"],
    "master_circular": ["master circular"],
    "notification": ["notification", "press release"],
    "circular": ["circular"],
}


def normalize_circular_no(ref: str | None) -> str:
    """Normalize circular number for order-independent DB matching."""
    if not ref:
        return ""
    cleaned = re.sub(r"\s+", "", ref.upper())
    cleaned = cleaned.replace("\\", "/")
    return cleaned


def parse_single_date(text: str) -> date | None:
    """Parse a single date string in common RBI/SEBI formats."""
    if not text:
        return None

    m = _DMY_MONTH_RE.search(text)
    if m:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except (ValueError, KeyError):
            pass

    m = _MDY_MONTH_RE.search(text)
    if m:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        except (ValueError, KeyError):
            pass

    m = _ISO_DATE_RE.search(text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass

    m = _SLASH_DATE_RE.search(text)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            # Prefer DD/MM/YYYY (Indian standard), fallback MM/DD/YYYY
            if mo <= 12:
                return date(y, mo, d)
            if d <= 12:
                return date(y, d, mo)
        except ValueError:
            pass

    return None


def extract_dates(text: str) -> dict[str, Any]:
    """
    Extract issue_date and effective_from separately, with confidence flags.
    """
    head = text[:3500]
    letterhead = text[:1200]

    issue_date: date | None = None
    date_confidence = 0.0

    # 1. Prefer explicit "Date:" / "Dated:" label
    m_labeled = _LABELED_ISSUE_DATE_RE.search(head)
    if m_labeled:
        parsed = parse_single_date(m_labeled.group(1))
        if parsed and 1990 <= parsed.year <= 2035:
            issue_date = parsed
            date_confidence = 0.95

    # 2. Fallback to letterhead (first 1200 chars)
    if issue_date is None:
        parsed = parse_single_date(letterhead)
        if parsed and 1990 <= parsed.year <= 2035:
            issue_date = parsed
            date_confidence = 0.75

    # 3. Fallback anywhere in head
    if issue_date is None:
        parsed = parse_single_date(head)
        if parsed and 1990 <= parsed.year <= 2035:
            issue_date = parsed
            date_confidence = 0.5

    # Extract explicit effective date ("with effect from ...", "shall come into force on ...")
    effective_from: date | None = None
    effective_date_inferred = False
    m_eff = _EFFECTIVE_DATE_RE.search(text[:8000])
    if m_eff:
        parsed_eff = parse_single_date(m_eff.group(1))
        if parsed_eff and 1990 <= parsed_eff.year <= 2035:
            effective_from = parsed_eff

    if effective_from is None and issue_date is not None:
        effective_from = issue_date
        effective_date_inferred = True

    return {
        "issue_date": issue_date,
        "effective_from": effective_from,
        "effective_date_inferred": effective_date_inferred,
        "date_confidence": date_confidence,
    }


def detect_supersessions(
    text: str, new_doc_id: str
) -> list[dict[str, str]]:
    """
    Detect supersession, withdrawal, and amendment sentences and extract target references.
    """
    results: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for m in _RELATION_SENTENCE_RE.finditer(text):
        snippet = re.sub(r"\s+", " ", m.group(1)).strip()

        if WITHDRAWS_RE.search(snippet):
            relation = "withdraws"
        elif SUPERSEDES_RE.search(snippet):
            relation = "supersedes"
        elif AMENDS_RE.search(snippet):
            relation = "amends"
        else:
            continue

        refs = _REF_SEARCH_RE.findall(snippet)
        for ref in refs:
            ref_clean = re.sub(r"\s+", " ", ref).strip(" ,.;:")
            key = (normalize_circular_no(ref_clean), relation)
            if not ref_clean or key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "new_doc_id": new_doc_id,
                    "old_ref": ref_clean,
                    "old_ref_normalized": normalize_circular_no(ref_clean),
                    "relation": relation,
                    "evidence_text": snippet[:300],
                }
            )

    return results


def _compute_confidence(meta: dict[str, Any]) -> float:
    score = 0.0
    if meta.get("circular_no"):
        score += 0.3
    if meta.get("issue_date"):
        score += 0.3 * float(meta.get("date_confidence") or 1.0)
    if meta.get("title"):
        score += 0.2
    if meta.get("doc_type"):
        score += 0.2
    return round(score, 2)


def extract_metadata(
    text: str,
    source_path: Path,
    regulator: str,
    document_id: str | None = None,
) -> dict[str, Any]:
    """
    Extract metadata from a document's text.
    Returns a dict compatible with the bitemporal documents table.
    """
    head = text[:3500]

    # Circular number
    circular_no = None
    if regulator == "RBI":
        m = _RBI_CIRCULAR_NO.search(head)
        if m:
            circular_no = f"RBI/{m.group(1)}/{m.group(2)}"
    else:
        m = _SEBI_CIRCULAR_NO.search(head)
        if m:
            circular_no = re.sub(r"\s+", "", m.group(1))

    # Auto document_id
    if not document_id:
        if circular_no:
            slug = circular_no.replace("/", "-").replace(" ", "")
            document_id = f"{regulator}-{slug}"
        else:
            h = hashlib.md5(text[:500].encode("utf-8", errors="ignore")).hexdigest()[:8]
            document_id = f"{regulator}-{h}"

    # Dates
    dates_info = extract_dates(text)

    # Title
    title = None
    m = _TITLE_PATTERN.search(head)
    if m:
        title = m.group(1).strip()[:200]
    if not title:
        for line in head.splitlines():
            line = line.strip()
            if len(line) > 15:
                title = line[:200]
                break

    # Doc type
    doc_type = "circular"
    head_lower = head.lower()
    for dtype, keywords in _DOC_TYPE_KEYWORDS.items():
        if any(kw in head_lower for kw in keywords):
            doc_type = dtype
            break

    # Supersessions
    supersessions = detect_supersessions(text, document_id)

    meta = {
        "document_id": document_id,
        "regulator": regulator,
        "circular_no": circular_no,
        "title": title,
        "doc_type": doc_type,
        "issue_date": dates_info["issue_date"],
        "effective_from": dates_info["effective_from"],
        "effective_date_inferred": dates_info["effective_date_inferred"],
        "date_confidence": dates_info["date_confidence"],
        "status": "active",
        "source_url": str(source_path),
        "supersessions": supersessions,
    }
    meta["meta_confidence"] = _compute_confidence(meta)
    return meta


if __name__ == "__main__":
    import json
    import sys
    from ingest.parse_pdf import pages_to_document_text, parse_pdf

    path = Path(sys.argv[1])
    regulator = sys.argv[2] if len(sys.argv) > 2 else "RBI"
    pages = parse_pdf(path)
    text = pages_to_document_text(pages)
    meta = extract_metadata(text, path, regulator)
    print(json.dumps(meta, indent=2, default=str))
