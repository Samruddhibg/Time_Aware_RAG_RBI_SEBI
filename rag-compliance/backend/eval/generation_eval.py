"""
eval/generation_eval.py — Evaluate answer correctness, citations, prompt-level refusals,
F4 figure faithfulness, and bootstrap 95% confidence intervals.

Usage:
    python -m eval.generation_eval \
        --queries eval/test_queries.jsonl \
        --unanswerable eval/unanswerable.jsonl \
        --api-url http://localhost:8000 \
        --out eval/results/generation_results.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

import httpx
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.services.verifier import verify_answer
from eval.metrics import bootstrap_ci, faithfulness_rate, refusal_metrics


async def ask_api(
    client: httpx.AsyncClient,
    api_url: str,
    question: str,
    historical: bool = False,
    mode: str | None = None,
    as_of: str | None = None,
) -> dict:
    """Call /api/ask and collect full SSE response (supporting verifier replace events)."""
    sources = []
    tokens = []
    replaced_answer = None
    query_id = None
    refused = False
    verification = None

    payload: dict = {"question": question, "historical": historical}
    if mode:
        payload["mode"] = mode
    if as_of:
        payload["as_of"] = as_of

    async with client.stream(
        "POST",
        f"{api_url}/api/ask",
        json=payload,
        timeout=90,
    ) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                event = json.loads(raw)
                etype = event["type"]
                if etype == "sources":
                    sources = event["data"]
                elif etype == "token":
                    tokens.append(event["data"])
                elif etype == "replace":
                    replaced_answer = event["data"]
                elif etype == "verification":
                    verification = event["data"]
                elif etype == "done":
                    query_id = event["data"].get("query_id")
                    refused = event["data"].get("refused", False)
            except (json.JSONDecodeError, KeyError):
                continue

    answer = replaced_answer if replaced_answer is not None else "".join(tokens)
    prompt_refused = "could not find a definitive answer" in answer.lower()
    return {
        "answer": answer,
        "sources": sources,
        "query_id": query_id,
        "refused": bool(refused or prompt_refused),
        "verification": verification,
    }


def check_citation_quality(answer: str, sources: list[dict]) -> dict:
    citations_in_answer = set(int(m) for m in re.findall(r"\[(\d+)\]", answer))
    valid_refs = set(range(1, len(sources) + 1))
    cited = citations_in_answer & valid_refs
    return {
        "has_citations": len(citations_in_answer) > 0,
        "all_valid": citations_in_answer.issubset(valid_refs),
        "citation_count": len(cited),
        "dangling_citations": len(citations_in_answer - valid_refs),
    }


def check_answer_contains(answer: str, keywords: list[str]) -> bool:
    answer_lower = answer.lower()
    return any(kw.lower() in answer_lower for kw in keywords)


async def evaluate_answerable(
    client: httpx.AsyncClient,
    api_url: str,
    queries: list[dict],
) -> dict:
    results = []
    verif_records = []
    for q in queries:
        result = await ask_api(client, api_url, q["question"])
        answer = result["answer"]
        keywords = q.get("answer_contains", [])
        contains_answer = check_answer_contains(answer, keywords) if keywords else None
        citation_quality = check_citation_quality(answer, result["sources"])
        verif = verify_answer(answer, result["sources"])
        if not result["refused"]:
            verif_records.append(verif)

        results.append(
            {
                "question": q["question"],
                "refused": result["refused"],
                "answer_preview": answer[:250],
                "contains_expected": contains_answer,
                "citation_quality": citation_quality,
                "verification": {"ok": verif["ok"], "status": verif["status"], "unverified": verif["unverified"]},
                "n_sources": len(result["sources"]),
            }
        )

    n = len(results)
    corr_flags = [1.0 if r["contains_expected"] else 0.0 for r in results if r["contains_expected"] is not None]
    cite_flags = [1.0 if r["citation_quality"]["has_citations"] else 0.0 for r in results]
    faith_flags = [1.0 if v["ok"] else 0.0 for v in verif_records]

    return {
        "n_answerable": n,
        "refusal_rate": round(sum(1 for r in results if r["refused"]) / n, 4) if n else 0.0,
        "answer_correctness": round(sum(corr_flags) / len(corr_flags), 4) if corr_flags else None,
        "answer_correctness_ci": bootstrap_ci(corr_flags) if corr_flags else None,
        "citation_rate": round(sum(cite_flags) / n, 4) if n else 0.0,
        "faithfulness_rate": faithfulness_rate(verif_records),
        "faithfulness_ci": bootstrap_ci(faith_flags) if faith_flags else None,
        "per_query": results,
    }


async def evaluate_unanswerable(
    client: httpx.AsyncClient,
    api_url: str,
    queries: list[dict],
) -> dict:
    refusal_data = []
    for q in queries:
        result = await ask_api(client, api_url, q["question"])
        refusal_data.append(
            {
                "question": q["question"],
                "should_refuse": q.get("expected_refusal", True),
                "refused": result["refused"],
            }
        )
    metrics = refusal_metrics(refusal_data)
    return {"n_unanswerable": len(queries), **metrics, "per_query": refusal_data}


async def main(
    queries_path: Path,
    unanswerable_path: Path,
    api_url: str,
    out_path: Path,
) -> None:
    queries = [json.loads(l) for l in queries_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    unanswerable = [json.loads(l) for l in unanswerable_path.read_text(encoding="utf-8").splitlines() if l.strip()]

    async with httpx.AsyncClient() as client:
        logger.info(f"Evaluating {len(queries)} answerable questions...")
        answerable_results = await evaluate_answerable(client, api_url, queries)

        logger.info(f"Evaluating {len(unanswerable)} unanswerable questions...")
        refusal_results = await evaluate_unanswerable(client, api_url, unanswerable)

    out = {
        "answerable": answerable_results,
        "unanswerable": refusal_results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")

    logger.info("=== Generation Evaluation ===")
    logger.info(f"  Answer correctness : {answerable_results['answer_correctness']}")
    logger.info(f"  Citation rate      : {answerable_results['citation_rate']:.1%}")
    logger.info(f"  Faithfulness rate  : {answerable_results['faithfulness_rate']:.1%}")
    logger.info(f"  Refusal F1         : {refusal_results['refusal_f1']:.4f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="eval/test_queries.jsonl")
    parser.add_argument("--unanswerable", default="eval/unanswerable.jsonl")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--out", default="eval/results/generation_results.json")
    args = parser.parse_args()
    asyncio.run(main(Path(args.queries), Path(args.unanswerable), args.api_url, Path(args.out)))
