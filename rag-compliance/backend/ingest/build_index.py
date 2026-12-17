"""
ingest/build_index.py — End-to-end ingest: PDF -> parse -> chunk -> embed -> upsert DB
followed by order-independent second-pass supersession linking & bitemporal status recompute.

Manifest-aware: reads data/raw/{rbi,sebi}_manifest.json when present to preserve
canonical document_id, lineage_id, effective_from, and explicit supersession chains,
while also running regex-based metadata & supersession detection on the PDF text.

Usage:
    python -m ingest.build_index --dir data/raw/rbi --regulator RBI
    python -m ingest.build_index --dir data/raw/sebi --regulator SEBI --rebuild
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import asyncpg
from loguru import logger
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import settings
from app.core.db import ensure_schema
from app.services.embedder import embedder
from ingest.chunk import chunk_document
from ingest.extract_metadata import (
    detect_supersessions,
    extract_metadata,
    normalize_circular_no,
)
from ingest.parse_pdf import pages_to_document_text, parse_pdf

_PKG_ROOT = Path(__file__).resolve().parent.parent
_DATA_RAW = (
    _PKG_ROOT / "data" / "raw"
    if (_PKG_ROOT / "data" / "raw").exists()
    else _PKG_ROOT.parent / "data" / "raw"
)

_DOC_UPSERT = """
INSERT INTO documents
    (document_id, regulator, circular_no, title, doc_type, issue_date,
     effective_date, effective_from, effective_date_inferred, date_confidence,
     lineage_id, status, source_url, content_hash, parse_ok, meta_confidence)
VALUES ($1,$2,$3,$4,$5,$6,$7,$7,$8,$9,$10,'active',$11,$12,$13,$14)
ON CONFLICT (document_id) DO UPDATE
    SET circular_no=COALESCE(EXCLUDED.circular_no, documents.circular_no),
        title=COALESCE(EXCLUDED.title, documents.title),
        doc_type=COALESCE(EXCLUDED.doc_type, documents.doc_type),
        issue_date=COALESCE(EXCLUDED.issue_date, documents.issue_date),
        effective_date=COALESCE(EXCLUDED.effective_date, documents.effective_date),
        effective_from=COALESCE(EXCLUDED.effective_from, documents.effective_from),
        effective_date_inferred=EXCLUDED.effective_date_inferred,
        date_confidence=GREATEST(COALESCE(documents.date_confidence, 0), EXCLUDED.date_confidence),
        lineage_id=COALESCE(EXCLUDED.lineage_id, documents.lineage_id),
        content_hash=EXCLUDED.content_hash,
        parse_ok=EXCLUDED.parse_ok,
        meta_confidence=EXCLUDED.meta_confidence,
        retrieved_at=now()
"""

_CHUNK_UPSERT = """
INSERT INTO chunks
    (document_id, chunk_index, section, text, token_count, embed_model, embedding)
VALUES ($1,$2,$3,$4,$5,$6,$7::vector)
ON CONFLICT (document_id, chunk_index) DO UPDATE
    SET section=EXCLUDED.section,
        text=EXCLUDED.text,
        token_count=EXCLUDED.token_count,
        embed_model=EXCLUDED.embed_model,
        embedding=EXCLUDED.embedding
"""

_SUPERSESSION_UPSERT = """
INSERT INTO supersessions (new_doc_id, old_doc_id, relation, evidence_text, confidence, verified)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (new_doc_id, old_doc_id, relation) DO NOTHING
"""


def _load_manifest_map() -> dict[str, dict[str, Any]]:
    """Load both RBI and SEBI manifests keyed by document_id."""
    by_id: dict[str, dict[str, Any]] = {}
    for fname in ("rbi_manifest.json", "sebi_manifest.json"):
        path = _DATA_RAW / fname
        if not path.exists():
            continue
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("document_id"):
                        by_id[item["document_id"]] = item
        except Exception as exc:
            logger.warning(f"Failed reading {path}: {exc}")
    return by_id


def _parse_iso(val: Any) -> date | None:
    if isinstance(val, date):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return date.fromisoformat(val.strip()[:10])
        except ValueError:
            return None
    return None


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


async def ingest_file(
    pool: asyncpg.Pool,
    pdf_path: Path,
    regulator: str,
    force: bool = False,
    embed_model: str = settings.embed_model,
    manifest_map: dict[str, dict[str, Any]] | None = None,
) -> dict:
    """Ingest a single PDF (chunks + embeddings + metadata). Linking runs in second pass."""
    result = {"path": str(pdf_path), "ok": False, "chunks": 0, "doc_id": None}
    manifest_entry = (manifest_map or {}).get(pdf_path.stem)

    # 1. Hash check
    content_hash = _file_hash(pdf_path)
    async with pool.acquire() as conn:
        existing_id = await conn.fetchval(
            "SELECT document_id FROM documents WHERE content_hash = $1", content_hash
        )
    if existing_id and not force:
        logger.debug(f"Skipping unchanged: {pdf_path.name}")
        result["ok"] = True
        result["skipped"] = True
        result["doc_id"] = existing_id
        return result

    # 2. Parse
    pages = parse_pdf(pdf_path)
    text = pages_to_document_text(pages)
    parse_ok = any(p["ok"] for p in pages)
    if not text:
        logger.error(f"No text extracted from {pdf_path.name}")
        result["error"] = "no text"
        return result

    # 3. Extract metadata (manifest overrides canonical doc_id / lineage_id when present)
    forced_doc_id = manifest_entry["document_id"] if manifest_entry else None
    meta = extract_metadata(text, pdf_path, regulator, document_id=forced_doc_id)
    doc_id = meta["document_id"]
    result["doc_id"] = doc_id

    circular_no = (manifest_entry.get("circular_no") if manifest_entry else None) or meta.get("circular_no")
    title = (manifest_entry.get("title") if manifest_entry else None) or meta.get("title")
    doc_type = (manifest_entry.get("doc_type") if manifest_entry else None) or meta.get("doc_type")
    issue_date = meta.get("issue_date") or (_parse_iso(manifest_entry.get("issue_date")) if manifest_entry else None)
    eff_from = (
        (_parse_iso(manifest_entry.get("effective_from")) if manifest_entry else None)
        or meta.get("effective_from")
        or issue_date
    )
    lineage_id = manifest_entry.get("lineage_id") if manifest_entry else None
    source_url = (manifest_entry.get("url") or manifest_entry.get("url_page")) if manifest_entry else meta.get("source_url")

    # 4. Upsert document
    async with pool.acquire() as conn:
        await conn.execute(
            _DOC_UPSERT,
            doc_id,
            regulator,
            circular_no,
            title,
            doc_type,
            issue_date,
            eff_from,
            meta.get("effective_date_inferred", False),
            meta.get("date_confidence", 0.0),
            lineage_id,
            source_url or str(pdf_path),
            content_hash,
            parse_ok,
            meta.get("meta_confidence", 0.5),
        )

    # 5. Chunk
    chunks = chunk_document(text, doc_id)
    if not chunks:
        logger.warning(f"No chunks produced for {pdf_path.name}")
        return result

    # 6. Embed in batch
    texts = [c["text"] for c in chunks]
    embeddings = embedder.encode_passages(texts)

    # 7. Upsert chunks
    async with pool.acquire() as conn:
        for c, emb in zip(chunks, embeddings):
            vec_str = "[" + ",".join(str(v) for v in emb.tolist()) + "]"
            await conn.execute(
                _CHUNK_UPSERT,
                doc_id,
                c["chunk_index"],
                c.get("section"),
                c["text"],
                c.get("token_count", 0),
                embed_model,
                vec_str,
            )

    result["ok"] = True
    result["chunks"] = len(chunks)
    logger.success(f"Ingested {pdf_path.name}: {len(chunks)} chunks, doc_id={doc_id}")
    return result


def _match_target_doc(
    old_ref: str,
    old_ref_norm: str,
    new_doc_id: str,
    docs: list[dict],
) -> str | None:
    """Match a supersession reference against all known documents (order-independent)."""
    for d in docs:
        if d["document_id"] == new_doc_id:
            continue
        circ_norm = normalize_circular_no(d.get("circular_no"))
        doc_norm = normalize_circular_no(d["document_id"])
        if old_ref_norm and (
            (circ_norm and (old_ref_norm == circ_norm or old_ref_norm in circ_norm or circ_norm in old_ref_norm))
            or (doc_norm and old_ref_norm == doc_norm)
        ):
            return d["document_id"]

    ref_lower = old_ref.lower()
    if len(ref_lower) >= 15:
        for d in docs:
            if d["document_id"] == new_doc_id:
                continue
            title = (d.get("title") or "").lower()
            if title and (ref_lower in title or title in ref_lower):
                return d["document_id"]
    return None


async def link_all_supersessions(pool: asyncpg.Pool) -> int:
    """
    Order-independent second pass:
    1. Applies explicit manifest supersession/amendment edges where both docs exist in DB.
    2. Scans all stored documents' chunks with regex to detect additional supersession edges.
    3. Runs recompute_status() to close intervals & assign lineage_id.
    """
    manifest_map = _load_manifest_map()

    async with pool.acquire() as conn:
        doc_rows = await conn.fetch(
            "SELECT document_id, circular_no, title, issue_date, effective_from FROM documents"
        )
        docs = [dict(r) for r in doc_rows]
        if not docs:
            return 0
        doc_id_set = {d["document_id"] for d in docs}

        links_added = 0

        # Pass 2A: Explicit manifest edges (supersedes / withdraws / amends)
        for doc_id in doc_id_set:
            entry = manifest_map.get(doc_id)
            if not entry:
                continue
            for rel_key, rel_name in (
                ("supersedes", "supersedes"),
                ("withdraws", "withdraws"),
                ("amends", "amends"),
            ):
                targets = entry.get(rel_key) or []
                if isinstance(targets, str):
                    targets = [targets]
                for old_id in targets:
                    if old_id in doc_id_set and old_id != doc_id:
                        evidence = entry.get("supersession_evidence") or f"Manifest {rel_name}: {doc_id} -> {old_id}"
                        res = await conn.execute(
                            _SUPERSESSION_UPSERT,
                            doc_id,
                            old_id,
                            rel_name,
                            evidence[:300],
                            0.95,
                            bool(entry.get("supersession_verified", False)),
                        )
                        if res.endswith("1"):
                            links_added += 1

        # Pass 2B: Regex-detected edges across stored chunks
        for d in docs:
            doc_id = d["document_id"]
            chunk_rows = await conn.fetch(
                "SELECT text FROM chunks WHERE document_id = $1 ORDER BY chunk_index",
                doc_id,
            )
            full_text = "\n".join(r["text"] for r in chunk_rows)
            if not full_text:
                continue

            detected = detect_supersessions(full_text, doc_id)
            for sup in detected:
                old_doc_id = _match_target_doc(
                    sup["old_ref"],
                    sup["old_ref_normalized"],
                    doc_id,
                    docs,
                )
                if old_doc_id and old_doc_id != doc_id:
                    res = await conn.execute(
                        _SUPERSESSION_UPSERT,
                        doc_id,
                        old_doc_id,
                        sup["relation"],
                        sup["evidence_text"],
                        0.75,
                        False,
                    )
                    if res.endswith("1"):
                        links_added += 1

        await conn.execute("SELECT recompute_status()")

    logger.info(
        f"Second-pass linking complete: {links_added} new supersession edge(s); statuses recomputed"
    )
    return links_added


async def run_ingest(
    directory: Path,
    regulator: str,
    force: bool = False,
    manifest_out: Path | None = None,
) -> None:
    """Ingest all PDFs in a directory, then run second-pass linking."""
    pdfs = sorted(directory.rglob("*.pdf"))
    if not pdfs:
        logger.warning(f"No PDFs found in {directory}")
        return

    logger.info(f"Found {len(pdfs)} PDFs in {directory} (regulator={regulator})")
    manifest_map = _load_manifest_map()
    pool = await asyncpg.create_pool(dsn=settings.database_url, min_size=2, max_size=5)
    await ensure_schema(pool)

    results = []
    for pdf in tqdm(pdfs, desc="Ingesting"):
        r = await ingest_file(pool, pdf, regulator, force=force, manifest_map=manifest_map)
        results.append(r)

    await link_all_supersessions(pool)
    await pool.close()

    ok = sum(1 for r in results if r.get("ok"))
    skip = sum(1 for r in results if r.get("skipped"))
    total_chunks = sum(r.get("chunks", 0) for r in results)
    logger.info(f"Ingest complete: {ok}/{len(results)} ok, {skip} skipped, {total_chunks} chunks")

    if manifest_out:
        manifest_out.write_text(json.dumps(results, indent=2, default=str))
        logger.info(f"Manifest saved to {manifest_out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build vector index from PDFs")
    parser.add_argument("--dir", help="Directory of PDFs")
    parser.add_argument("--regulator", choices=["RBI", "SEBI"])
    parser.add_argument("--rebuild", action="store_true", help="Force re-embed all")
    parser.add_argument("--manifest-out", help="Save ingest summary JSON")
    parser.add_argument(
        "--link-only",
        action="store_true",
        help="Only run second-pass supersession linking + recompute_status()",
    )
    args = parser.parse_args()

    if args.link_only:
        async def _link():
            pool = await asyncpg.create_pool(dsn=settings.database_url, min_size=1, max_size=3)
            await ensure_schema(pool)
            await link_all_supersessions(pool)
            await pool.close()

        asyncio.run(_link())
    else:
        if not args.dir or not args.regulator:
            parser.error("--dir and --regulator are required unless --link-only is set")
        asyncio.run(
            run_ingest(
                Path(args.dir),
                args.regulator,
                force=args.rebuild,
                manifest_out=Path(args.manifest_out) if args.manifest_out else None,
            )
        )
