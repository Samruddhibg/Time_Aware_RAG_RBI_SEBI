"""
ingest/diff_engine.py — F2 Clause-level change diff across supersession pairs.

Aligns chunks between (old_doc, new_doc) using cosine similarity, classifies
added / removed / modified / unchanged, extracts numeric/date deltas, generates
a grounded LLM summary from only the two aligned chunks, verifies figures with
F4's verifier, and stores results in `clause_changes`.

Usage:
    python -m ingest.diff_engine
    python -m ingest.diff_engine --no-llm   # fast alignment + value diff without LLM
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import sys
from pathlib import Path
from typing import Any

import asyncpg
import numpy as np
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import settings
from app.core.db import _init_connection, ensure_schema
from app.services.llm import complete
from app.services.verifier import extract_figures, verify_answer

_DIFF_SYSTEM = (
    "You are a regulatory diff analyst. Given an OLD clause and a NEW clause from "
    "two versions of an RBI/SEBI regulation, write 1-2 concise sentences describing "
    "ONLY the concrete differences (numbers, limits, dates, duties). "
    "Do NOT invent any figures or facts not present in the two passages."
)

_DIFF_USER = """OLD ({old_doc_id}):
{old_text}

NEW ({new_doc_id}):
{new_text}

Describe what changed concisely:"""


async def _summarize_pair(
    old_doc_id: str,
    new_doc_id: str,
    old_text: str,
    new_text: str,
    use_llm: bool = True,
) -> str:
    old_nums = extract_figures(old_text)
    new_nums = extract_figures(new_text)
    fallback = (
        f"Updated wording from {old_doc_id} to {new_doc_id}. "
        f"Old figures: {', '.join(old_nums) or 'none'}; "
        f"New figures: {', '.join(new_nums) or 'none'}."
    )
    if not use_llm:
        return fallback

    try:
        summary = await complete(
            _DIFF_SYSTEM,
            _DIFF_USER.format(
                old_doc_id=old_doc_id,
                new_doc_id=new_doc_id,
                old_text=old_text[:1200],
                new_text=new_text[:1200],
            ),
        )
        if not summary or summary.startswith("[LLM error"):
            return fallback
        verif = verify_answer(
            summary,
            [{"text": old_text}, {"text": new_text}],
        )
        if not verif["ok"]:
            return fallback
        return summary.strip()
    except Exception as exc:
        logger.warning(f"Diff summary LLM failed: {type(exc).__name__}: {exc}")
        return fallback


def _as_vec(val: Any) -> list[float] | np.ndarray:
    if isinstance(val, str):
        return [float(x) for x in val.strip("[] ").replace(",", " ").split() if x]
    return val


def align_chunks_for_pair(
    old_chunks: list[dict[str, Any]],
    new_chunks: list[dict[str, Any]],
    sim_threshold: float = 0.80,
) -> list[dict[str, Any]]:
    """
    Pure alignment helper (also testable without DB).
    Each chunk dict needs: id, text, embedding (list[float] or np.ndarray).
    """
    if not new_chunks and not old_chunks:
        return []

    records: list[dict[str, Any]] = []
    matched_old_ids: set[int] = set()

    if old_chunks:
        old_mat = np.array([_as_vec(c["embedding"]) for c in old_chunks], dtype=np.float32)
        # Normalize safely
        old_norms = np.linalg.norm(old_mat, axis=1, keepdims=True) + 1e-12
        old_mat = old_mat / old_norms
    else:
        old_mat = np.zeros((0, 1), dtype=np.float32)

    for n in new_chunks:
        if len(old_chunks) == 0:
            records.append(
                {
                    "old_chunk": None,
                    "new_chunk": n,
                    "change_type": "added",
                    "similarity": 0.0,
                    "old_values": [],
                    "new_values": extract_figures(n["text"]),
                }
            )
            continue

        n_vec = np.array(_as_vec(n["embedding"]), dtype=np.float32)
        n_vec = n_vec / (np.linalg.norm(n_vec) + 1e-12)
        sims = old_mat @ n_vec
        best_idx = int(np.argmax(sims))
        best_sim = float(sims[best_idx])
        best_old = old_chunks[best_idx]

        if best_sim < sim_threshold:
            records.append(
                {
                    "old_chunk": None,
                    "new_chunk": n,
                    "change_type": "added",
                    "similarity": round(best_sim, 4),
                    "old_values": [],
                    "new_values": extract_figures(n["text"]),
                }
            )
            continue

        matched_old_ids.add(best_old["id"])
        ratio = difflib.SequenceMatcher(None, best_old["text"], n["text"]).ratio()
        change_type = "modified" if ratio < 0.98 else "unchanged"
        records.append(
            {
                "old_chunk": best_old,
                "new_chunk": n,
                "change_type": change_type,
                "similarity": round(best_sim, 4),
                "old_values": extract_figures(best_old["text"]),
                "new_values": extract_figures(n["text"]),
            }
        )

    for o in old_chunks:
        if o["id"] not in matched_old_ids:
            records.append(
                {
                    "old_chunk": o,
                    "new_chunk": None,
                    "change_type": "removed",
                    "similarity": 0.0,
                    "old_values": extract_figures(o["text"]),
                    "new_values": [],
                }
            )

    return records


async def compute_diffs_for_all_pairs(
    pool: asyncpg.Pool,
    use_llm: bool = True,
    lineage_filter: str | None = None,
) -> int:
    """Compute and persist clause_changes for all supersession pairs."""
    async with pool.acquire() as conn:
        query = """
            SELECT s.old_doc_id, s.new_doc_id, s.relation,
                   COALESCE(n.lineage_id, o.lineage_id, o.document_id) AS lineage_id
            FROM supersessions s
            JOIN documents o ON o.document_id = s.old_doc_id
            JOIN documents n ON n.document_id = s.new_doc_id
            WHERE s.relation IN ('supersedes', 'withdraws', 'amends')
        """
        params: list[Any] = []
        if lineage_filter:
            query += " AND (n.lineage_id = $1 OR o.lineage_id = $1)"
            params.append(lineage_filter)
        pairs = await conn.fetch(query, *params)

    total_written = 0
    for p in pairs:
        old_doc_id = p["old_doc_id"]
        new_doc_id = p["new_doc_id"]
        lineage_id = p["lineage_id"]

        async with pool.acquire() as conn:
            old_rows = await conn.fetch(
                "SELECT id, chunk_index, section, text, embedding FROM chunks "
                "WHERE document_id = $1 ORDER BY chunk_index",
                old_doc_id,
            )
            new_rows = await conn.fetch(
                "SELECT id, chunk_index, section, text, embedding FROM chunks "
                "WHERE document_id = $1 ORDER BY chunk_index",
                new_doc_id,
            )
            old_chunks = [dict(r) for r in old_rows]
            new_chunks = [dict(r) for r in new_rows]

            aligned = align_chunks_for_pair(old_chunks, new_chunks)
            # Replace existing rows for this pair
            await conn.execute(
                "DELETE FROM clause_changes WHERE old_doc_id = $1 AND new_doc_id = $2",
                old_doc_id,
                new_doc_id,
            )

            for item in aligned:
                summary = None
                if item["change_type"] == "modified":
                    summary = await _summarize_pair(
                        old_doc_id,
                        new_doc_id,
                        item["old_chunk"]["text"],
                        item["new_chunk"]["text"],
                        use_llm=use_llm,
                    )
                elif item["change_type"] == "added":
                    summary = f"Added in {new_doc_id}: {', '.join(item['new_values']) or 'new clause'}."
                elif item["change_type"] == "removed":
                    summary = f"Removed from {old_doc_id}: {', '.join(item['old_values']) or 'prior clause'}."

                await conn.execute(
                    """
                    INSERT INTO clause_changes (
                        lineage_id, old_doc_id, new_doc_id, old_chunk_id, new_chunk_id,
                        change_type, similarity, old_values, new_values, summary
                    )
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    """,
                    lineage_id,
                    old_doc_id,
                    new_doc_id,
                    item["old_chunk"]["id"] if item["old_chunk"] else None,
                    item["new_chunk"]["id"] if item["new_chunk"] else None,
                    item["change_type"],
                    item["similarity"],
                    item["old_values"],
                    item["new_values"],
                    summary,
                )
                total_written += 1

        logger.info(f"Computed {len(aligned)} clause_changes for {old_doc_id} -> {new_doc_id}")

    return total_written


async def main(db_url: str, use_llm: bool, lineage: str | None) -> None:
    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=3, init=_init_connection)
    await ensure_schema(pool)
    count = await compute_diffs_for_all_pairs(pool, use_llm=use_llm, lineage_filter=lineage)
    await pool.close()
    logger.success(f"Done. Stored {count} clause_changes rows.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compute F2 clause diffs across supersession pairs")
    parser.add_argument("--db-url", default=settings.database_url)
    parser.add_argument("--no-llm", action="store_true")
    parser.add_argument("--lineage", default=None)
    args = parser.parse_args()
    asyncio.run(main(args.db_url, use_llm=not args.no_llm, lineage=args.lineage))
