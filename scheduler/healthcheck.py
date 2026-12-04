"""Docker container healthcheck for the scheduler.

Runs independently of the (possibly hung) main scheduler process. It
asks Postgres: "How old is the scheduler's last heartbeat?" If it's
older than 10 minutes, the scheduler is hung and Docker should mark
the container unhealthy. The autoheal container will then recreate
this container.

Exit codes:
  0 — heartbeat is recent, scheduler is alive.
  1 — heartbeat is stale, DB unreachable, or any other error.
"""
from __future__ import annotations

import os
import sys


MAX_SILENCE_SECONDS = 600  # 10 minutes


def main() -> int:
    try:
        import psycopg
    except Exception as e:  # pragma: no cover
        print(f"healthcheck.import_failed: {e}", file=sys.stderr)
        return 1

    try:
        with psycopg.connect(
            host=os.environ["POSTGRES_HOST"],
            port=os.environ.get("POSTGRES_PORT", "5432"),
            dbname=os.environ["POSTGRES_DB"],
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            connect_timeout=5,
        ) as c:
            with c.cursor() as cur:
                cur.execute(
                    "SELECT EXTRACT(EPOCH FROM (NOW() - last_beat))::int "
                    "FROM scheduler_heartbeat WHERE id = 1"
                )
                row = cur.fetchone()
    except Exception as e:
        print(f"healthcheck.db_failed: {e}", file=sys.stderr)
        return 1

    if row is None:
        print("healthcheck.no_heartbeat_row", file=sys.stderr)
        return 1

    age = int(row[0])
    if age >= MAX_SILENCE_SECONDS:
        print(f"healthcheck.stale: last_beat {age}s ago", file=sys.stderr)
        return 1

    # Healthy.
    return 0


if __name__ == "__main__":
    sys.exit(main())
