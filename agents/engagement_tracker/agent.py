"""Engagement Tracker Agent -- polls Resend per-email for opens/clicks/bounces.

For each row in outreach_sent in the last 30 days that is still missing an
opened_at, clicked_at, or bounced flag, we GET /emails/{provider_message_id}
from Resend and update based on the current last_event.

Why not the previous /emails?limit=100 approach?
  The /emails list endpoint returns only the 100 most recent emails sent on
  the account. Sends from early December had already aged out of that window
  before this agent went live, so their opens never got captured. That is why
  the monthly open-rate in the PDF report looked lower than the daily rate.

This per-ID approach catches every send in the 30-day window regardless of
how many sends have happened since. It is idempotent: once opened_at or
clicked_at is set, the row is skipped on future runs.

Safe: READ-only on Resend. Nothing is posted back.
Needs a Resend Full-access API key in RESEND_READ_API_KEY (the default
RESEND_API_KEY is send-only and cannot read /emails).
"""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.config import get_config


MATCH_SENT_WITHIN_DAYS = 30
PER_REQUEST_SLEEP_S = 0.15
MAX_CHECKS_PER_RUN = 400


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

        rows = db.fetch_all(
            """
            SELECT id, provider_message_id, opened_at, clicked_at, bounced
              FROM outreach_sent
             WHERE sent_at > NOW() - make_interval(days => %s)
               AND provider_message_id IS NOT NULL
               AND (opened_at IS NULL
                    OR clicked_at IS NULL
                    OR bounced IS NULL
                    OR bounced = FALSE)
             ORDER BY sent_at DESC
             LIMIT %s
            """,
            (MATCH_SENT_WITHIN_DAYS, MAX_CHECKS_PER_RUN),
        )

        scanned = 0
        new_opens = 0
        new_clicks = 0
        new_bounces = 0
        fetch_errors = 0

        with httpx.Client(
            timeout=15.0,
            headers={"Authorization": f"Bearer {api_key}"},
        ) as client:
            for row in rows:
                pid = row["provider_message_id"]
                try:
                    resp = client.get(f"https://api.resend.com/emails/{pid}")
                    if resp.status_code == 404:
                        scanned += 1
                        time.sleep(PER_REQUEST_SLEEP_S)
                        continue
                    resp.raise_for_status()
                    em = resp.json()
                except Exception as e:
                    fetch_errors += 1
                    self.log.debug(
                        "engagement_tracker.fetch_failed",
                        pid=pid, err=str(e),
                    )
                    time.sleep(PER_REQUEST_SLEEP_S)
                    continue

                scanned += 1
                last_event = (em.get("last_event") or "").lower()

                if last_event in ("opened", "clicked") and row["opened_at"] is None:
                    r = db.execute(
                        "UPDATE outreach_sent SET opened_at = NOW() "
                        "WHERE id = %s AND opened_at IS NULL",
                        (row["id"],),
                    )
                    if r and getattr(r, "rowcount", 0) > 0:
                        new_opens += r.rowcount

                if last_event == "clicked" and row["clicked_at"] is None:
                    r = db.execute(
                        "UPDATE outreach_sent SET clicked_at = NOW() "
                        "WHERE id = %s AND clicked_at IS NULL",
                        (row["id"],),
                    )
                    if r and getattr(r, "rowcount", 0) > 0:
                        new_clicks += r.rowcount

                if last_event == "bounced" and not row["bounced"]:
                    r = db.execute(
                        "UPDATE outreach_sent SET bounced = TRUE WHERE id = %s",
                        (row["id"],),
                    )
                    if r and getattr(r, "rowcount", 0) > 0:
                        new_bounces += r.rowcount

                time.sleep(PER_REQUEST_SLEEP_S)

        summary = {
            "checked_sends": scanned,
            "candidate_rows": len(rows),
            "new_opens": new_opens,
            "new_clicks": new_clicks,
            "new_bounces": new_bounces,
            "fetch_errors": fetch_errors,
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
