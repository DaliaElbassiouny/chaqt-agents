"""Thin client for the CHAQT admin API.

Auth: POST /api/v1/auth/login -> { accessToken, refreshToken, user, plan }
Users: GET /api/v1/admin/users?search=&page=&limit=
Notifications: POST /api/v1/admin/notifications
"""
from __future__ import annotations

import time
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from shared.config import get_config


class ChaqtClient:
    def __init__(self) -> None:
        self._cfg = get_config()
        self._token: str | None = None
        self._token_ts: float = 0.0
        # Refresh the access token every ~30 min to be safe.
        self._token_ttl = 30 * 60

    @property
    def base(self) -> str:
        return self._cfg.chaqt_api_base.rstrip("/")

    @retry(
        retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def _login(self) -> str:
        r = httpx.post(
            f"{self.base}/api/v1/auth/login",
            json={
                "email": self._cfg.chaqt_admin_email,
                "password": self._cfg.chaqt_admin_password,
            },
            timeout=30.0,
        )
        r.raise_for_status()
        data = r.json()
        token = data.get("accessToken") or data.get("access_token")
        if not token:
            raise RuntimeError(f"Login response missing access token: {list(data)}")
        return token

    def token(self) -> str:
        if not self._token or (time.time() - self._token_ts) > self._token_ttl:
            self._token = self._login()
            self._token_ts = time.time()
        return self._token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token()}",
            "Content-Type": "application/json",
        }

    @retry(
        retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def list_users(self, *, search: str = "", page: int = 1, limit: int = 100) -> dict[str, Any]:
        r = httpx.get(
            f"{self.base}/api/v1/admin/users",
            params={"search": search, "page": page, "limit": limit},
            headers=self._headers(),
            timeout=30.0,
        )
        r.raise_for_status()
        return r.json()

    def iter_all_users(self, *, page_size: int = 100):
        page = 1
        seen = 0
        while True:
            resp = self.list_users(page=page, limit=page_size)
            items = (
                resp.get("items")
                or resp.get("data")
                or resp.get("users")
                or (resp if isinstance(resp, list) else [])
            )
            if not items:
                break
            for u in items:
                seen += 1
                yield u
            if len(items) < page_size:
                break
            page += 1

    def send_notification(
        self,
        *,
        user_ids: list[str],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send an in-app notification to one or more CHAQT users."""
        r = httpx.post(
            f"{self.base}/api/v1/admin/notifications",
            headers=self._headers(),
            json={
                "target": {"type": "users", "userIds": user_ids},
                "title": title,
                "body": body,
                "data": data or {},
            },
            timeout=30.0,
        )
        r.raise_for_status()
        return r.json()
