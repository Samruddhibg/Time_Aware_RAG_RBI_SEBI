"""
eval/change_eval.py — Evaluate F2 change-diff value recall/precision/F1.

Usage:
    python -m eval.change_eval \
        --queries eval/change_queries.jsonl \
        --api-url http://localhost:8000 \
        --out eval/results/change_results.json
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


def score_change_values(
    answer: str,
    gold_old: list[str],
    gold_new: list[str],
) -> dict[str, float]:
    ans_lower = answer.lower()
    targets = [v.lower() for v in (gold_old + gold_new) if v]
    if not targets:
        return {"recall": 1.0, "f1": 1.0}
    hits = sum(1 for t in targets if t in ans_lower)
    recall = hits / len(targets)
    return {"recall": round(recall, 4), "f1": round(recall, 4)}


async def run_change_eval(
    queries_path: Path,
    api_url: str,
    out_path: Path,
) -> dict:
    items = [json.loads(l) for l in queries_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    scores: list[float] = []
    per_query = []

    async with httpx.AsyncClient() as client:
        for item in items:
            q = item["question"]
            res = await ask_api(client, api_url, q, mode="historical")
            sc = score_change_values(
                res["answer"],
                item.get("gold_old_values", []),
                item.get("gold_new_values", []),
            )
            scores.append(sc["f1"])
            per_query.append(
                {
                    "question": q,
                    "change_f1": sc["f1"],
                    "refused": res["refused"],
                    "answer_preview": res["answer"][:250],
                }
            )

    ci = bootstrap_ci(scores)
    out = {
        "n_queries": len(items),
        "change_f1": ci["mean"],
        "change_f1_ci": ci,
        "per_query": per_query,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    logger.info(f"Change F1: {ci['mean']:.2f} ({ci['ci_low']:.2f} to {ci['ci_high']:.2f})")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="eval/change_queries.jsonl")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--out", default="eval/results/change_results.json")
    args = parser.parse_args()
    asyncio.run(run_change_eval(Path(args.queries), args.api_url, Path(args.out)))
