"""
eval/calibrate_threshold.py — Calibrate MIN_SIM_THRESHOLD from best_sim scores
on answerable vs unanswerable queries by maximizing F1.

Outputs `eval/results/calibration.json` (used by /insights calibration chart).

Usage:
    python -m eval.calibrate_threshold \
        --answerable eval/test_queries.jsonl \
        --unanswerable eval/unanswerable.jsonl \
        --db-url postgresql://raguser:ragpass@localhost:5433/ragdb
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.core.config import settings
from app.services.retrieval import retrieve
from eval.metrics import refusal_metrics


def find_optimal_threshold(
    ans_sims: list[float],
    unans_sims: list[float],
) -> dict:
    """Sweep thresholds in [0.10, 0.90] and pick the threshold maximizing refusal F1."""
    best_thresh = settings.min_sim_threshold
    best_f1 = -1.0
    sweep = []

    for step in range(10, 91, 2):
        thresh = round(step / 100.0, 2)
        records = [
            {"should_refuse": False, "refused": s < thresh} for s in ans_sims
        ] + [
            {"should_refuse": True, "refused": s < thresh} for s in unans_sims
        ]
        m = refusal_metrics(records)
        sweep.append({"threshold": thresh, **m})
        if m["refusal_f1"] > best_f1:
            best_f1 = m["refusal_f1"]
            best_thresh = thresh

    # Build histogram buckets [0.0, 0.1, ..., 1.0]
    buckets = []
    for b in range(0, 10):
        lo = round(b / 10.0, 1)
        hi = round((b + 1) / 10.0, 1)
        buckets.append(
            {
                "bucket": f"{lo:.1f}-{hi:.1f}",
                "lo": lo,
                "answerable": sum(1 for s in ans_sims if lo <= s < hi or (b == 9 and s >= 1.0)),
                "unanswerable": sum(1 for s in unans_sims if lo <= s < hi or (b == 9 and s >= 1.0)),
            }
        )

    return {
        "optimal_threshold": best_thresh,
        "optimal_refusal_f1": round(best_f1, 4),
        "current_threshold": settings.min_sim_threshold,
        "n_answerable": len(ans_sims),
        "n_unanswerable": len(unans_sims),
        "histogram": buckets,
        "sweep": sweep,
    }


async def run_calibration(
    ans_path: Path,
    unans_path: Path,
    db_url: str,
    out_path: Path,
) -> None:
    ans_queries = [json.loads(l) for l in ans_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    unans_queries = [json.loads(l) for l in unans_path.read_text(encoding="utf-8").splitlines() if l.strip()]

    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=3)

    ans_sims: list[float] = []
    for q in ans_queries:
        _, best_sim, _ = await retrieve(pool, q["question"], mode="current")
        ans_sims.append(best_sim)

    unans_sims: list[float] = []
    for q in unans_queries:
        _, best_sim, _ = await retrieve(pool, q["question"], mode="current")
        unans_sims.append(best_sim)

    await pool.close()

    report = find_optimal_threshold(ans_sims, unans_sims)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    logger.success(
        f"Optimal MIN_SIM_THRESHOLD={report['optimal_threshold']} "
        f"(refusal F1={report['optimal_refusal_f1']}) -> {out_path}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--answerable", default="eval/test_queries.jsonl")
    parser.add_argument("--unanswerable", default="eval/unanswerable.jsonl")
    parser.add_argument("--db-url", default=settings.database_url)
    parser.add_argument("--out", default="eval/results/calibration.json")
    args = parser.parse_args()
    asyncio.run(
        run_calibration(
            Path(args.answerable),
            Path(args.unanswerable),
            args.db_url,
            Path(args.out),
        )
    )
