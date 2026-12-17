"""
eval/metrics.py — Retrieval, generation, faithfulness, calibration, and bootstrap CI metrics.
"""
from __future__ import annotations

import math
import random
from typing import Any


def recall_at_k(
    retrieved_ids: list[int], relevant_ids: set[int], k: int
) -> float:
    if not relevant_ids:
        return 0.0
    top_k = retrieved_ids[:k]
    hits = sum(1 for i in top_k if i in relevant_ids)
    return hits / len(relevant_ids)


def mrr_at_k(retrieved_ids: list[int], relevant_ids: set[int], k: int) -> float:
    for rank, doc_id in enumerate(retrieved_ids[:k], start=1):
        if doc_id in relevant_ids:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved_ids: list[int], relevant_ids: set[int], k: int) -> float:
    def dcg(ids: list[int], rel: set[int], k: int) -> float:
        return sum(
            (1.0 if ids[i] in rel else 0.0) / math.log2(i + 2)
            for i in range(min(k, len(ids)))
        )

    ideal_ids = list(relevant_ids)[:k]
    idcg = dcg(ideal_ids, relevant_ids, k)
    if idcg == 0:
        return 0.0
    return dcg(retrieved_ids, relevant_ids, k) / idcg


def bootstrap_ci(
    values: list[float],
    n_boot: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> dict[str, float]:
    """Return mean and 95% bootstrap confidence interval."""
    if not values:
        return {"mean": 0.0, "ci_low": 0.0, "ci_high": 0.0}
    n = len(values)
    mean_val = sum(values) / n
    if n == 1:
        return {
            "mean": round(mean_val, 4),
            "ci_low": round(mean_val, 4),
            "ci_high": round(mean_val, 4),
        }

    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo_idx = max(0, int((alpha / 2.0) * n_boot))
    hi_idx = min(n_boot - 1, int((1.0 - alpha / 2.0) * n_boot))
    return {
        "mean": round(mean_val, 4),
        "ci_low": round(means[lo_idx], 4),
        "ci_high": round(means[hi_idx], 4),
    }


def format_ci(ci_dict: dict[str, float]) -> str:
    return f"{ci_dict['mean']:.2f} ({ci_dict['ci_low']:.2f} to {ci_dict['ci_high']:.2f})"


def aggregate_retrieval_metrics(
    results: list[dict[str, Any]],
    k_values: list[int] = [1, 5, 10],
) -> dict[str, Any]:
    if not results:
        return {}

    agg: dict[str, list[float]] = {f"recall@{k}": [] for k in k_values}
    agg.update({f"mrr@{k}": [] for k in k_values})
    agg.update({f"ndcg@{k}": [] for k in k_values})

    for r in results:
        retrieved = r["retrieved_ids"]
        relevant = set(r["relevant_ids"])
        for k in k_values:
            agg[f"recall@{k}"].append(recall_at_k(retrieved, relevant, k))
            agg[f"mrr@{k}"].append(mrr_at_k(retrieved, relevant, k))
            agg[f"ndcg@{k}"].append(ndcg_at_k(retrieved, relevant, k))

    out: dict[str, Any] = {}
    ci: dict[str, dict[str, float]] = {}
    for key, vals in agg.items():
        b = bootstrap_ci(vals)
        out[key] = b["mean"]
        ci[key] = b
    out["confidence_intervals"] = ci
    return out


def stale_answer_rate(answers: list[dict[str, Any]]) -> float:
    if not answers:
        return 0.0
    stale = sum(
        1 for a in answers if any(s != "active" for s in a.get("cited_status", []))
    )
    return round(stale / len(answers), 4)


def faithfulness_rate(verification_results: list[dict[str, Any]]) -> float:
    """Share of answers whose numeric/date figures are 100% grounded in cited chunks."""
    if not verification_results:
        return 0.0
    ok_count = sum(1 for v in verification_results if v.get("ok", False))
    return round(ok_count / len(verification_results), 4)


def refusal_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(1 for r in results if r["should_refuse"] and r["refused"])
    fp = sum(1 for r in results if not r["should_refuse"] and r["refused"])
    fn = sum(1 for r in results if r["should_refuse"] and not r["refused"])
    tn = sum(1 for r in results if not r["should_refuse"] and not r["refused"])

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )

    return {
        "refusal_precision": round(precision, 4),
        "refusal_recall": round(recall, 4),
        "refusal_f1": round(f1, 4),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
    }


def cohens_kappa(rater_a: list[int], rater_b: list[int]) -> float:
    """Inter-annotator agreement (Cohen's kappa) for binary relevance labels."""
    if len(rater_a) != len(rater_b) or not rater_a:
        return 0.0
    n = len(rater_a)
    po = sum(1 for a, b in zip(rater_a, rater_b) if a == b) / n
    pa1 = sum(rater_a) / n
    pb1 = sum(rater_b) / n
    pe = pa1 * pb1 + (1.0 - pa1) * (1.0 - pb1)
    if pe >= 1.0:
        return 1.0
    return round((po - pe) / (1.0 - pe), 4)
