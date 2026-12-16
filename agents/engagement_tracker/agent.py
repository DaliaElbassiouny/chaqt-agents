"""Engagement Tracker Agent -- polls Resend for opens/clicks/bounces and
updates outreach_sent timestamps.

Flow per run:
  1. Pull the most recent 100 emails from Resend API.
  2. For each one, match by recipient email + sent_at proximity.
  3. If Resend says opened / clicked / bounced and we do not have it set
     in outreach_sent, update COALESCE(existing, NOW()).

Idempotent: every run only sets columns that are still NULL.
Safe: READ-only on Resend. Nothing is posted back.
Needs a Resend Full-access API key in RESEND_READ_API_KEY (the default
RESEND_API_KEY is send-only and cannot read /emails).
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.config import get_config


MATCH_SENT_WITHIN_DAYS = 30
BATCH_LIMIT = 100


class EngagementTrackerAgent(Agent):
    name = "engagement_tracker"

    def run(self):
        cfg = get_config()
        api_key = (cfg.resend_read_api_key or cfg.resend_api_key or "").strip()
        if not api_key:
            self.log.warning("engagement_tracker.no_key")
            return ClaudeResult(
                text=json.dumps({"skipped": True, "reason": "no resend API key"}),
                input_tokens=0, output_tokens=0,
                cache_read_tokens=0, cache_creation_tokens=0,
                cost_usd=0.0, model="(no-model/engagement_tracker)", raw=None,
            )

        try:
            resp = httpx.get(
                "https://api.resend.com/emails",
                params={"limit": BATCH_LIMIT},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=30.0,
            )
            resp.raise_for_status()
        except Exception as e:
            self.log.warning("engagement_tracker.resend_failed", error=str(e))
            return ClaudeResult(
                text=json.dumps({"skipped": True, "reason": f"resend error: {e}"}),
                input_tokens=0, output_tokens=0,
                cache_read_tokens=0, cache_creation_tokens=0,
                cost_usd=0.0, model="(no-model/engagement_tracker)", raw=None,
            )

        payload: Any = resp.json()
        emails = payload.get("data", []) if isinstance(payload, dict) else []

        scanned = 0
        new_opens = 0
        new_clicks = 0
        new_bounces = 0

        for em in emails:
            scanned += 1
            to_list = em.get("to") or []
            if isinstance(to_list, list):
                recipient = (to_list[0] if to_list else "").strip().lower()
            else:
                recipient = str(to_list).strip().lower()
            if not recipient:
                continue

            last_event = (em.get("last_event") or "").lower()

            if last_event == "opened":
                res = db.execute(
                    """
                    UPDATE outreach_sent AS s
                       SET opened_at = COALESCE(s.opened_at, NOW())
                      FROM targets t
                     WHERE s.target_id = t.id
                       AND s.opened_at IS NULL
                       AND s.sent_at > NOW() - make_interval(days => %s)
                       AND lower(t.email) = %s
                    """,
                    (MATCH_SENT_WITHIN_DAYS, recipient),
                )
                if res and getattr(res, "rowcount", 0) > 0:
                    new_opens += res.rowcount
            elif last_event == "clicked":
                res = db.execute(
                    """
                    UPDATE outreach_sent AS s
                       SET opened_at  = COALESCE(s.opened_at, NOW()),
                           clicked_at = COALESCE(s.clicked_at, NOW())
                      FROM targets t
                     WHERE s.target_id = t.id
                       AND s.clicked_at IS NULL
                       AND s.sent_at > NOW() - make_interval(days => %s)
                       AND lower(t.email) = %s
                    """,
                    (MATCH_SENT_WITHIN_DAYS, recipient),
                )
                if res and getattr(res, "rowcount", 0) > 0:
                    new_clicks += res.rowcount
            elif last_event == "bounced":
                res = db.execute(
                    """
                    UPDATE outreach_sent AS s
                       SET bounced = TRUE
                      FROM targets t
                     WHERE s.target_id = t.id
                       AND (s.bounced IS NULL OR s.bounced = FALSE)
                       AND s.sent_at > NOW() - make_interval(days => %s)
                       AND lower(t.email) = %s
                    """,
                    (MATCH_SENT_WITHIN_DAYS, recipient),
                )
                if res and getattr(res, "rowcount", 0) > 0:
                    new_bounces += res.rowcount

        summary = {
            "scanned_resend_emails": scanned,
            "new_opens": new_opens,
            "new_clicks": new_clicks,
            "new_bounces": new_bounces,
        }

        if new_opens or new_clicks or new_bounces:
            self.record_insight(
                run_id=self.current_run_id,
                kind="engagement_tracker_updates",
                headline=(
                    f"Engagement sync: +{new_opens} opens, "
                    f"+{new_clicks} clicks, +{new_bounces} bounces"
                ),
                body=json.dumps(summary, indent=2),
                severity=1,
                evidence={"source": "resend"},
            )

        return ClaudeResult(
            text=json.dumps(summary),
            input_tokens=0, output_tokens=0,
            cache_read_tokens=0, cache_creation_tokens=0,
            cost_usd=0.0, model="(no-model/engagement_tracker)", raw=None,
        )
