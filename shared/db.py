"""Postgres connection pool shared across all agents."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from shared.config import get_config


_pool: ConnectionPool | None = None


def _dsn() -> str:
    c = get_config()
    return (
        f"postgresql://{c.postgres_user}:{c.postgres_password}"
        f"@{c.postgres_host}:{c.postgres_port}/{c.postgres_db}"
    )


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=_dsn(),
            min_size=1,
            max_size=5,
            open=True,
        )
    return _pool


@contextmanager
def conn():
    with pool().connection() as c:
        yield c


def fetch_all(sql: str, params: tuple | list | None = None) -> list[dict[str, Any]]:
    with conn() as c:
        with c.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params or ())
            return list(cur.fetchall())


def fetch_one(sql: str, params: tuple | list | None = None) -> dict[str, Any] | None:
    with conn() as c:
        with c.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params or ())
            row = cur.fetchone()
            return dict(row) if row else None


def execute(sql: str, params: tuple | list | None = None) -> int:
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(sql, params or ())
            return cur.rowcount


def insert_returning(sql: str, params: tuple | list | None = None) -> Any:
    """Run an INSERT ... RETURNING id and return the id (or any single value)."""
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(sql, params or ())
            row = cur.fetchone()
            return row[0] if row else None
