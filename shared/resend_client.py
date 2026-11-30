"""Thin Resend client for sending outreach emails."""
from __future__ import annotations

from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from shared.config import get_config


RESEND_BASE = "https://api.resend.com"


def _headers() -> dict[str, str]:
    cfg = get_config()
    return {
        "Authorization": f"Bearer {cfg.resend_api_key}",
        "Content-Type": "application/json",
    }


@retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)
def send_email(
    *,
    to: str,
    subject: str,
    html: str | None = None,
    text: str | None = None,
    reply_to: str | None = None,
    from_override: str | None = None,
    tags: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    cfg = get_config()
    payload: dict[str, Any] = {
        "from": from_override or cfg.resend_from,
        "to": [to],
        "subject": subject,
    }
    if html:
        payload["html"] = html
    if text:
        payload["text"] = text
    if reply_to:
        payload["reply_to"] = reply_to
    if tags:
        payload["tags"] = tags

    r = httpx.post(
        f"{RESEND_BASE}/emails", headers=_headers(), json=payload, timeout=30.0
    )
    r.raise_for_status()
    return r.json()
