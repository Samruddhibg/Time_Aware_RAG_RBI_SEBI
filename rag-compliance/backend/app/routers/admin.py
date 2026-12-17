"""
routers/admin.py — F3 Human-in-the-Loop review queue for obligations, supersessions, and corpus.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app.schemas import VerifyRecordRequest

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/documents")
async def list_documents(request: Request):
    """List all documents with bitemporal intervals, lineage, and chunk counts."""
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT d.document_id, d.regulator, d.circular_no, d.title, d.doc_type,
                   d.issue_date, d.effective_from, d.effective_to,
                   d.effective_date_inferred, d.date_confidence,
                   d.lineage_id, d.status, d.superseded_by,
                   d.meta_confidence, d.meta_verified,
                   COUNT(c.id) AS chunk_count
            FROM documents d
            LEFT JOIN chunks c ON c.document_id = d.document_id
            GROUP BY d.document_id
            ORDER BY d.regulator, COALESCE(d.effective_from, d.issue_date) DESC NULLS LAST
            """
        )
    docs = []
    for r in rows:
        d = dict(r)
        for k in ("issue_date", "effective_from", "effective_to"):
            if d.get(k) is not None:
                d[k] = str(d[k])
        docs.append(d)
    return {"documents": docs, "total": len(docs)}


@router.get("/obligations")
async def list_obligations(
    request: Request,
    verified: bool | None = Query(default=None),
    kind: str | None = Query(default=None),
):
    """List extracted obligations (filterable by verification state and kind)."""
    pool = request.app.state.pool
    clauses = ["1=1"]
    params: list = []
    if verified is not None:
        params.append(verified)
        clauses.append(f"o.verified = ${len(params)}")
    if kind:
        params.append(kind)
        clauses.append(f"o.kind = ${len(params)}")

    sql = f"""
        SELECT o.id, o.chunk_id, o.doc_id, o.subject, o.kind,
               o.value_text, o.value_num, o.unit, o.applies_to, o.condition,
               o.effective_from, o.verified,
               d.circular_no, d.status AS doc_status,
               LEFT(c.text, 350) AS chunk_preview
        FROM obligations o
        JOIN documents d ON d.document_id = o.doc_id
        JOIN chunks c ON c.id = o.chunk_id
        WHERE {' AND '.join(clauses)}
        ORDER BY o.verified ASC, o.id DESC
        LIMIT 200
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)

    items = []
    for r in rows:
        d = dict(r)
        if d.get("effective_from") is not None:
            d["effective_from"] = str(d["effective_from"])
        items.append(d)
    return {"obligations": items, "count": len(items)}


@router.post("/obligations/{obligation_id}/verify")
async def verify_obligation(
    obligation_id: int,
    body: VerifyRecordRequest,
    request: Request,
):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE obligations SET verified = $2 WHERE id = $1 RETURNING id, verified",
            obligation_id,
            body.verified,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Obligation not found")
    return dict(row)


@router.get("/supersessions")
async def list_supersessions(
    request: Request,
    verified: bool | None = Query(default=None),
):
    """List detected supersession / withdrawal / amendment links for review."""
    pool = request.app.state.pool
    where = ""
    params: list = []
    if verified is not None:
        params.append(verified)
        where = "WHERE s.verified = $1"

    sql = f"""
        SELECT s.id, s.new_doc_id, s.old_doc_id, s.relation,
               s.evidence_text, s.confidence, s.verified,
               nd.circular_no AS new_circular_no, nd.effective_from AS new_effective_from,
               od.circular_no AS old_circular_no, od.effective_from AS old_effective_from
        FROM supersessions s
        JOIN documents nd ON nd.document_id = s.new_doc_id
        JOIN documents od ON od.document_id = s.old_doc_id
        {where}
        ORDER BY s.verified ASC, s.id DESC
        LIMIT 200
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)

    items = []
    for r in rows:
        d = dict(r)
        for k in ("new_effective_from", "old_effective_from"):
            if d.get(k) is not None:
                d[k] = str(d[k])
        items.append(d)
    return {"supersessions": items, "count": len(items)}


@router.post("/supersessions/{supersession_id}/verify")
async def verify_supersession(
    supersession_id: int,
    body: VerifyRecordRequest,
    request: Request,
):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE supersessions SET verified = $2 WHERE id = $1 RETURNING id, verified",
            supersession_id,
            body.verified,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Supersession link not found")
    return dict(row)
