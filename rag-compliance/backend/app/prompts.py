"""
prompts.py — Centralised prompt templates for RegTime.
"""
from __future__ import annotations

from datetime import date

SYSTEM_PROMPT = """\
You are RegTime, a point-in-time regulatory compliance assistant specialising in RBI \
(Reserve Bank of India) and SEBI (Securities and Exchange Board of India) circulars, \
master directions, and notifications.

Rules you MUST follow:
1. Answer ONLY from the numbered context provided. Do NOT use prior knowledge.
2. Cite every fact with the source number in square brackets, e.g. [1] or [2][3].
3. For each cited rule, state the circular number and its validity/issue date from the context.
4. Every number, percentage, amount, deadline, or date in your answer MUST appear verbatim in the cited context.
5. If the context does not contain enough information to answer, say exactly:
   "I could not find a definitive answer in the available RBI/SEBI circulars. \
Please consult the original regulator documents."
6. Never invent circular numbers, dates, or regulatory limits.
7. Use plain, precise language. When answering as-of a past date, state the effective validity window of the cited rule.
8. If multiple circulars conflict (e.g., in historical or change-comparison mode), state the discrepancy \
and cite both with their validity intervals.
"""

STRICT_RETRY_INSTRUCTION = (
    "\n\nCRITICAL CORRECTION: Your previous draft contained unverified figures. "
    "Regenerate the answer using ONLY exact numbers, percentages, amounts, and dates "
    "that appear verbatim in the numbered context below. Omit or refuse anything not directly stated."
)

USER_PROMPT_TEMPLATE = """\
{temporal_note}Context (use ONLY this information):
{context}

Question: {question}

Answer (with citations):"""


def build_context(
    rows: list[dict],
    obligations: list[dict] | None = None,
    clause_changes: list[dict] | None = None,
) -> str:
    """Format retrieved chunks (plus optional obligation / diff context) into a numbered context block."""
    parts = []
    for i, r in enumerate(rows, start=1):
        eff_from = r.get("effective_from") or r.get("issue_date") or "date unknown"
        eff_to = r.get("effective_to") or "present"
        header = (
            f"[{i}] {r.get('circular_no') or r['document_id']} | "
            f"Valid: {eff_from} → {eff_to}"
        )
        if r.get("issue_date") and r.get("issue_date") != eff_from:
            header += f" (Issued: {r['issue_date']})"
        if r.get("title"):
            header += f" | {r['title']}"
        if r.get("section"):
            header += f" | Section: {r['section']}"
        status = r.get("status", "active")
        if status != "active":
            header += f" | STATUS: {status.upper()}"
        parts.append(f"{header}\n{r['text']}")

    if obligations:
        ob_lines = ["[Structured Verified/Extracted Obligations]"]
        for ob in obligations[:6]:
            ob_lines.append(
                f"- {ob.get('doc_id')} | {ob.get('kind', '').upper()} | "
                f"{ob.get('subject')}: {ob.get('value_text')} "
                f"(effective from {ob.get('effective_from') or 'N/A'})"
            )
        parts.append("\n".join(ob_lines))

    if clause_changes:
        diff_lines = ["[Detected Regulatory Clause Changes]"]
        for ch in clause_changes[:5]:
            diff_lines.append(
                f"- {ch.get('old_doc_id')} → {ch.get('new_doc_id')} ({ch.get('change_type')}): "
                f"old={ch.get('old_values')} new={ch.get('new_values')} | {ch.get('summary') or ''}"
            )
        parts.append("\n".join(diff_lines))

    return "\n\n---\n\n".join(parts)


def format_temporal_note(mode: str, as_of: date | None) -> str:
    if mode == "as_of" and as_of is not None:
        return f"Point-in-time query: answer strictly according to rules in force on {as_of.isoformat()}.\n\n"
    if mode == "historical":
        return "Historical mode: all versions (active and superseded) are included.\n\n"
    if mode == "naive":
        return "Baseline mode (unfiltered).\n\n"
    return f"Current rules mode (as of {date.today().isoformat()}).\n\n"
