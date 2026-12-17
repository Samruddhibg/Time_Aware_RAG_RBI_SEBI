"""
routers/changes.py — F2 Lineage & Clause Change Diff endpoints.
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from ingest.diff_engine import compute_diffs_for_all_pairs

router = APIRouter(prefix="/api", tags=["changes"])


@router.get("/lineages")
async def list_lineages(request: Request):
    """Return all regulatory document lineages with version timelines and diff counts."""
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        docs = await conn.fetch(
            """
            SELECT d.document_id, d.regulator, d.circular_no, d.title, d.doc_type,
                   d.issue_date, d.effective_from, d.effective_to,
                   d.effective_date_inferred, d.status, d.superseded_by,
                   COALESCE(d.lineage_id, d.document_id) AS lineage_id,
                   d.meta_confidence
            FROM documents d
            ORDER BY COALESCE(d.lineage_id, d.document_id),
                     COALESCE(d.effective_from, d.issue_date) ASC NULLS LAST
            """
        )
        diff_counts = await conn.fetch(
            """
            SELECT lineage_id,
                   COUNT(*) FILTER (WHERE change_type = 'modified') AS modified_count,
                   COUNT(*) FILTER (WHERE change_type = 'added')    AS added_count,
                   COUNT(*) FILTER (WHERE change_type = 'removed')  AS removed_count
            FROM clause_changes
            GROUP BY lineage_id
            """
        )

    counts_map = {r["lineage_id"]: dict(r) for r in diff_counts}
    grouped: dict[str, dict] = {}
    for row in docs:
        d = dict(row)
        for k in ("issue_date", "effective_from", "effective_to"):
            if d.get(k) is not None:
                d[k] = str(d[k])
        lid = d["lineage_id"]
        if lid not in grouped:
            c = counts_map.get(lid, {})
            grouped[lid] = {
                "lineage_id": lid,
                "regulator": d["regulator"],
                "title": d["title"] or lid,
                "versions": [],
                "modified_count": c.get("modified_count", 0),
                "added_count": c.get("added_count", 0),
                "removed_count": c.get("removed_count", 0),
            }
        grouped[lid]["versions"].append(d)
        # Prefer latest active title as lineage title
        if d["status"] == "active" and d.get("title"):
            grouped[lid]["title"] = d["title"]

    lineages = sorted(
        grouped.values(),
        key=lambda x: (-(len(x["versions"])), x["lineage_id"]),
    )
    return {"lineages": lineages}


@router.get("/changes")
async def get_changes(
    request: Request,
    lineage: str | None = Query(default=None),
    old_doc_id: str | None = Query(default=None),
    new_doc_id: str | None = Query(default=None),
    include_unchanged: bool = Query(default=False),
):
    """Return aligned clause-level changes for a lineage or document pair."""
    pool = request.app.state.pool
    where_clauses = ["1=1"]
    params: list = []
    if lineage:
        params.append(lineage)
        where_clauses.append(f"cc.lineage_id = ${len(params)}")
    if old_doc_id:
        params.append(old_doc_id)
        where_clauses.append(f"cc.old_doc_id = ${len(params)}")
    if new_doc_id:
        params.append(new_doc_id)
        where_clauses.append(f"cc.new_doc_id = ${len(params)}")
    if not include_unchanged:
        where_clauses.append("cc.change_type <> 'unchanged'")

    sql = f"""
        SELECT cc.id, cc.lineage_id, cc.old_doc_id, cc.new_doc_id,
               cc.old_chunk_id, cc.new_chunk_id, cc.change_type,
               cc.similarity, cc.old_values, cc.new_values, cc.summary, cc.verified,
               oc.text AS old_text, oc.section AS old_section,
               nc.text AS new_text, nc.section AS new_section,
               od.circular_no AS old_circular_no, od.effective_from AS old_effective_from,
               nd.circular_no AS new_circular_no, nd.effective_from AS new_effective_from
        FROM clause_changes cc
        LEFT JOIN chunks oc ON oc.id = cc.old_chunk_id
        LEFT JOIN chunks nc ON nc.id = cc.new_chunk_id
        LEFT JOIN documents od ON od.document_id = cc.old_doc_id
        LEFT JOIN documents nd ON nd.document_id = cc.new_doc_id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY CASE cc.change_type
                     WHEN 'modified' THEN 0
                     WHEN 'added' THEN 1
                     WHEN 'removed' THEN 2
                     ELSE 3
                 END, cc.id
        LIMIT 200
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)

    items = []
    for r in rows:
        d = dict(r)
        for k in ("old_effective_from", "new_effective_from"):
            if d.get(k) is not None:
                d[k] = str(d[k])
        items.append(d)

    return {"changes": items, "count": len(items)}


@router.post("/changes/compute")
async def compute_changes(
    request: Request,
    lineage: str | None = Query(default=None),
    use_llm: bool = Query(default=True),
):
    """Trigger F2 clause diff computation across supersession pairs."""
    pool = request.app.state.pool
    count = await compute_diffs_for_all_pairs(
        pool, use_llm=use_llm, lineage_filter=lineage
    )
    return {"status": "ok", "rows_written": count}
