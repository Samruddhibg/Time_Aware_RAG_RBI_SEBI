"""
services/verifier.py — F4 Citation & Figure Verifier.

Checks every numeric figure, percentage, currency amount (Rs./INR/lakh/crore),
and year in the generated answer against the cited source chunks (or all
retrieved chunks when a sentence lacks an inline citation).
"""
from __future__ import annotations

import re
from typing import Any

# Matches currency amounts, percentages, numbers with optional units
NUM_RE = re.compile(
    r"(?:Rs\.?\s?|INR\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|lakh|lakhs|crore|crores)?",
    re.IGNORECASE,
)

# Inline citation references like [1], [2][3]
_CITE_REF_RE = re.compile(r"\[(\d+)\]")

# Sentence splitter (avoids splitting inside decimals like 11.5%)
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)\.(?!\d)\s+|\n+")


def norm_figure(s: str) -> str:
    """Normalize whitespace, commas, currency prefix, and casing for comparison."""
    cleaned = s.lower()
    cleaned = re.sub(r"\b(?:rs\.?|inr)\b", "", cleaned)
    cleaned = re.sub(r"\bpercent\b", "%", cleaned)
    cleaned = re.sub(r"\blakhs\b", "lakh", cleaned)
    cleaned = re.sub(r"\bcrores\b", "crore", cleaned)
    cleaned = re.sub(r"[\s,]+", "", cleaned)
    return cleaned.strip(".")


def extract_figures(text: str) -> list[str]:
    """Extract numeric/currency/percentage figures from text, skipping citation indices [1]."""
    # Strip [1], [2] citation markers before scanning numbers
    stripped = _CITE_REF_RE.sub(" ", text)
    raw = [m.strip() for m in NUM_RE.findall(stripped)]
    # Deduplicate while preserving order; ignore empty or single-digit trivial list bullets
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        n = norm_figure(item)
        if not n or n in seen:
            continue
        seen.add(n)
        out.append(item)
    return out


def _build_source_blob(chunks: list[dict[str, Any]]) -> str:
    parts = []
    for c in chunks:
        parts.append(str(c.get("text") or ""))
        if c.get("circular_no"):
            parts.append(str(c["circular_no"]))
        if c.get("issue_date"):
            parts.append(str(c["issue_date"]))
        if c.get("effective_from"):
            parts.append(str(c["effective_from"]))
        if c.get("effective_to"):
            parts.append(str(c["effective_to"]))
    return norm_figure(" ".join(parts))


def verify_answer(
    answer: str,
    retrieved_chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Verify every figure in `answer` against its cited chunks (or all retrieved chunks).

    Returns:
        {
            "ok": bool,
            "status": "verified" | "partially_verified" | "unverified",
            "checked_figures": list[str],
            "unverified": list[str],
            "sentence_details": list[dict],
        }
    """
    if not answer or not answer.strip():
        return {
            "ok": True,
            "status": "verified",
            "checked_figures": [],
            "unverified": [],
            "sentence_details": [],
        }

    all_blob = _build_source_blob(retrieved_chunks)
    checked_figures: list[str] = []
    unverified: list[str] = []
    sentence_details: list[dict[str, Any]] = []

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(answer) if s.strip()]
    for sent in sentences:
        figs = extract_figures(sent)
        if not figs:
            continue

        # Identify which chunks this sentence cites
        cited_indices = [int(idx) for idx in _CITE_REF_RE.findall(sent)]
        valid_cited = [
            retrieved_chunks[idx - 1]
            for idx in cited_indices
            if 1 <= idx <= len(retrieved_chunks)
        ]

        if valid_cited:
            target_blob = _build_source_blob(valid_cited)
        else:
            target_blob = all_blob

        sent_bad: list[str] = []
        for fig in figs:
            checked_figures.append(fig)
            n_fig = norm_figure(fig)
            # Check exact normalized substring or bare digits when unit attached
            bare_num = re.sub(r"[^0-9.]", "", n_fig)
            found = (n_fig in target_blob) or (
                len(bare_num) >= 2 and bare_num in target_blob
            )
            if not found:
                sent_bad.append(fig)
                if fig not in unverified:
                    unverified.append(fig)

        sentence_details.append(
            {
                "sentence": sent,
                "cited_indices": cited_indices,
                "figures": figs,
                "unverified": sent_bad,
            }
        )

    if not unverified:
        status = "verified"
    elif len(unverified) < len(checked_figures):
        status = "partially_verified"
    else:
        status = "unverified"

    return {
        "ok": len(unverified) == 0,
        "status": status,
        "checked_figures": checked_figures,
        "unverified": unverified,
        "sentence_details": sentence_details,
    }
