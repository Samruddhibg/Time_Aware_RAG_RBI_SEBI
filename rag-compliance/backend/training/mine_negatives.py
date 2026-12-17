"""
training/mine_negatives.py — Hard negative mining + version-contrastive triplets.

Supports:
  1. Standard cross-document hard negatives in rank window [lo, hi]
     using BGE query encoding (`encode_query`) and optional round-2 re-mining
     with a fine-tuned model (`--embed-model models/bge-small-ft`).
  2. Version-contrastive hard negatives (`--version-contrastive`):
     uses `clause_changes` aligned pairs so the superseded version of the same
     rule becomes the hard negative (and reverse for as-of questions).

Usage:
    python -m training.mine_negatives \
        --pairs data/training/synthetic_pairs.jsonl \
        --db-url postgresql://raguser:ragpass@localhost:5433/ragdb \
        --out data/training/pairs_with_negatives.jsonl \
        --version-contrastive
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg
import numpy as np
from loguru import logger
from sentence_transformers import SentenceTransformer
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.core.config import settings
from app.core.db import _init_connection
from app.services.embedder import _QUERY_PREFIX


async def load_corpus(
    pool: asyncpg.Pool,
    train_doc_ids: list[str],
    model: SentenceTransformer | None = None,
) -> tuple:
    """Load training-split chunks (re-encoding if a custom round-2 model is provided)."""
    rows = await pool.fetch(
        """
        SELECT c.id, c.document_id, c.text, c.embedding
        FROM chunks c
        WHERE c.document_id = ANY($1::text[])
        ORDER BY c.id
        """,
        train_doc_ids,
    )
    ids = [r["id"] for r in rows]
    doc_ids = [r["document_id"] for r in rows]
    texts = [r["text"] for r in rows]
    if model is not None:
        embeddings = model.encode(
            texts, normalize_embeddings=True, batch_size=64, show_progress_bar=False
        ).astype(np.float32)
    else:
        def _parse_vec(v):
            if isinstance(v, str):
                return [float(x) for x in v.strip("[] ").replace(",", " ").split() if x]
            return v
        embeddings = np.array([_parse_vec(r["embedding"]) for r in rows], dtype=np.float32)
    return ids, doc_ids, texts, embeddings


async def load_version_contrastive_map(
    pool: asyncpg.Pool,
    train_doc_ids: list[str],
) -> dict[int, list[str]]:
    """
    Map chunk_id -> list of aligned counterpart chunk texts (from superseded/newer versions).
    Only uses training-split documents to prevent leakage.
    """
    rows = await pool.fetch(
        """
        SELECT cc.old_chunk_id, cc.new_chunk_id,
               oc.text AS old_text, nc.text AS new_text
        FROM clause_changes cc
        JOIN chunks oc ON oc.id = cc.old_chunk_id
        JOIN chunks nc ON nc.id = cc.new_chunk_id
        WHERE cc.change_type = 'modified'
          AND cc.old_doc_id = ANY($1::text[])
          AND cc.new_doc_id = ANY($1::text[])
        """,
        train_doc_ids,
    )
    vc_map: dict[int, list[str]] = {}
    for r in rows:
        # New version query -> old version chunk as version-contrastive negative
        vc_map.setdefault(r["new_chunk_id"], []).append(r["old_text"])
        # Reverse (for as-of queries on old version) -> new version chunk as negative
        vc_map.setdefault(r["old_chunk_id"], []).append(r["new_text"])
    return vc_map


def mine_negatives_batch(
    model: SentenceTransformer,
    queries: list[str],
    pos_chunk_ids: list[int],
    pos_doc_ids: list[str],
    corpus_ids: list[int],
    corpus_doc_ids: list[str],
    corpus_texts: list[str],
    corpus_embeddings: np.ndarray,
    lo: int = 10,
    hi: int = 40,
) -> list[str | None]:
    """Vectorised hard-negative mining with BGE query prefix."""
    prefixed = [_QUERY_PREFIX + q for q in queries]
    Q = model.encode(prefixed, normalize_embeddings=True, show_progress_bar=False)
    C = corpus_embeddings
    sims = Q @ C.T
    ranked = np.argsort(-sims, axis=1)[:, :hi]

    negatives: list[str | None] = []
    for qi, row in enumerate(ranked):
        pos_id = pos_chunk_ids[qi]
        pos_doc = pos_doc_ids[qi]
        candidates = [
            j
            for j in row[lo:hi]
            if corpus_ids[j] != pos_id and corpus_doc_ids[j] != pos_doc
        ]
        if not candidates:
            # Fallback to any non-same-doc candidate in top-hi
            candidates = [
                j
                for j in row
                if corpus_ids[j] != pos_id and corpus_doc_ids[j] != pos_doc
            ]
        negatives.append(corpus_texts[candidates[0]] if candidates else None)
    return negatives


async def main(
    pairs_path: Path,
    db_url: str,
    out_path: Path,
    lo: int,
    hi: int,
    batch_size: int,
    embed_model_name: str,
    version_contrastive: bool,
) -> None:
    pairs = [json.loads(l) for l in pairs_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    train_doc_ids = sorted({p["document_id"] for p in pairs})
    logger.info(f"Loaded {len(pairs)} pairs from {len(train_doc_ids)} documents")

    logger.info(f"Loading model for mining: {embed_model_name}")
    model = SentenceTransformer(embed_model_name)

    pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=3, init=_init_connection)
    custom_model = model if embed_model_name != settings.embed_model else None
    corpus_ids, corpus_doc_ids, corpus_texts, corpus_embeddings = await load_corpus(
        pool, train_doc_ids, model=custom_model
    )
    vc_map = (
        await load_version_contrastive_map(pool, train_doc_ids)
        if version_contrastive
        else {}
    )
    await pool.close()

    logger.info(
        f"Corpus: {len(corpus_ids)} chunks | version-contrastive chunks: {len(vc_map)}"
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    written_std, written_vc, skipped = 0, 0, 0

    with open(out_path, "w", encoding="utf-8") as f:
        for i in tqdm(range(0, len(pairs), batch_size), desc="Mining negatives"):
            batch = pairs[i : i + batch_size]
            queries = [p["anchor"] for p in batch]
            pos_ids = [p["chunk_id"] for p in batch]
            pos_docs = [p["document_id"] for p in batch]

            negs = mine_negatives_batch(
                model,
                queries,
                pos_ids,
                pos_docs,
                corpus_ids,
                corpus_doc_ids,
                corpus_texts,
                corpus_embeddings,
                lo=lo,
                hi=hi,
            )
            for pair, neg in zip(batch, negs):
                if neg is not None:
                    f.write(
                        json.dumps(
                            {
                                "anchor": pair["anchor"],
                                "positive": pair["positive"],
                                "negative": neg,
                                "negative_type": "cross_doc",
                                "chunk_id": pair["chunk_id"],
                                "document_id": pair["document_id"],
                            }
                        )
                        + "\n"
                    )
                    written_std += 1
                else:
                    skipped += 1

                # Add version-contrastive triplet(s) if this chunk has an aligned old/new counterpart
                for vc_neg in vc_map.get(pair["chunk_id"], []):
                    f.write(
                        json.dumps(
                            {
                                "anchor": pair["anchor"],
                                "positive": pair["positive"],
                                "negative": vc_neg,
                                "negative_type": "version_contrastive",
                                "chunk_id": pair["chunk_id"],
                                "document_id": pair["document_id"],
                            }
                        )
                        + "\n"
                    )
                    written_vc += 1

    logger.success(
        f"Wrote {written_std} cross-doc + {written_vc} version-contrastive triplets "
        f"(skipped {skipped}) -> {out_path}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", required=True)
    parser.add_argument("--db-url", required=True)
    parser.add_argument("--out", default="data/training/pairs_with_negatives.jsonl")
    parser.add_argument("--lo", type=int, default=10)
    parser.add_argument("--hi", type=int, default=40)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--embed-model", default=settings.embed_model)
    parser.add_argument(
        "--version-contrastive",
        action="store_true",
        help="Include version-contrastive negatives from aligned clause_changes",
    )
    args = parser.parse_args()
    asyncio.run(
        main(
            Path(args.pairs),
            args.db_url,
            Path(args.out),
            args.lo,
            args.hi,
            args.batch_size,
            args.embed_model,
            args.version_contrastive,
        )
    )
