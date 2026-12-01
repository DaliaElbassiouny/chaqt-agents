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
        f"{APOLLO_BASE}/mixed_people/api_search",
        headers=_headers(),
        json=payload,
        timeout=45.0,
    )
    if r.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"Apollo /mixed_people/api_search returned {r.status_code}: {r.text[:500]}",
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
def enrich_person(
    *,
    person_id: str | None = None,
    email: str | None = None,
    linkedin_url: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    organization_name: str | None = None,
) -> dict[str, Any]:
    """Enrich a single person — reveals email given some identifier.

    Use `person_id` (Apollo's id from a search) when you have it; it's the
    cheapest / most reliable match. Costs 1 Apollo lead credit on success.
    """
    payload: dict[str, Any] = {"reveal_personal_emails": True}
    if person_id:
        payload["id"] = person_id
    if email:
        payload["email"] = email
    if linkedin_url:
        payload["linkedin_url"] = linkedin_url
    if first_name:
        payload["first_name"] = first_name
    if last_name:
        payload["last_name"] = last_name
    if organization_name:
        payload["organization_name"] = organization_name

    r = httpx.post(
        f"{APOLLO_BASE}/people/match",
        headers=_headers(),
        json=payload,
        timeout=45.0,
    )
    if r.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"Apollo /people/match returned {r.status_code}: {r.text[:500]}",
            request=r.request,
            response=r,
        )
    return r.json()
