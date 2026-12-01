"""Thin Apollo.io client. We use people/search to source CHAQT's ICP.

We keep this client minimal — the agent pre-filters, so we don't burn
Apollo credits on scattershot queries.
"""
from __future__ import annotations

import os
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential


APOLLO_BASE = "https://api.apollo.io/api/v1"


def _api_key() -> str:
    k = os.environ.get("APOLLO_API_KEY", "").strip()
    if not k:
        raise RuntimeError("APOLLO_API_KEY not set")
    return k


def _headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-cache",
        "Content-Type": "application/json",
        "accept": "application/json",
        "x-api-key": _api_key(),
    }


@retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)
def mixed_people_search(
    *,
    person_titles: list[str] | None = None,
    person_locations: list[str] | None = None,
    person_seniorities: list[str] | None = None,
    q_keywords: str | None = None,
    page: int = 1,
    per_page: int = 25,
) -> dict[str, Any]:
    """Search Apollo for people matching our ICP criteria.

    Uses the public API endpoint /api/v1/people/search (not the web-only
    /mixed_people/search which 422's without a session cookie).
    Documented at https://docs.apollo.io/reference/people-search.
    """
    payload: dict[str, Any] = {"page": page, "per_page": per_page}
    if person_titles:
        payload["person_titles"] = person_titles
    if person_locations:
        payload["person_locations"] = person_locations
    if person_seniorities:
        payload["person_seniorities"] = person_seniorities
    if q_keywords:
        payload["q_keywords"] = q_keywords

    r = httpx.post(
        f"{APOLLO_BASE}/people/search",
        headers=_headers(),
        json=payload,
        timeout=45.0,
    )
    if r.status_code >= 400:
        # Surface the actual Apollo error body — the default raise_for_status
        # hides it and we need it to debug plan/permission issues.
        raise httpx.HTTPStatusError(
            f"Apollo /people/search returned {r.status_code}: {r.text[:500]}",
            request=r.request,
            response=r,
        )
    return r.json()


@retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)
def enrich_person(*, email: str | None = None, linkedin_url: str | None = None) -> dict[str, Any]:
    """Enrich a single person — reveals email if we have another identifier.
    Costs an Apollo credit on success.
    """
    payload: dict[str, Any] = {"reveal_personal_emails": True}
    if email:
        payload["email"] = email
    if linkedin_url:
        payload["linkedin_url"] = linkedin_url
    r = httpx.post(
        f"{APOLLO_BASE}/people/match",
        headers=_headers(),
        json=payload,
        timeout=45.0,
    )
    r.raise_for_status()
    return r.json()
