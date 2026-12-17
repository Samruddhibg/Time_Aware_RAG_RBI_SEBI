"""
eval/bench.py — One-command TimeRegBench ablation runner (Runs A through G).

Saves timestamped JSON with git commit hash, model names, config, and bootstrap 95% CIs
to `eval/results/YYYY-MM-DD/ablation.json` and `eval/results/latest_ablation.json`.

Usage:
    python -m eval.bench --db-url postgresql://raguser:ragpass@localhost:5433/ragdb --api-url http://localhost:8000
    python -m eval.bench --runs A B C D
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import httpx
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.core.config import settings
from eval.as_of_eval import run_as_of_eval
from eval.calibrate_threshold import run_calibration
from eval.change_eval import run_change_eval
from eval.generation_eval import evaluate_answerable, evaluate_unanswerable
from eval.retrieval_eval import run_eval as run_retrieval_eval
from eval.time_traps_eval import evaluate_time_traps

_ROOT = Path(__file__).resolve().parent.parent

ABLATION_CONFIGS = {
    "A": {
        "label": "A: naive",
        "notes": "Dense only, no time filter",
        "mode": "naive",
        "use_hybrid": False,
        "use_reranker": False,
        "run_api_evals": True,
    },
    "B": {
        "label": "B: +hybrid",
        "notes": "Hybrid (websearch_to_tsquery) + RRF, no time filter",
        "mode": "naive",
        "use_hybrid": True,
        "use_reranker": False,
        "run_api_evals": False,
    },
    "C": {
        "label": "C: +time",
        "notes": "Hybrid + RRF + bitemporal as-of filter",
        "mode": "current",
        "use_hybrid": True,
        "use_reranker": False,
        "run_api_evals": True,
    },
    "D": {
        "label": "D: +reranker",
        "notes": "C + cross-encoder reranker",
        "mode": "current",
        "use_hybrid": True,
        "use_reranker": True,
        "run_api_evals": False,
    },
    "E": {
        "label": "E: ft-std",
        "notes": "Fine-tuned (standard negatives) + D",
        "mode": "current",
        "use_hybrid": True,
        "use_reranker": True,
        "run_api_evals": False,
    },
    "F": {
        "label": "F: ft-vc",
        "notes": "Fine-tuned (version-contrastive) + D",
        "mode": "current",
        "use_hybrid": True,
        "use_reranker": True,
        "run_api_evals": True,
    },
    "G": {
        "label": "G: full",
        "notes": "Full RegTime (F + verifier + calibrated refusal)",
        "mode": "current",
        "use_hybrid": True,
        "use_reranker": True,
        "run_api_evals": True,
    },
}


def _git_commit() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=str(_ROOT),
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )
    except Exception:
        return "unknown"


async def _api_available(api_url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(f"{api_url}/api/health")
            return r.status_code == 200
    except Exception:
        return False


async def main(
    db_url: str,
    api_url: str,
    runs: list[str],
    skip_api: bool,
) -> None:
    today = date.today().isoformat()
    out_dir = _ROOT / "eval" / "results" / today
    out_dir.mkdir(parents=True, exist_ok=True)

    queries_path = _ROOT / "eval" / "test_queries.jsonl"
    unans_path = _ROOT / "eval" / "unanswerable.jsonl"
    traps_path = _ROOT / "eval" / "time_traps.jsonl"
    asof_path = _ROOT / "eval" / "as_of_queries.jsonl"
    change_path = _ROOT / "eval" / "change_queries.jsonl"

    api_up = (not skip_api) and await _api_available(api_url)
    if not api_up:
        logger.warning(
            f"API not reachable at {api_url} (or --skip-api set). "
            "Running DB retrieval & calibration ablations; skipping live generation/traps."
        )

    # Calibration
    try:
        await run_calibration(
            queries_path,
            unans_path,
            db_url,
            _ROOT / "eval" / "results" / "calibration.json",
        )
    except Exception as exc:
        logger.warning(f"Calibration skipped: {exc}")

    ablation_rows: dict[str, dict] = {}
    for run_id in runs:
        cfg = ABLATION_CONFIGS[run_id]
        logger.info(f"=== Running Ablation {cfg['label']} ({cfg['notes']}) ===")

        ret_metrics = await run_retrieval_eval(
            queries_path,
            db_url,
            out_dir / f"retrieval_{run_id}.json",
            historical=(cfg["mode"] == "naive"),
            mode=cfg["mode"],
            use_hybrid=cfg["use_hybrid"],
            use_reranker=cfg["use_reranker"],
        )

        row = {
            "run": run_id,
            "label": cfg["label"],
            "notes": cfg["notes"],
            "recall@5": ret_metrics.get("recall@5"),
            "mrr@10": ret_metrics.get("mrr@10"),
            "ndcg@10": ret_metrics.get("ndcg@10"),
            "stale_answer_rate": ret_metrics.get("stale_answer_rate"),
            "lexical_empty_rate": ret_metrics.get("lexical_empty_rate"),
            "p95_latency_ms": ret_metrics.get("p95_latency_ms"),
            "confidence_intervals": ret_metrics.get("confidence_intervals", {}),
        }

        if api_up and cfg["run_api_evals"]:
            async with httpx.AsyncClient() as client:
                ans = await evaluate_answerable(
                    client,
                    api_url,
                    [json.loads(l) for l in queries_path.read_text(encoding="utf-8").splitlines() if l.strip()],
                )
                unans = await evaluate_unanswerable(
                    client,
                    api_url,
                    [json.loads(l) for l in unans_path.read_text(encoding="utf-8").splitlines() if l.strip()],
                )
            row["answer_correctness"] = ans.get("answer_correctness")
            row["faithfulness_rate"] = ans.get("faithfulness_rate")
            row["refusal_f1"] = unans.get("refusal_f1")

            await evaluate_time_traps(
                traps_path, api_url, out_dir / f"time_traps_{run_id}.json"
            )
            trap_data = json.loads((out_dir / f"time_traps_{run_id}.json").read_text(encoding="utf-8"))
            row["trap_stale_rate"] = trap_data["summary"].get("stale_rate")

            asof_res = await run_as_of_eval(
                asof_path,
                api_url,
                out_dir / f"as_of_{run_id}.json",
                mode="naive" if cfg["mode"] == "naive" else "as_of",
            )
            row["as_of_accuracy"] = asof_res.get("as_of_accuracy")

            change_res = await run_change_eval(
                change_path, api_url, out_dir / f"change_{run_id}.json"
            )
            row["change_f1"] = change_res.get("change_f1")

        ablation_rows[run_id] = row

    artifact = {
        "date": today,
        "git_commit": _git_commit(),
        "config": {
            "embed_model": settings.embed_model,
            "reranker_model": settings.reranker_model,
            "llm_model": settings.llm_model,
            "min_sim_threshold": settings.min_sim_threshold,
        },
        "runs": ablation_rows,
    }

    ablation_path = out_dir / "ablation.json"
    latest_path = _ROOT / "eval" / "results" / "latest_ablation.json"
    ablation_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    latest_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")

    # Print formatted table
    print("\n" + "=" * 92)
    print(f"TimeRegBench Ablation Summary | commit={artifact['git_commit']} | date={today}")
    print("=" * 92)
    header = f"{'Run':<14} {'Recall@5':>9} {'MRR@10':>8} {'Stale':>8} {'As-Of':>8} {'RefF1':>8} {'Faith':>8} {'p95ms':>7}"
    print(header)
    print("-" * 92)
    for rid in runs:
        r = ablation_rows[rid]
        def _fmt(v):
            return f"{v:.3f}" if isinstance(v, (int, float)) else "-"
        print(
            f"{r['label']:<14} "
            f"{_fmt(r.get('recall@5')):>9} "
            f"{_fmt(r.get('mrr@10')):>8} "
            f"{_fmt(r.get('stale_answer_rate')):>8} "
            f"{_fmt(r.get('as_of_accuracy')):>8} "
            f"{_fmt(r.get('refusal_f1')):>8} "
            f"{_fmt(r.get('faithfulness_rate')):>8} "
            f"{str(r.get('p95_latency_ms') or '-'):>7}"
        )
    print("=" * 92)
    logger.success(f"Saved ablation artifact -> {ablation_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-url", default=settings.database_url)
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--runs", nargs="+", default=["A", "B", "C", "D", "F", "G"], choices=list(ABLATION_CONFIGS))
    parser.add_argument("--skip-api", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.db_url, args.api_url, args.runs, args.skip_api))
