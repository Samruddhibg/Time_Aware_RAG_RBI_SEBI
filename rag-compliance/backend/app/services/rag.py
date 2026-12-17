"""
services/rag.py — Orchestration: temporal parse -> retrieve -> obligation/diff enrich ->
stream LLM -> F4 figure verify (+ optional single retry) -> log.
"""
from __future__ import annotations

import time
from datetime import date
from typing import Any, AsyncIterator

import asyncpg
from loguru import logger

from app.core.config import settings
from app.prompts import (
    STRICT_RETRY_INSTRUCTION,
    SYSTEM_PROMPT,
    USER_PROMPT_TEMPLATE,
    build_context,
    format_temporal_note,
)
from app.services.llm import complete, stream_completion
from app.services.retrieval import retrieve_with_meta
from app.services.temporal import (
    QueryMode,
    is_change_query,
    is_numeric_query,
    resolve_temporal_params,
)
from app.services.verifier import verify_answer

_LOG_INSERT = """
INSERT INTO query_log (
    question, historical, mode, as_of_date, chunk_ids, best_sim, lexical_empty,
    refused, verification_status, unverified_figures, retrieval_ms, ttft_ms, total_ms, answer
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING id
"""

_REFUSAL_MSG = (
    "I could not find a definitive answer in the available RBI/SEBI circulars. "
    "Please consult the original regulator documents."
)


async def _fetch_matching_obligations(
    pool: asyncpg.Pool,
    chunk_ids: list[int],
    as_of: date | None,
) -> list[dict[str, Any]]:
    if not chunk_ids:
        return []
    try:
        async with pool.acquire() as conn:
            if as_of is not None:
                rows = await conn.fetch(
                    """
                    SELECT o.doc_id, o.subject, o.kind, o.value_text, o.unit,
                           o.applies_to, o.condition, o.effective_from, o.verified
                    FROM obligations o
                    JOIN documents d ON d.document_id = o.doc_id
                    WHERE o.chunk_id = ANY($1::bigint[])
                      AND COALESCE(d.effective_from, d.issue_date) <= $2
                      AND (d.effective_to IS NULL OR d.effective_to > $2)
                    ORDER BY o.verified DESC, o.id
                    LIMIT 8
                    """,
                    chunk_ids,
                    as_of,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT doc_id, subject, kind, value_text, unit,
                           applies_to, condition, effective_from, verified
                    FROM obligations
                    WHERE chunk_id = ANY($1::bigint[])
                    ORDER BY verified DESC, id
                    LIMIT 8
                    """,
                    chunk_ids,
                )
        return [dict(r) for r in rows]
    except Exception:
        return []


async def _fetch_matching_changes(
    pool: asyncpg.Pool,
    doc_ids: list[str],
) -> list[dict[str, Any]]:
    if not doc_ids:
        return []
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT old_doc_id, new_doc_id, change_type, old_values, new_values, summary
                FROM clause_changes
                WHERE (old_doc_id = ANY($1::text[]) OR new_doc_id = ANY($1::text[]))
                  AND change_type IN ('modified', 'added', 'removed')
                ORDER BY CASE change_type WHEN 'modified' THEN 0 ELSE 1 END, id
                LIMIT 6
                """,
                doc_ids,
            )
        return [dict(r) for r in rows]
    except Exception:
        return []


async def rag_stream(
    pool: asyncpg.Pool,
    question: str,
    historical: bool = False,
    mode: QueryMode | None = None,
    as_of: date | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """
    Async generator yielding SSE events:
        {"type": "sources",      "data": [...]}
        {"type": "token",        "data": "..."}
        {"type": "replace",      "data": "..."}      (if verifier triggers retry)
        {"type": "verification", "data": {...}}
        {"type": "done",         "data": {...}}
        {"type": "error",        "data": "..."}
    """
    t_start = time.perf_counter()

    try:
        # ── 1. Resolve temporal mode & as_of date ─────────────────────────────
        resolved_mode, resolved_as_of = resolve_temporal_params(
            question, historical=historical, mode=mode, as_of=as_of
        )

        # ── 2. Retrieve ───────────────────────────────────────────────────────
        ret = await retrieve_with_meta(
            pool,
            question,
            historical=(resolved_mode in ("historical", "naive")),
            mode=resolved_mode,
            as_of=resolved_as_of,
        )
        chunks = ret["chunks"]
        best_sim = ret["best_sim"]
        retrieval_ms = ret["retrieval_ms"]
        lexical_empty = ret["lexical_empty"]

        # ── 3. Refusal gate ───────────────────────────────────────────────────
        refused = not chunks or best_sim < settings.min_sim_threshold

        # Always emit sources first
        yield {"type": "sources", "data": chunks}

        if refused:
            logger.info(f"Refusing: best_sim={best_sim:.3f} chunks={len(chunks)}")
            total_ms = int((time.perf_counter() - t_start) * 1000)
            query_id = await _log(
                pool,
                question=question,
                historical=(resolved_mode == "historical"),
                mode=resolved_mode,
                as_of_date=resolved_as_of,
                chunk_ids=[c["chunk_id"] for c in chunks],
                best_sim=best_sim,
                lexical_empty=lexical_empty,
                refused=True,
                verification_status="not_checked",
                unverified_figures=[],
                retrieval_ms=retrieval_ms,
                ttft_ms=None,
                total_ms=total_ms,
                answer=_REFUSAL_MSG,
            )
            yield {"type": "token", "data": _REFUSAL_MSG}
            yield {
                "type": "verification",
                "data": {"ok": True, "status": "not_checked", "checked_figures": [], "unverified": []},
            }
            yield {
                "type": "done",
                "data": {
                    "query_id": query_id,
                    "refused": True,
                    "mode": resolved_mode,
                    "as_of": str(resolved_as_of) if resolved_as_of else None,
                    "verification_status": "not_checked",
                    "retrieval_ms": retrieval_ms,
                    "total_ms": total_ms,
                },
            }
            return

        # ── 4. Enrich with obligations & clause diffs if relevant ─────────────
        chunk_ids = [c["chunk_id"] for c in chunks]
        doc_ids = list({c["document_id"] for c in chunks})
        obligations = (
            await _fetch_matching_obligations(pool, chunk_ids, resolved_as_of)
            if is_numeric_query(question)
            else []
        )
        clause_changes = (
            await _fetch_matching_changes(pool, doc_ids)
            if is_change_query(question)
            else []
        )

        # ── 5. Build prompt & stream LLM ──────────────────────────────────────
        context = build_context(
            chunks, obligations=obligations, clause_changes=clause_changes
        )
        temporal_note = format_temporal_note(resolved_mode, resolved_as_of)
        user_prompt = USER_PROMPT_TEMPLATE.format(
            temporal_note=temporal_note,
            context=context,
            question=question,
        )

        tokens: list[str] = []
        ttft_ms: int | None = None

        async for token in stream_completion(SYSTEM_PROMPT, user_prompt):
            if ttft_ms is None:
                ttft_ms = int((time.perf_counter() - t_start) * 1000)
            tokens.append(token)
            yield {"type": "token", "data": token}

        answer = "".join(tokens)

        # Prompt-level refusal check
        prompt_refused = "could not find a definitive answer" in answer.lower()

        # ── 6. F4 Figure Verifier (+ optional single retry) ───────────────────
        verification = verify_answer(answer, chunks)
        if (
            not verification["ok"]
            and not prompt_refused
            and settings.enable_verifier_retry
            and not answer.startswith("[LLM error")
        ):
            logger.info(
                f"Verifier flagged unverified figures {verification['unverified']} — regenerating once"
            )
            retry_answer = await complete(
                SYSTEM_PROMPT + STRICT_RETRY_INSTRUCTION, user_prompt
            )
            if retry_answer and not retry_answer.startswith("[LLM error"):
                retry_verif = verify_answer(retry_answer, chunks)
                if len(retry_verif["unverified"]) <= len(verification["unverified"]):
                    answer = retry_answer
                    verification = retry_verif
                    prompt_refused = "could not find a definitive answer" in answer.lower()
                    yield {"type": "replace", "data": answer}

        total_ms = int((time.perf_counter() - t_start) * 1000)

        yield {
            "type": "verification",
            "data": {
                "ok": verification["ok"],
                "status": verification["status"],
                "checked_figures": verification["checked_figures"],
                "unverified": verification["unverified"],
            },
        }

        # ── 7. Log ────────────────────────────────────────────────────────────
        query_id = await _log(
            pool,
            question=question,
            historical=(resolved_mode == "historical"),
            mode=resolved_mode,
            as_of_date=resolved_as_of,
            chunk_ids=chunk_ids,
            best_sim=best_sim,
            lexical_empty=lexical_empty,
            refused=prompt_refused,
            verification_status=verification["status"],
            unverified_figures=verification["unverified"],
            retrieval_ms=retrieval_ms,
            ttft_ms=ttft_ms,
            total_ms=total_ms,
            answer=answer,
        )

        yield {
            "type": "done",
            "data": {
                "query_id": query_id,
                "refused": prompt_refused,
                "mode": resolved_mode,
                "as_of": str(resolved_as_of) if resolved_as_of else None,
                "verification_status": verification["status"],
                "unverified_figures": verification["unverified"],
                "retrieval_ms": retrieval_ms,
                "ttft_ms": ttft_ms,
                "total_ms": total_ms,
            },
        }

    except Exception as exc:
        logger.exception("rag_stream error")
        yield {"type": "error", "data": str(exc)}


async def _log(
    pool: asyncpg.Pool,
    *,
    question: str,
    historical: bool,
    mode: str,
    as_of_date: date | None,
    chunk_ids: list[int],
    best_sim: float,
    lexical_empty: bool,
    refused: bool,
    verification_status: str,
    unverified_figures: list[str],
    retrieval_ms: int,
    ttft_ms: int | None,
    total_ms: int,
    answer: str,
) -> int:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            _LOG_INSERT,
            question,
            historical,
            mode,
            as_of_date,
            chunk_ids,
            best_sim,
            lexical_empty,
            refused,
            verification_status,
            unverified_figures,
            retrieval_ms,
            ttft_ms,
            total_ms,
            answer,
        )
    return row["id"]
