"""
training/split_by_doc.py — Create lineage-disjoint train/test splits.

CRITICAL: Must be run before generating any synthetic data or fine-tuning.
Old and new versions of the same lineage must NEVER straddle train and test.

Usage:
    python -m training.split_by_doc --db-url postgresql://... --out data/splits/
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from pathlib import Path

import asyncpg
from loguru import logger


async def split_documents(
    pool: asyncpg.Pool,
    test_fraction: float = 0.2,
    seed: int = 42,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """
    Group documents by lineage_id and split at lineage level so no rule lineage
    straddles train and test.
    Returns (train_doc_ids, test_doc_ids, train_lineages, test_lineages).
    """
    random.seed(seed)
    rows = await pool.fetch(
        """
        SELECT document_id, COALESCE(lineage_id, document_id) AS lineage_id
        FROM documents
        ORDER BY document_id
        """
    )
    by_lineage: dict[str, list[str]] = {}
    for r in rows:
        by_lineage.setdefault(r["lineage_id"], []).append(r["document_id"])

    lineages = sorted(by_lineage.keys())
    random.shuffle(lineages)
    n_test = max(1, int(len(lineages) * test_fraction)) if lineages else 0
    test_lineages = lineages[:n_test]
    train_lineages = lineages[n_test:]

    test_ids = sorted([doc for lid in test_lineages for doc in by_lineage[lid]])
    train_ids = sorted([doc for lid in train_lineages for doc in by_lineage[lid]])
    return train_ids, test_ids, train_lineages, test_lineages


async def main(db_url: str, out_dir: Path, test_fraction: float, seed: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=3)

    train_ids, test_ids, train_lin, test_lin = await split_documents(
        pool, test_fraction, seed
    )
    await pool.close()

    splits = {
        "train": train_ids,
        "test": test_ids,
        "train_lineages": train_lin,
        "test_lineages": test_lin,
        "seed": seed,
    }
    split_path = out_dir / "doc_splits.json"
    split_path.write_text(json.dumps(splits, indent=2))

    logger.info(
        f"Train: {len(train_ids)} docs ({len(train_lin)} lineages) | "
        f"Test: {len(test_ids)} docs ({len(test_lin)} lineages)"
    )
    logger.info(f"Saved to {split_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-url", required=True)
    parser.add_argument("--out", default="data/splits")
    parser.add_argument("--test-fraction", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    asyncio.run(main(args.db_url, Path(args.out), args.test_fraction, args.seed))
