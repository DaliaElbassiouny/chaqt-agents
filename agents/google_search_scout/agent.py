"""Google Search Scout — discover coach/creator websites via free SERP
scraping (DuckDuckGo HTML endpoint, no API key).

Flow per run:
  1. Load seed queries (env override SCOUT_SEED_QUERIES, else defaults).
  2. For each query: run a search, skip blocked domains, insert new
     URLs into discovered_urls with ON CONFLICT DO NOTHING.
  3. Light rate-limit (one search per ~10 s) so we stay polite.

No API key. No credit cost. Max 5 queries per run by default = ~50 s
of run time every 6 h.
"""
from __future__ import annotations

import json
import os
import random
from typing import Any
from urllib.parse import urlparse

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.web_search import DuckDuckGoClient, WebSearchError


DEFAULT_QUERIES = [
    '"life coach" "accepting clients"',
    '"life coach" "work with me"',
    '"life coach" "book a call"',
    '"business coach" "book a discovery call"',
    '"business coach" "coaching packages"',
    '"career coach" "coaching package"',
    '"career coach" "work with me"',
    '"mindset coach" "1:1 coaching"',
    '"relationship coach" "book a call"',
    '"executive coach" "coaching package"',
    '"health coach" "accepting clients"',
    '"wellness coach" "work with me"',
    '"confidence coach" "book a call"',
    '"leadership coach" "coaching programs"',
    '"ADHD coach" "work with me"',
    '"anxiety coach" "book a session"',
    '"nutrition coach" "work with me"',
    '"financial coach" "coaching services"',
    '"spiritual coach" "work with me"',
    '"parenting coach" "accepting clients"',
    '"relationship therapist" "accepting clients"',
    '"psychotherapist" "accepting new clients"',
    '"family lawyer" "free consultation"',
    '"immigration lawyer" "book a consultation"',
    '"business lawyer" "free consultation"',
]

# Domains we DON'T want to scrape (locked, ToS-hostile, or irrelevant)
BLOCKED_DOMAINS = {
    "linkedin.com", "instagram.com", "facebook.com", "twitter.com", "x.com",
    "tiktok.com", "youtube.com", "youtu.be", "pinterest.com", "reddit.com",
    "yelp.com", "indeed.com", "glassdoor.com", "upwork.com", "fiverr.com",
    "amazon.com", "noomii.com", "coachtrainingedu.com", "medium.com",
    "quora.com", "wikipedia.org", "psychologytoday.com",
}


def _load_queries() -> list[str]:
    raw = os.environ.get("SCOUT_SEED_QUERIES", "").strip()
    if raw:
        return [q.strip() for q in raw.split("||") if q.strip()]
    return list(DEFAULT_QUERIES)


def _is_blocked_domain(url: str) -> bool:
    try:
        host = (urlparse(url).netloc or "").lower().replace("www.", "")
    except Exception:
        return True
    if not host:
        return True
    for blocked in BLOCKED_DOMAINS:
        if host == blocked or host.endswith("." + blocked):
            return True
    return False


class GoogleSearchScoutAgent(Agent):
    name = "google_search_scout"

    def run(self):
        queries = _load_queries()
        max_queries = int(os.environ.get("SCOUT_MAX_QUERIES", "5"))
        random.shuffle(queries)
        queries = queries[:max_queries]

        client = DuckDuckGoClient()
        total_searched = 0
        total_inserted = 0
        per_query: list[dict[str, Any]] = []

        for q in queries:
            try:
                results = client.search(q, max_results=20)
            except WebSearchError as e:
                self.log.warning("google_scout.search_failed", query=q, error=str(e))
                per_query.append({"query": q, "inserted": 0, "error": str(e)})
                # On rate-limit, stop this run so we don't dig deeper.
                if str(e) == "rate_limited":
                    break
                continue

            inserted = 0
            for r in results:
                if _is_blocked_domain(r.url):
                    continue
                try:
                    row = db.fetch_one(
                        """
                        INSERT INTO discovered_urls (url, source, query, snippet)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (url) DO NOTHING
                        RETURNING id
                        """,
                        (r.url, self.name, q, (r.snippet or None)),
                    )
                    if row and row.get("id"):
                        inserted += 1
                except Exception:
                    self.log.exception("google_scout.insert_failed", url=r.url)

            total_searched += 1
            total_inserted += inserted
            per_query.append({
                "query": q,
                "results": len(results),
                "inserted": inserted,
            })

        if total_inserted:
            self.record_insight(
                run_id=self.current_run_id,
                kind="google_search_scout_run",
                headline=(
                    f"Google Scout: discovered {total_inserted} new URLs "
                    f"across {total_searched} queries"
                ),
                body=json.dumps(per_query, indent=2),
                severity=1,
                evidence={"source": "duckduckgo"},
            )

        return ClaudeResult(
            text=json.dumps({
                "queries_run": total_searched,
                "urls_inserted": total_inserted,
                "per_query": per_query,
            }),
            input_tokens=0, output_tokens=0,
            cache_read_tokens=0, cache_creation_tokens=0,
            cost_usd=0.0, model="(no-model/google_search_scout)", raw=None,
        )
