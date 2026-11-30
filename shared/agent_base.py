"""Base class every agent inherits from.

Handles the mechanics so each agent is just: `name`, `system_prompt`, and `run()`.
"""
from __future__ import annotations

import json
import traceback
from contextlib import contextmanager
from typing import Any

from shared import db
from shared.claude import ClaudeResult
from shared.logger import get_logger


class Agent:
    name: str = "base"  # override

    def __init__(self) -> None:
        self.log = get_logger(self.name)

    # Agents override this. It should produce a ClaudeResult (or raise).
    def run(self) -> ClaudeResult:
        raise NotImplementedError

    # ---------- helpers for subclasses ----------

    def record_insight(
        self,
        *,
        run_id: int,
        kind: str,
        headline: str,
        body: str | None = None,
        subject: str | None = None,
        evidence: dict[str, Any] | None = None,
        severity: int = 2,
    ) -> int:
        return db.insert_returning(
            """
            INSERT INTO insights
              (agent_name, run_id, kind, subject, headline, body, evidence, severity)
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            RETURNING id
            """,
            (
                self.name,
                run_id,
                kind,
                subject,
                headline,
                body,
                json.dumps(evidence or {}),
                severity,
            ),
        )

    def read_memory(self, key: str, default: Any = None) -> Any:
        row = db.fetch_one(
            "SELECT value FROM agent_memory WHERE agent_name = %s AND key = %s",
            (self.name, key),
        )
        return row["value"] if row else default

    def write_memory(self, key: str, value: Any) -> None:
        db.execute(
            """
            INSERT INTO agent_memory (agent_name, key, value, updated_at)
            VALUES (%s, %s, %s::jsonb, NOW())
            ON CONFLICT (agent_name, key) DO UPDATE SET
              value = EXCLUDED.value,
              updated_at = NOW()
            """,
            (self.name, key, json.dumps(value)),
        )

    # ---------- lifecycle ----------

    @contextmanager
    def _run_record(self):
        run_id = db.insert_returning(
            """
            INSERT INTO agent_runs (agent_name, status)
            VALUES (%s, 'running')
            RETURNING id
            """,
            (self.name,),
        )
        self.log.info("agent.run.started", run_id=run_id)
        try:
            yield run_id
        except Exception as e:
            db.execute(
                """
                UPDATE agent_runs
                   SET status = 'failed',
                       finished_at = NOW(),
                       error = %s
                 WHERE id = %s
                """,
                (f"{type(e).__name__}: {e}\n{traceback.format_exc()[:4000]}", run_id),
            )
            self.log.error("agent.run.failed", run_id=run_id, error=str(e))
            raise

    def execute(self) -> int:
        """Public entry point. Returns the run_id."""
        with self._run_record() as run_id:
            self.current_run_id = run_id
            result = self.run()
            db.execute(
                """
                UPDATE agent_runs
                   SET status = 'succeeded',
                       finished_at = NOW(),
                       model = %s,
                       input_tokens = %s,
                       output_tokens = %s,
                       cost_usd = %s,
                       summary = %s
                 WHERE id = %s
                """,
                (
                    result.model,
                    result.input_tokens + result.cache_read_tokens + result.cache_creation_tokens,
                    result.output_tokens,
                    result.cost_usd,
                    (result.text or "")[:2000],
                    run_id,
                ),
            )
            self.log.info(
                "agent.run.succeeded",
                run_id=run_id,
                cost_usd=result.cost_usd,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
            return run_id
