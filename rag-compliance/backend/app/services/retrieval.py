"""
services/retrieval.py — Bitemporal hybrid retrieval (pgvector HNSW + websearch_to_tsquery FTS),
RRF fusion, and cross-encoder reranking.
"""
from __future__ import annotations

import time
from datetime import date
from typing import Any

import asyncpg
from loguru import logger

from app.core.config import settings
from app.services.embedder import embedder
from app.services.reranker import reranker
from app.services.temporal import QueryMode

# ── SQL Queries ───────────────────────────────────────────────────────────────

_SELECT_COLS = """
    c.id,
    c.document_id,
    c.chunk_index,
    c.section,
    c.text,
    c.token_count,
    d.circular_no,
    d.title,
    d.issue_date,
    d.effective_from,
    d.effective_to,
    d.lineage_id,
    d.status
"""

_AS_OF_WHERE = """
    COALESCE(d.effective_from, d.effective_date, d.issue_date) <= $2
    AND (d.effective_to IS NULL OR d.effective_to > $2)
    AND d.status <> 'withdrawn'
"""

_DENSE_SQL_AS_OF = f"""
SELECT {_SELECT_COLS},
    1 - (c.embedding <=> $1::vector) AS similarity
FROM chunks c
JOIN documents d ON d.document_id = c.document_id
WHERE {_AS_OF_WHERE}
ORDER BY c.embedding <=> $1::vector
LIMIT $3
"""

_DENSE_SQL_ALL = f"""
SELECT {_SELECT_COLS},
    1 - (c.embedding <=> $1::vector) AS similarity
FROM chunks c
JOIN documents d ON d.document_id = c.document_id
ORDER BY c.embedding <=> $1::vector
LIMIT $2
"""

_LEXICAL_SQL_AS_OF = f"""
SELECT {_SELECT_COLS},
    ts_rank_cd(c.tsv, q) AS lex_score,
    1 - (c.embedding <=> $3::vector) AS similarity
FROM chunks c
JOIN documents d ON d.document_id = c.document_id,
     websearch_to_tsquery('english', $1) q
WHERE c.tsv @@ q
  AND {_AS_OF_WHERE}
ORDER BY lex_score DESC
LIMIT $4
"""

_LEXICAL_SQL_ALL = f"""
SELECT {_SELECT_COLS},
    ts_rank_cd(c.tsv, q) AS lex_score,
    1 - (c.embedding <=> $2::vector) AS similarity
FROM chunks c
JOIN documents d ON d.document_id = c.document_id,
     websearch_to_tsquery('english', $1) q
WHERE c.tsv @@ q
ORDER BY lex_score DESC
LIMIT $3
"""


# ── RRF fusion ────────────────────────────────────────────────────────────────

def _rrf(*ranked_lists: list[int], k: int = 60) -> list[int]:
    scores: dict[int, float] = {}
    for lst in ranked_lists:
        for rank, doc_id in enumerate(lst):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.keys(), key=lambda x: scores[x], reverse=True)


def _format_chunk(r: asyncpg.Record) -> dict[str, Any]:
    issue_date = r["issue_date"]
    eff_from = r["effective_from"] or issue_date
    eff_to = r["effective_to"]
    sim = float(r.get("similarity") or 0.0)
    return {
        "chunk_id": r["id"],
        "document_id": r["document_id"],
        "circular_no": r.get("circular_no"),
        "title": r.get("title"),
        "section": r.get("section"),
        "text": r["text"],
        "token_count": r.get("token_count"),
        "issue_date": str(issue_date) if issue_date else None,
        "effective_from": str(eff_from) if eff_from else None,
        "effective_to": str(eff_to) if eff_to else None,
        "lineage_id": r.get("lineage_id"),
        "status": r.get("status", "active"),
        "similarity": round(sim, 4),
        "snippet": r["text"][:300],
    }


async def retrieve_with_meta(
    pool: asyncpg.Pool,
    question: str,
    historical: bool = False,
    mode: QueryMode | None = None,
    as_of: date | None = None,
    top_k_dense: int | None = None,
    top_k_lexical: int | None = None,
    top_k_rerank: int | None = None,
    use_hybrid: bool = True,
    use_reranker: bool | None = None,
) -> dict[str, Any]:
    """
    Execute bitemporal hybrid retrieval + optional cross-encoder reranking.
    Returns dict with chunks, best_sim, retrieval_ms, lexical_empty, mode, as_of.
    """
    kd = top_k_dense or settings.top_k_dense
    kl = top_k_lexical or settings.top_k_lexical
    kr = top_k_rerank or settings.top_k_rerank
    apply_reranker = settings.use_reranker if use_reranker is None else use_reranker

    # Determine temporal filter
    effective_mode = mode or ("historical" if historical else ("as_of" if as_of else "current"))
    filter_date: date | None = None
    if effective_mode in ("current", "as_of"):
        filter_date = as_of or date.today()

    t0 = time.perf_counter()

    # 1. Embed query (with BGE instruction prefix)
    qvec = await embedder.aencode_query(question)
    vec_str = "[" + ",".join(str(v) for v in qvec) + "]"

    async with pool.acquire() as conn:
        if filter_date is not None:
            dense_rows = await conn.fetch(_DENSE_SQL_AS_OF, vec_str, filter_date, kd)
            lexical_rows = (
                await conn.fetch(_LEXICAL_SQL_AS_OF, question, filter_date, vec_str, kl)
                if use_hybrid
                else []
            )
        else:
            dense_rows = await conn.fetch(_DENSE_SQL_ALL, vec_str, kd)
            lexical_rows = (
                await conn.fetch(_LEXICAL_SQL_ALL, question, vec_str, kl)
                if use_hybrid
                else []
            )

    dense_ids = [r["id"] for r in dense_rows]
    lexical_ids = [r["id"] for r in lexical_rows]
    lexical_empty = use_hybrid and (len(lexical_rows) == 0)

    # 2. RRF fusion (keep up to rerank_candidates for cross-encoder)
    n_candidates = max(kr, settings.rerank_candidates) if apply_reranker else kr
    if use_hybrid and lexical_ids:
        fused_ids = _rrf(dense_ids, lexical_ids)[:n_candidates]
    else:
        fused_ids = dense_ids[:n_candidates]

    row_lookup: dict[int, asyncpg.Record] = {}
    for r in dense_rows:
        row_lookup[r["id"]] = r
    for r in lexical_rows:
        if r["id"] not in row_lookup:
            row_lookup[r["id"]] = r

    candidates = [_format_chunk(row_lookup[cid]) for cid in fused_ids if cid in row_lookup]

    # Best dense similarity before reranking (used for calibrated refusal gate)
    best_sim = max((float(r["similarity"] or 0.0) for r in dense_rows), default=0.0)
    if candidates and best_sim == 0.0:
        best_sim = max(c["similarity"] for c in candidates)

    # 3. Cross-encoder reranking
    if apply_reranker and candidates:
        chunks = await reranker.arerank(question, candidates, top_k=kr)
    else:
        chunks = candidates[:kr]

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    logger.info(
        f"Retrieval [{effective_mode} as_of={filter_date}]: "
        f"dense={len(dense_rows)} lexical={len(lexical_rows)} (empty={lexical_empty}) "
        f"final={len(chunks)} best_sim={best_sim:.3f} {elapsed_ms}ms"
    )
    return {
        "chunks": chunks,
        "best_sim": best_sim,
        "retrieval_ms": elapsed_ms,
        "lexical_empty": lexical_empty,
        "mode": effective_mode,
        "as_of": filter_date,
    }


async def retrieve(
    pool: asyncpg.Pool,
    question: str,
    historical: bool = False,
    top_k_dense: int | None = None,
    top_k_lexical: int | None = None,
    top_k_rerank: int | None = None,
    mode: QueryMode | None = None,
    as_of: date | None = None,
    use_hybrid: bool = True,
    use_reranker: bool | None = None,
) -> tuple[list[dict[str, Any]], float, int]:
    """Backward-compatible 3-tuple wrapper returning (chunks, best_sim, retrieval_ms)."""
    res = await retrieve_with_meta(
        pool,
        question,
        historical=historical,
        mode=mode,
        as_of=as_of,
        top_k_dense=top_k_dense,
        top_k_lexical=top_k_lexical,
        top_k_rerank=top_k_rerank,
        use_hybrid=use_hybrid,
        use_reranker=use_reranker,
    )
    return res["chunks"], res["best_sim"], res["retrieval_ms"]
