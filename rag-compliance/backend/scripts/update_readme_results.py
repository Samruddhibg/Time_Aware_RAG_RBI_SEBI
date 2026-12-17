"""
scripts/update_readme_results.py — Generate the README benchmark table strictly from
committed `eval/results/latest_ablation.json`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_ABLATION_PATH = _REPO_ROOT / "backend" / "eval" / "results" / "latest_ablation.json"
_README_PATH = _REPO_ROOT / "README.md"

_START_MARKER = "<!-- BENCHMARK_TABLE_START -->"
_END_MARKER = "<!-- BENCHMARK_TABLE_END -->"


def _fmt(val) -> str:
    if isinstance(val, float):
        return f"{val:.3f}"
    if isinstance(val, int):
        return str(val)
    return "—"


def generate_markdown_table(artifact: dict) -> str:
    runs = artifact.get("runs", {})
    lines = [
        f"*Generated from `backend/eval/results/latest_ablation.json` "
        f"(date: `{artifact.get('date')}`, commit: `{artifact.get('git_commit')}`)*\n",
        "| Run | Recall@5 | MRR@10 | Stale Rate | As-Of Acc | Refusal F1 | Faithfulness | p95 Latency (ms) |",
        "|-----|----------|--------|------------|-----------|------------|--------------|------------------|",
    ]
    for rid, r in runs.items():
        lines.append(
            f"| {r.get('label', rid)} | {_fmt(r.get('recall@5'))} | {_fmt(r.get('mrr@10'))} | "
            f"{_fmt(r.get('stale_answer_rate'))} | {_fmt(r.get('as_of_accuracy'))} | "
            f"{_fmt(r.get('refusal_f1'))} | {_fmt(r.get('faithfulness_rate'))} | "
            f"{_fmt(r.get('p95_latency_ms'))} |"
        )
    return "\n".join(lines)


def main() -> None:
    if not _ABLATION_PATH.exists():
        print(f"No ablation results found at {_ABLATION_PATH}. Run `make bench` first.")
        return

    artifact = json.loads(_ABLATION_PATH.read_text(encoding="utf-8"))
    table_md = generate_markdown_table(artifact)

    readme = _README_PATH.read_text(encoding="utf-8")
    block = f"{_START_MARKER}\n{table_md}\n{_END_MARKER}"
    if _START_MARKER in readme and _END_MARKER in readme:
        updated = re.sub(
            rf"{re.escape(_START_MARKER)}.*?{re.escape(_END_MARKER)}",
            block,
            readme,
            flags=re.DOTALL,
        )
    else:
        updated = readme + f"\n\n## Measured Benchmark Results\n\n{block}\n"

    _README_PATH.write_text(updated, encoding="utf-8")
    print(f"Updated {_README_PATH} from {_ABLATION_PATH}")


if __name__ == "__main__":
    main()
