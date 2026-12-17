"""
services/reranker.py — Cross-encoder reranker (BAAI/bge-reranker-base) with async offload.
"""
from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

from loguru import logger

from app.core.config import settings


class AsyncReranker:
    """Thread-pool backed CrossEncoder reranker with graceful offline fallback."""

    def __init__(self, model_name: str, enabled: bool = True) -> None:
        self._model_name = model_name
        self._enabled = enabled
        self._model = None
        self._load_failed = False

    def _load(self):
        if not self._enabled or self._load_failed:
            return None
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder

                logger.info(f"Loading cross-encoder reranker: {self._model_name}")
                self._model = CrossEncoder(self._model_name)
                logger.info("Cross-encoder reranker loaded")
            except Exception as exc:
                logger.warning(
                    f"Could not load reranker ({self._model_name}): {exc}. "
                    "Falling back to RRF ordering."
                )
                self._load_failed = True
                return None
        return self._model

    def rerank(
        self,
        question: str,
        candidates: list[dict[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]:
        """Score (question, chunk_text) pairs and return top_k sorted by rerank score."""
        if not candidates:
            return []
        model = self._load()
        if model is None:
            return candidates[:top_k]

        pairs = [(question, c["text"][:1500]) for c in candidates]
        scores = model.predict(pairs, show_progress_bar=False)
        enriched = []
        for cand, score in zip(candidates, scores):
            item = dict(cand)
            item["rerank_score"] = round(float(score), 4)
            enriched.append(item)

        enriched.sort(key=lambda x: x["rerank_score"], reverse=True)
        return enriched[:top_k]

    async def arerank(
        self,
        question: str,
        candidates: list[dict[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]:
        if not self._enabled or not candidates:
            return candidates[:top_k]
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self.rerank, question, candidates, top_k)


@lru_cache(maxsize=1)
def _get_reranker() -> AsyncReranker:
    return AsyncReranker(
        model_name=settings.reranker_model,
        enabled=settings.use_reranker,
    )


reranker = _get_reranker()
