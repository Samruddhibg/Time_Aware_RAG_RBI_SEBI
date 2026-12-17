"""
routers/insights.py — F5 Analyst dashboard metrics, calibration histogram, and CSV export.
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.config import settings

router = APIRouter(prefix="/api/insights", tags=["insights"])

_CALIBRATION_PATH = (
    Path(__file__).resolve().parent.parent.parent / "eval" / "results" / "calibration.json"
)


@router.get("/summary")
async def insights_summary(request: Request):
    """Aggregate usage, quality, latency, calibration, and regulatory change feed."""
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        usage = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_queries,
                COUNT(*) FILTER (WHERE NOT COALESCE(refused, FALSE)) AS answered_queries,
                COUNT(*) FILTER (WHERE COALESCE(refused, FALSE)) AS refused_queries,
                COUNT(*) FILTER (WHERE COALESCE(lexical_empty, FALSE)) AS lexical_empty_queries,
                COUNT(*) FILTER (WHERE verification_status = 'verified') AS verified_answers,
                COUNT(*) FILTER (WHERE verification_status = 'partially_verified') AS partial_answers,
                COUNT(*) FILTER (WHERE verification_status = 'unverified') AS unverified_answers,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY retrieval_ms) AS retrieval_p50_ms,
                PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY retrieval_ms) AS retrieval_p95_ms,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ttft_ms) AS ttft_p50_ms,
                PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY ttft_ms) AS ttft_p95_ms,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY total_ms) AS total_p50_ms,
                PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY total_ms) AS total_p95_ms
            FROM query_log
            """
        )

        mode_split = await conn.fetch(
            """
            SELECT COALESCE(mode, 'current') AS mode, COUNT(*) AS count
            FROM query_log
            GROUP BY COALESCE(mode, 'current')
            ORDER BY count DESC
            """
        )

        daily_usage = await conn.fetch(
            """
            SELECT DATE(created_at) AS day,
                   COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE COALESCE(refused, FALSE)) AS refused
            FROM query_log
            GROUP BY DATE(created_at)
            ORDER BY day DESC
            LIMIT 14
            """
        )

        fb = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_feedback,
                COUNT(*) FILTER (WHERE rating = 1) AS thumbs_up,
                COUNT(*) FILTER (WHERE rating = -1) AS thumbs_down
            FROM feedback
            """
        )

        # Live similarity histogram from query_log
        sim_hist = await conn.fetch(
            """
            SELECT
                ROUND((FLOOR(best_sim * 10) / 10)::numeric, 1) AS bucket,
                COUNT(*) FILTER (WHERE NOT COALESCE(refused, FALSE)) AS answered,
                COUNT(*) FILTER (WHERE COALESCE(refused, FALSE)) AS refused
            FROM query_log
            WHERE best_sim IS NOT NULL
            GROUP BY 1
            ORDER BY 1
            """
        )

        # Regulatory change feed: circulars by month & recent supersessions
        docs_by_month = await conn.fetch(
            """
            SELECT TO_CHAR(DATE_TRUNC('month', COALESCE(effective_from, issue_date)), 'YYYY-MM') AS month,
                   regulator,
                   COUNT(*) AS count
            FROM documents
            WHERE COALESCE(effective_from, issue_date) IS NOT NULL
            GROUP BY 1, 2
            ORDER BY 1 DESC
            LIMIT 24
            """
        )

        recent_supersessions = await conn.fetch(
            """
            SELECT s.id, s.new_doc_id, s.old_doc_id, s.relation, s.verified,
                   nd.circular_no AS new_circular_no, nd.effective_from AS new_effective_from,
                   od.circular_no AS old_circular_no
            FROM supersessions s
            JOIN documents nd ON nd.document_id = s.new_doc_id
            JOIN documents od ON od.document_id = s.old_doc_id
            ORDER BY nd.effective_from DESC NULLS LAST, s.id DESC
            LIMIT 15
            """
        )

        corpus_stats = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_docs,
                COUNT(*) FILTER (WHERE status = 'active') AS active_docs,
                COUNT(*) FILTER (WHERE status = 'superseded') AS superseded_docs,
                COUNT(*) FILTER (WHERE status = 'withdrawn') AS withdrawn_docs,
                COUNT(DISTINCT COALESCE(lineage_id, document_id)) AS total_lineages
            FROM documents
            """
        )

        ob_stats = await conn.fetchrow(
            """
            SELECT COUNT(*) AS total_obligations,
                   COUNT(*) FILTER (WHERE verified) AS verified_obligations
            FROM obligations
            """
        )

    calibration_file = None
    if _CALIBRATION_PATH.exists():
        try:
            calibration_file = json.loads(_CALIBRATION_PATH.read_text(encoding="utf-8"))
        except Exception:
            calibration_file = None

    total_q = usage["total_queries"] or 0
    total_fb = fb["total_feedback"] or 0

    return {
        "usage": {
            "total_queries": total_q,
            "answered_queries": usage["answered_queries"] or 0,
            "refused_queries": usage["refused_queries"] or 0,
            "refusal_rate": round((usage["refused_queries"] or 0) / total_q, 4) if total_q else 0.0,
            "lexical_empty_rate": round((usage["lexical_empty_queries"] or 0) / total_q, 4) if total_q else 0.0,
            "mode_split": [dict(r) for r in mode_split],
            "daily": [
                {"day": str(r["day"]), "total": r["total"], "refused": r["refused"]}
                for r in reversed(daily_usage)
            ],
        },
        "quality": {
            "verified_answers": usage["verified_answers"] or 0,
            "partial_answers": usage["partial_answers"] or 0,
            "unverified_answers": usage["unverified_answers"] or 0,
            "total_feedback": total_fb,
            "thumbs_up": fb["thumbs_up"] or 0,
            "thumbs_down": fb["thumbs_down"] or 0,
            "thumbs_down_rate": round((fb["thumbs_down"] or 0) / total_fb, 4) if total_fb else 0.0,
        },
        "performance": {
            "retrieval_p50_ms": round(float(usage["retrieval_p50_ms"]), 1) if usage["retrieval_p50_ms"] is not None else None,
            "retrieval_p95_ms": round(float(usage["retrieval_p95_ms"]), 1) if usage["retrieval_p95_ms"] is not None else None,
            "ttft_p50_ms": round(float(usage["ttft_p50_ms"]), 1) if usage["ttft_p50_ms"] is not None else None,
            "ttft_p95_ms": round(float(usage["ttft_p95_ms"]), 1) if usage["ttft_p95_ms"] is not None else None,
            "total_p50_ms": round(float(usage["total_p50_ms"]), 1) if usage["total_p50_ms"] is not None else None,
            "total_p95_ms": round(float(usage["total_p95_ms"]), 1) if usage["total_p95_ms"] is not None else None,
        },
        "calibration": {
            "threshold": settings.min_sim_threshold,
            "live_histogram": [
                {"bucket": float(r["bucket"]), "answered": r["answered"], "refused": r["refused"]}
                for r in sim_hist
            ],
            "offline_calibration": calibration_file,
        },
        "regulatory_feed": {
            "corpus": dict(corpus_stats),
            "obligations": dict(ob_stats),
            "by_month": [dict(r) for r in docs_by_month],
            "recent_supersessions": [
                {
                    **dict(r),
                    "new_effective_from": str(r["new_effective_from"])
                    if r["new_effective_from"] is not None
                    else None,
                }
                for r in recent_supersessions
            ],
        },
    }


@router.get("/export")
async def export_csv(
    request: Request,
    table: str = Query(default="query_log", pattern="^(query_log|obligations|documents)$"),
):
    """Export query_log, obligations, or documents as CSV for Power BI / Excel."""
    pool = request.app.state.pool
    queries = {
        "query_log": (
            "SELECT id, question, mode, as_of_date, best_sim, lexical_empty, refused, "
            "verification_status, retrieval_ms, ttft_ms, total_ms, created_at "
            "FROM query_log ORDER BY id DESC LIMIT 5000"
        ),
        "obligations": (
            "SELECT id, doc_id, chunk_id, subject, kind, value_text, value_num, unit, "
            "applies_to, condition, effective_from, verified, created_at "
            "FROM obligations ORDER BY id DESC LIMIT 5000"
        ),
        "documents": (
            "SELECT document_id, regulator, circular_no, title, doc_type, issue_date, "
            "effective_from, effective_to, lineage_id, status, superseded_by, meta_confidence "
            "FROM documents ORDER BY regulator, effective_from DESC NULLS LAST"
        ),
    }
    if table not in queries:
        raise HTTPException(status_code=400, detail="Invalid export table")

    async with pool.acquire() as conn:
        rows = await conn.fetch(queries[table])

    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: str(v) if v is not None else "" for k, v in dict(r).items()})
    else:
        buf.write("no_rows\n")

    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="regtime_{table}.csv"'},
    )
