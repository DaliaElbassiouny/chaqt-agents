"""Website Crawler — fetch URLs discovered by Google Search Scout and
pull out emails, bio text, and headline. Promotes a successful pull
into targets so Writer can email them.

Flow per run:
  1. Pull up to MAX_PER_RUN pending discovered_urls (oldest first).
  2. For each: fetch + extract (polite throttle, size-capped).
  3. On a page that has BOTH an email and a bio/headline, upsert into
     targets and link discovered_urls.target_id.

Polite: ~1 fetch per 3 s, 15 URLs per run = ~45 s every 2 h.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import urlparse

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.web_crawler import WebCrawler, Extracted


MAX_PER_RUN = int(os.environ.get("WEBSITE_CRAWLER_MAX", "15"))


class WebsiteCrawlerAgent(Agent):
    name = "website_crawler"

    def run(self):
        rows = db.fetch_all(
            """
            SELECT id, url, query
              FROM discovered_urls
             WHERE crawled_at IS NULL
             ORDER BY discovered_at ASC
             LIMIT %s
            """,
            (MAX_PER_RUN,),
        )
        if not rows:
            return ClaudeResult(
                text=json.dumps({"scanned": 0, "promoted": 0}),
                input_tokens=0, output_tokens=0,
                cache_read_tokens=0, cache_creation_tokens=0,
                cost_usd=0.0, model="(no-model/website_crawler)", raw=None,
            )

        crawler = WebCrawler()
        scanned = 0
        promoted = 0
        details: list[dict[str, Any]] = []

        for r in rows:
            ext = crawler.extract(r["url"])
            scanned += 1
            if ext.error:
                status = ext.error[:40]
            elif not ext.primary_email:
                status = "no_email"
            else:
                status = "success"

            target_id = None
            if ext.primary_email and _looks_personal(ext):
                target_id = _upsert_target(ext, r["query"])
                if target_id:
                    promoted += 1

            try:
                db.execute(
                    """
                    UPDATE discovered_urls
                       SET crawled_at    = NOW(),
                           crawl_status  = %s,
                           primary_email = %s,
                           all_emails    = %s::jsonb,
                           page_title    = %s,
                           bio           = %s,
                           headline      = %s,
                           target_id     = %s
                     WHERE id = %s
                    """,
                    (
                        status,
                        ext.primary_email,
                        json.dumps(ext.emails) if ext.emails else None,
                        (ext.page_title or "")[:400] or None,
                        (ext.bio or "")[:2000] or None,
                        (ext.headline or "")[:400] or None,
                        target_id,
                        r["id"],
                    ),
                )
            except Exception:
                self.log.exception("website_crawler.update_failed", id=r["id"])

            details.append({
                "url": r["url"],
                "status": status,
                "email": ext.primary_email,
                "promoted": bool(target_id),
            })

        if promoted:
            self.record_insight(
                run_id=self.current_run_id,
                kind="website_crawler_run",
                headline=(
                    f"Website Crawler: promoted {promoted} new target(s) "
                    f"from {scanned} URL(s)"
                ),
                body=json.dumps(details, indent=2),
                severity=1,
                evidence={"source": "web_crawler"},
            )

        return ClaudeResult(
            text=json.dumps({"scanned": scanned, "promoted": promoted, "details": details}),
            input_tokens=0, output_tokens=0,
            cache_read_tokens=0, cache_creation_tokens=0,
            cost_usd=0.0, model="(no-model/website_crawler)", raw=None,
        )


def _looks_personal(ext: Extracted) -> bool:
    """Only promote when the page actually looks like a coach/creator
    personal site (a bio or headline present)."""
    return bool(ext.bio or ext.headline)


def _upsert_target(ext: Extracted, query: str | None) -> int | None:
    email = (ext.primary_email or "").lower()
    if not email:
        return None
    full_name = (
        _name_from_headline(ext.headline)
        or _name_from_title(ext.page_title)
        or email.split("@")[0]
    )
    website = ext.final_url
    bio = ext.bio or ext.headline or ""

    # Dedup via the lower(email) index from migration 005 — no ON CONFLICT
    # because we don't know for sure there's a UNIQUE on targets.email.
    try:
        existing = db.fetch_one(
            "SELECT id FROM targets WHERE lower(email) = %s LIMIT 1",
            (email,),
        )
        if existing and existing.get("id"):
            return existing["id"]
    except Exception:
        return None

    # Try the wide insert (needs migration 006's ALTER TABLE). If a
    # column is missing, fall back to the bare minimum.
    try:
        row = db.fetch_one(
            """
            INSERT INTO targets (full_name, email, bio, website, source)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                full_name[:200],
                email[:200],
                bio[:2000],
                website[:500],
                "website_crawler",
            ),
        )
        return row["id"] if row else None
    except Exception:
        try:
            row = db.fetch_one(
                """
                INSERT INTO targets (full_name, email, bio)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (full_name[:200], email[:200], bio[:2000]),
            )
            return row["id"] if row else None
        except Exception:
            return None


def _name_from_headline(headline: str | None) -> str | None:
    if not headline:
        return None
    m = re.search(r"\b([A-Z][a-z]+ [A-Z][a-z]+(?:[- ][A-Z][a-z]+)?)\b", headline)
    return m.group(1) if m else None


def _name_from_title(title: str | None) -> str | None:
    return _name_from_headline(title)
