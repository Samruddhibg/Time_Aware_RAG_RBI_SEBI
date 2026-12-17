"""
core/db.py — asyncpg connection pool with pgvector type registration and schema bootstrap.
"""
from __future__ import annotations

from pathlib import Path

import asyncpg
from loguru import logger

from app.core.config import settings

_pool: asyncpg.Pool | None = None
_SCHEMA_PATH = Path(__file__).resolve().parent.parent.parent / "ingest" / "schema.sql"


async def get_pool() -> asyncpg.Pool:
    """Return the shared connection pool, creating it on first call."""
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=settings.database_url,
            min_size=2,
            max_size=10,
            command_timeout=30,
            init=_init_connection,
        )
        logger.info("asyncpg pool created (min=2, max=10)")
        await ensure_schema(_pool)
    return _pool


async def ensure_schema(pool: asyncpg.Pool) -> None:
    """Apply idempotent schema.sql migrations if present."""
    if not _SCHEMA_PATH.exists():
        logger.warning(f"Schema file not found at {_SCHEMA_PATH}")
        return
    sql = _SCHEMA_PATH.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        await conn.execute(sql)
    logger.info("Database schema verified/migrated")


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Called on every new connection — register pgvector codec."""
    await conn.execute("SET search_path TO public")
    await conn.set_type_codec(
        "vector",
        encoder=_encode_vector,
        decoder=_decode_vector,
        schema="public",
        format="text",
    )


def _encode_vector(value: list[float] | str) -> str:
    if isinstance(value, str):
        return value
    return "[" + ",".join(str(v) for v in value) + "]"


def _decode_vector(value: str) -> list[float]:
    return [float(v) for v in value.strip("[]").split(",")]


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("asyncpg pool closed")
