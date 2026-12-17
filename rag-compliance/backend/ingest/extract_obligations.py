"""
ingest/extract_obligations.py — F3 Structured Obligation Extraction.

Extracts limits, thresholds, deadlines, reporting duties, and prohibitions from
chunks via the local LLM, then enforces the strict hallucination guard:
  reject any row whose `value_text` does not appear literally in the chunk text.

Usage:
    python -m ingest.extract_obligations --db-url postgresql://raguser:ragpass@localhost:5433/ragdb
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from loguru import logger
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import settings
from app.core.db import ensure_schema
from app.services.verifier import norm_figure

_ALLOWED_KINDS = {"limit", "threshold", "deadline", "reporting", "prohibition"}

_EXTRACT_SYSTEM = (
    "You are a regulatory compliance parser. Extract concrete quantitative limits, "
    "thresholds, deadlines, reporting requirements, or prohibitions from the passage. "
    "Return ONLY a JSON array of objects with keys: "
    "subject, kind (limit|threshold|deadline|reporting|prohibition), "
    "value_text (exact substring copied verbatim from passage), "
    "value_num (number or null), unit (string or null), "
    "applies_to (string or null), condition (string or null). "
    "If there are no concrete obligations, return []."
)


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def validate_obligation_row(row: dict[str, Any], chunk_text: str) -> dict[str, Any] | None:
    """
    Hallucination guard: reject any row whose value_text does not appear literally
    (case/whitespace-insensitive) in chunk_text.
    """
    if not isinstance(row, dict):
        return None
    subject = str(row.get("subject") or "").strip()
    kind = str(row.get("kind") or "").strip().lower()
    value_text = str(row.get("value_text") or "").strip()

    if not subject or not value_text or kind not in _ALLOWED_KINDS:
        return None

    chunk_norm = _norm_ws(chunk_text)
    val_norm = _norm_ws(value_text)
    if val_norm not in chunk_norm and norm_figure(value_text) not in norm_figure(chunk_text):
        return None

    value_num = row.get("value_num")
    if value_num is not None:
        try:
            value_num = float(value_num)
        except (TypeError, ValueError):
            value_num = None

    return {
        "subject": subject[:200],
        "kind": kind,
        "value_text": value_text[:200],
        "value_num": value_num,
        "unit": (str(row["unit"]).strip()[:60] if row.get("unit") else None),
        "applies_to": (str(row["applies_to"]).strip()[:120] if row.get("applies_to") else None),
        "condition": (str(row["condition"]).strip()[:300] if row.get("condition") else None),
    }


async def _extract_from_chunk(client: httpx.AsyncClient, text: str) -> list[dict[str, Any]]:
    payload = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {"role": "user", "content": f"Passage:\n{text[:1500]}\n\nJSON array:"},
        ],
        "temperature": 0.0,
        "max_tokens": 512,
        "stream": False,
    }
    resp = await client.post(
        f"{settings.llm_base_url.rstrip('/')}/chat/completions",
        json=payload,
        headers={"Authorization": f"Bearer {settings.llm_api_key}"},
        timeout=settings.llm_timeout,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", content, re.DOTALL)
        if not m:
            return []
        try:
            parsed = json.loads(m.group(0))
        except json.JSONDecodeError:
            return []

    if not isinstance(parsed, list):
        return []
    valid = []
    for item in parsed:
        cleaned = validate_obligation_row(item, text)
        if cleaned:
            valid.append(cleaned)
    return valid


async def extract_obligations(
    db_url: str,
    limit: int = 200,
) -> None:
    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=3)
    await ensure_schema(pool)

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id AS chunk_id, c.document_id, c.text,
                   COALESCE(d.effective_from, d.issue_date) AS effective_from
            FROM chunks c
            JOIN documents d ON d.document_id = c.document_id
            WHERE c.text ~ '\\d'
              AND NOT EXISTS (SELECT 1 FROM obligations o WHERE o.chunk_id = c.id)
            ORDER BY c.id
            LIMIT $1
            """,
            limit,
        )

    logger.info(f"Extracting obligations from {len(rows)} numeric chunks...")
    inserted = 0
    async with httpx.AsyncClient() as client:
        for r in tqdm(rows, desc="Extracting obligations"):
            try:
                obs = await _extract_from_chunk(client, r["text"])
            except Exception as exc:
                logger.warning(f"Chunk {r['chunk_id']} extraction failed: {exc}")
                continue

            if not obs:
                continue

            async with pool.acquire() as conn:
                for ob in obs:
                    res = await conn.execute(
                        """
                        INSERT INTO obligations (
                            chunk_id, doc_id, subject, kind, value_text, value_num,
                            unit, applies_to, condition, effective_from, verified
                        )
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,FALSE)
                        ON CONFLICT (chunk_id, subject, value_text) DO NOTHING
                        """,
                        r["chunk_id"],
                        r["document_id"],
                        ob["subject"],
                        ob["kind"],
                        ob["value_text"],
                        ob["value_num"],
                        ob["unit"],
                        ob["applies_to"],
                        ob["condition"],
                        r["effective_from"],
                    )
                    if res.endswith("1"):
                        inserted += 1

    await pool.close()
    logger.success(f"Obligation extraction complete: {inserted} rows inserted (unverified queue)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract F3 structured obligations from chunks")
    parser.add_argument("--db-url", default=settings.database_url)
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    asyncio.run(extract_obligations(args.db_url, args.limit))
