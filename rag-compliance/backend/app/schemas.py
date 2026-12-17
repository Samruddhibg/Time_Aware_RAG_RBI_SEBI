"""
schemas.py — Pydantic request / response models for RegTime.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field


# ── Request ───────────────────────────────────────────────────────────────────

class AskRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000, description="User query")
    historical: bool = Field(
        default=False,
        description="Legacy toggle: if True, include superseded documents.",
    )
    mode: Literal["current", "as_of", "historical", "naive"] | None = Field(
        default=None,
        description="Explicit query mode: current | as_of | historical | naive",
    )
    as_of: date | None = Field(
        default=None,
        description="Point-in-time date (YYYY-MM-DD) for bitemporal retrieval.",
    )


class FeedbackRequest(BaseModel):
    query_id: int = Field(..., description="query_log.id from the /ask response")
    rating: Literal[-1, 1] = Field(..., description="-1 = thumbs down, 1 = thumbs up")
    comment: str | None = Field(default=None, max_length=1000)


class VerifyRecordRequest(BaseModel):
    verified: bool = Field(default=True)


# ── Response ──────────────────────────────────────────────────────────────────

class Source(BaseModel):
    chunk_id: int
    document_id: str
    circular_no: str | None = None
    title: str | None = None
    section: str | None = None
    issue_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    lineage_id: str | None = None
    status: str = "active"
    similarity: float
    rerank_score: float | None = None
    snippet: str = Field(..., description="First 300 chars of the chunk")


class VerificationResult(BaseModel):
    ok: bool
    status: Literal["verified", "partially_verified", "unverified", "not_checked"]
    checked_figures: list[str] = []
    unverified: list[str] = []


class AskResponse(BaseModel):
    query_id: int
    question: str
    answer: str
    refused: bool
    mode: str = "current"
    as_of: date | None = None
    verification: VerificationResult | None = None
    sources: list[Source]
    retrieval_ms: int
    ttft_ms: int | None
    total_ms: int


class SSEEvent(BaseModel):
    """Shape of each SSE data payload."""
    type: str  # "sources" | "token" | "replace" | "verification" | "done" | "error"
    data: Any
