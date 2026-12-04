"""Thin Reamaze API client.

Authenticates with HTTP Basic (login email as username, API token as password).
Used by agents.replies_watcher to pull recent conversations and surface any
reply to an outreach email we sent.

Env vars:
    REAMAZE_BRAND        - subdomain (e.g. "chaqtapp")
    REAMAZE_API_TOKEN    - API token from Reamaze -> Settings -> Developer
    REAMAZE_LOGIN_EMAIL  - admin email used for Basic auth
                           (any Reamaze admin's email works)

API reference: https://www.reamaze.com/api
"""
from __future__ import annotations

import os
from typing import Any, Iterator

import httpx


_DEFAULT_TIMEOUT = 25


class ReamazeError(Exception):
    pass


class ReamazeClient:
    def __init__(
        self,
        brand: str | None = None,
        api_token: str | None = None,
        login_email: str | None = None,
    ):
        self.brand = (brand or os.environ.get("REAMAZE_BRAND") or "").strip()
        self.api_token = (api_token or os.environ.get("REAMAZE_API_TOKEN") or "").strip()
        self.login_email = (login_email or os.environ.get("REAMAZE_LOGIN_EMAIL") or "").strip()
        if not self.brand:
            raise ReamazeError("REAMAZE_BRAND is not set")
        if not self.api_token:
            raise ReamazeError("REAMAZE_API_TOKEN is not set")
        if not self.login_email:
            raise ReamazeError(
                "REAMAZE_LOGIN_EMAIL is not set (any Reamaze admin email)"
            )

    @property
    def base_url(self) -> str:
        return f"https://{self.brand}.reamaze.io/api/v1"

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        try:
            resp = httpx.get(
                url,
                params=params or {},
                auth=(self.login_email, self.api_token),
                headers={"Accept": "application/json"},
                timeout=_DEFAULT_TIMEOUT,
                follow_redirects=True,
            )
        except httpx.RequestError as e:
            raise ReamazeError(f"Reamaze GET {path} transport error: {type(e).__name__}")
        if resp.status_code >= 400:
            raise ReamazeError(
                f"Reamaze GET {path} -> {resp.status_code}: {resp.text[:400]}"
            )
        try:
            return resp.json()
        except Exception as e:
            raise ReamazeError(f"Reamaze GET {path} non-JSON: {e}")

    def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        try:
            resp = httpx.post(
                url,
                json=data,
                auth=(self.login_email, self.api_token),
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=_DEFAULT_TIMEOUT,
                follow_redirects=True,
            )
        except httpx.RequestError as e:
            raise ReamazeError(f"Reamaze POST {path} transport error: {type(e).__name__}")
        if resp.status_code >= 400:
            raise ReamazeError(
                f"Reamaze POST {path} -> {resp.status_code}: {resp.text[:400]}"
            )
        try:
            return resp.json()
        except Exception:
            return {}

    # --- Reads ---

    def list_conversations(
        self,
        updated_since_iso: str | None = None,
        page: int = 1,
        for_tag: str | None = None,
    ) -> dict[str, Any]:
        """List conversations, newest-first.

        Reamaze's /conversations endpoint supports a few filters. We page
        through up to a few pages per poll so this stays bounded.
        """
        params: dict[str, Any] = {"page": page, "sort": "changed"}
        if updated_since_iso:
            params["filter[changed_since]"] = updated_since_iso
        if for_tag:
            params["filter[tag]"] = for_tag
        return self._get("/conversations", params=params)

    def get_conversation(self, slug: str) -> dict[str, Any]:
        return self._get(f"/conversations/{slug}")

    def list_messages(self, slug: str, page: int = 1) -> dict[str, Any]:
        return self._get(f"/conversations/{slug}/messages", params={"page": page})

    # --- Writes (only called by the auto-reply agent AFTER human approval) ---

    def post_message(
        self,
        slug: str,
        body: str,
        visibility: str = "regular",
    ) -> dict[str, Any]:
        """Post a reply into an existing conversation.

        visibility: 'regular' (sent to the customer) or 'internal' (staff note).
        We default to 'regular'; auto-reply suggestions start as drafts that a
        human approves in the dashboard before this is called.
        """
        return self._post(
            f"/conversations/{slug}/messages",
            {"message": {"body": body, "visibility": visibility}},
        )

    def iter_recent_conversations(
        self,
        updated_since_iso: str | None,
        max_pages: int = 3,
    ) -> Iterator[dict[str, Any]]:
        """Walk recent conversations across up to max_pages (newest-first)."""
        for p in range(1, max_pages + 1):
            try:
                data = self.list_conversations(
                    updated_since_iso=updated_since_iso, page=p
                )
            except ReamazeError:
                return
            convs = data.get("conversations") or data.get("items") or []
            if not convs:
                return
            for c in convs:
                yield c
