"""PostHog HogQL client. Read-only — we never write events from here."""
from __future__ import annotations

from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from shared.config import get_config


class PostHogClient:
    def __init__(self) -> None:
        self._cfg = get_config()

    @property
    def _query_url(self) -> str:
        return (
            f"{self._cfg.posthog_api_base.rstrip('/')}"
            f"/api/environments/{self._cfg.posthog_project_id}/query/"
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._cfg.posthog_api_key}",
            "Content-Type": "application/json",
        }

    @retry(
        retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def hogql(self, sql: str) -> dict[str, Any]:
        """Run a HogQL query and return {columns, results, types}."""
        r = httpx.post(
            self._query_url,
            headers=self._headers(),
            json={"query": {"kind": "HogQLQuery", "query": sql}},
            timeout=60.0,
        )
        r.raise_for_status()
        return r.json()

    def rows(self, sql: str) -> list[dict[str, Any]]:
        """Return rows as list[dict] keyed by column name."""
        data = self.hogql(sql)
        cols: list[str] = data.get("columns") or []
        results: list[list[Any]] = data.get("results") or []
        return [dict(zip(cols, row)) for row in results]
