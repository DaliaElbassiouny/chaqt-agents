"""Tiny migration runner — applies new SQL files on scheduler startup.

Postgres' docker-entrypoint-initdb.d only runs on the FIRST container start.
For adding tables later, we need a runner that notices what's been applied.
"""
from __future__ import annotations

from pathlib import Path

from shared import db
from shared.logger import get_logger


log = get_logger("migrations")


def _ensure_table():
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS _migrations (
          name TEXT PRIMARY KEY,
          applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )


def _applied() -> set[str]:
    rows = db.fetch_all("SELECT name FROM _migrations")
    return {r["name"] for r in rows}


def run_pending(migrations_dir: str | Path = None) -> int:
    migrations_dir = Path(migrations_dir or Path(__file__).resolve().parent.parent / "migrations")
    _ensure_table()
    applied = _applied()

    pending = sorted(
        p for p in migrations_dir.glob("*.sql")
        if p.name not in applied
    )
    if not pending:
        return 0

    for p in pending:
        log.info("migrations.apply", name=p.name)
        sql = p.read_text()
        try:
            with db.conn() as c:
                with c.cursor() as cur:
                    cur.execute(sql)
                    cur.execute(
                        "INSERT INTO _migrations (name) VALUES (%s) ON CONFLICT DO NOTHING",
                        (p.name,),
                    )
                c.commit()
        except Exception:
            log.exception("migrations.failed", name=p.name)
            raise
    return len(pending)
