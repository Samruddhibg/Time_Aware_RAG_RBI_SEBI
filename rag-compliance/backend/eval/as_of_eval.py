"""
eval/as_of_eval.py — Evaluate F1 point-in-time (`as_of`) accuracy.

Usage:
    python -m eval.as_of_eval \
        --queries eval/as_of_queries.jsonl \
        --api-url http://localhost:8000 \
        --out eval/results/as_of_results.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from eval.generation_eval import ask_api
from eval.metrics import bootstrap_ci


async def run_as_of_eval(
    queries_path: Path,
    api_url: str,
    out_path: Path,
    mode: str = "as_of",
) -> dict:
    items = [json.loads(l) for l in queries_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    per_query = []
    scores: list[float] = []

    async with httpx.AsyncClient() as client:
        for item in items:
            q = item["question"]
            as_of = item["as_of"]
            res = await ask_api(
                client,
                api_url,
                q,
                mode=mode,
                as_of=as_of if mode == "as_of" else None,
            )
            ans_lower = res["answer"].lower()
            expected = [e.lower() for e in item.get("expected_contains", [])]
            unexpected = [u.lower() for u in item.get("unexpected_contains", [])]

            has_expected = (not expected) or any(e in ans_lower for e in expected)
            has_unexpected = any(u in ans_lower for u in unexpected)
            correct = bool(not res["refused"] and has_expected and not has_unexpected)
            scores.append(1.0 if correct else 0.0)

            per_query.append(
                {
                    "question": q,
                    "as_of": as_of,
                    "correct": correct,
                    "refused": res["refused"],
                    "answer_preview": res["answer"][:250],
                }
            )

    ci = bootstrap_ci(scores)
    summary = {
        "n_queries": len(items),
        "mode": mode,
        "as_of_accuracy": ci["mean"],
        "as_of_accuracy_ci": ci,
        "per_query": per_query,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    logger.info(f"As-of accuracy ({mode}): {ci['mean']:.2f} ({ci['ci_low']:.2f} to {ci['ci_high']:.2f})")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="eval/as_of_queries.jsonl")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--mode", default="as_of")
    parser.add_argument("--out", default="eval/results/as_of_results.json")
    args = parser.parse_args()
    asyncio.run(run_as_of_eval(Path(args.queries), args.api_url, Path(args.out), args.mode))
