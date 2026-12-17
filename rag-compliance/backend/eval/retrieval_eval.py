"""
eval/retrieval_eval.py — Run retrieval evaluation with bootstrap CIs & lexical-empty rate.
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
from app.services.retrieval import retrieve_with_meta
from eval.metrics import aggregate_retrieval_metrics, stale_answer_rate


async def run_eval(
    queries_path: Path,
    db_url: str,
    out_path: Path,
    historical: bool = False,
    mode: str | None = None,
    use_hybrid: bool = True,
    use_reranker: bool | None = None,
    k_values: list[int] = [1, 5, 10],
) -> dict:
    queries = [json.loads(l) for l in queries_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=5)

    retrieval_results = []
    stale_results = []
    latencies = []
    lexical_empty_count = 0

    for q in queries:
        question = q["question"]
        relevant_chunk_ids = q.get("relevant_chunk_ids", [])

        res = await retrieve_with_meta(
            pool,
            question,
            historical=historical,
            mode=mode,
            use_hybrid=use_hybrid,
            use_reranker=use_reranker,
        )
        chunks = res["chunks"]
        best_sim = res["best_sim"]
        retrieval_ms = res["retrieval_ms"]
        if res["lexical_empty"]:
            lexical_empty_count += 1
        latencies.append(retrieval_ms)

        retrieved_ids = [c["chunk_id"] for c in chunks]
        if relevant_chunk_ids:
            retrieval_results.append(
                {
                    "question": question,
                    "retrieved_ids": retrieved_ids,
                    "relevant_ids": relevant_chunk_ids,
                    "best_sim": best_sim,
                    "retrieval_ms": retrieval_ms,
                }
            )

        stale_results.append(
            {"question": question, "cited_status": [c["status"] for c in chunks]}
        )

    await pool.close()

    metrics = aggregate_retrieval_metrics(retrieval_results, k_values=k_values)
    metrics["stale_answer_rate"] = stale_answer_rate(stale_results)
    metrics["lexical_empty_rate"] = round(lexical_empty_count / len(queries), 4) if queries else 0.0
    sorted_lat = sorted(latencies)
    metrics["median_latency_ms"] = sorted_lat[len(sorted_lat) // 2] if sorted_lat else 0
    metrics["p95_latency_ms"] = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0
    metrics["n_queries"] = len(queries)
    metrics["n_annotated"] = len(retrieval_results)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    logger.info("=== Retrieval Evaluation Results ===")
    for k, v in metrics.items():
        if k != "confidence_intervals":
            logger.info(f"  {k}: {v}")
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="eval/test_queries.jsonl")
    parser.add_argument("--db-url", default=settings.database_url)
    parser.add_argument("--out", default="eval/results/retrieval_results.json")
    parser.add_argument("--historical", action="store_true")
    parser.add_argument("--mode", default=None)
    parser.add_argument("--no-hybrid", action="store_true")
    parser.add_argument("--no-reranker", action="store_true")
    parser.add_argument("--k", nargs="+", type=int, default=[1, 5, 10])
    args = parser.parse_args()
    asyncio.run(
        run_eval(
            Path(args.queries),
            args.db_url,
            Path(args.out),
            historical=args.historical,
            mode=args.mode,
            use_hybrid=not args.no_hybrid,
            use_reranker=False if args.no_reranker else None,
            k_values=args.k,
        )
    )
