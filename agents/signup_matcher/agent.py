"""Signup Matcher Agent — attribute CHAQT signups back to outreach emails.

Flow per run:
  1. Query PostHog for user_signed_up events in the last N days where the
     properties include an email.
  2. For each one, look for an outreach_sent row we sent to that email
     in the last 60 days that still has signup_user_id IS NULL.
  3. If found, set signup_user_id + signup_matched_at.

Idempotent: only touches rows without a signup_user_id, and signup_matched_at
lets us skip rows we already decided had no signup.
"""
from __future__ import annotations

import json
from typing import Any

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.posthog_client import PostHogClient


LOOKBACK_DAYS = 30
MATCH_SENT_WITHIN_DAYS = 60


HOGQL = """
SELECT
    distinct_id,
    properties.email AS email_prop,
    person.properties.email AS person_email,
    timestamp
  FROM events
 WHERE event = 'user_signed_up'
   AND timestamp > now() - interval {lookback} day
   AND (properties.email IS NOT NULL OR person.properties.email IS NOT NULL)
 ORDER BY timestamp DESC
 LIMIT 500
"""


def _row_email(r: dict[str, Any]) -> str | None:
    for key in ("email_prop", "person_email"):
        v = r.get(key)
        if v and isinstance(v, str):
            return v.strip().lower()
    return None


class SignupMatcherAgent(Agent):
    name = "signup_matcher"

    def run(self):
        try:
            rows = PostHogClient().rows(HOGQL.format(lookback=LOOKBACK_DAYS))
        except Exception:
            self.log.exception("signup_matcher.posthog_query_failed")
            rows = []

        scanned = len(rows)
        matched = 0
        matched_details: list[dict[str, Any]] = []

        for ev in rows:
            email = _row_email(ev)
            if not email:
                continue
            user_id = ev.get("distinct_id")
            if not user_id:
                continue

            row = db.fetch_one(
                """
                SELECT s.id AS sent_id, t.id AS target_id, t.full_name, t.email
                  FROM outreach_sent s
                  JOIN targets t ON t.id = s.target_id
                 WHERE s.signup_user_id IS NULL
                   AND s.sent_at > NOW() - make_interval(days => %s)
                   AND lower(t.email) = %s
                 ORDER BY s.sent_at DESC
                 LIMIT 1
                """,
                (MATCH_SENT_WITHIN_DAYS, email),
            )
            if not row:
                continue

            try:
                db.execute(
                    """
                    UPDATE outreach_sent
                       SET signup_user_id     = %s,
                           signup_matched_at  = NOW()
                     WHERE id = %s
                       AND signup_user_id IS NULL
                    """,
                    (str(user_id), row["sent_id"]),
                )
                matched += 1
                matched_details.append({
                    "sent_id": row["sent_id"],
                    "name": row["full_name"],
                    "email": email,
                    "chaqt_user_id": str(user_id),
                })
            except Exception:
                self.log.exception("signup_matcher.update_failed", sent_id=row["sent_id"])

        # Also update signup_matched_at on any row we checked (no match) so
        # we don't rescan them forever. Light-touch: only rows without an
        # existing signup that we haven't touched in 24h.
        try:
            db.execute(
                """
                UPDATE outreach_sent
                   SET signup_matched_at = NOW()
                 WHERE signup_user_id IS NULL
                   AND sent_at > NOW() - make_interval(days => %s)
                   AND (signup_matched_at IS NULL
                        OR signup_matched_at < NOW() - INTERVAL '1 day')
                """,
                (MATCH_SENT_WITHIN_DAYS,),
            )
        except Exception:
            self.log.exception("signup_matcher.tick_failed")

        if matched:
            self.record_insight(
                run_id=self.current_run_id,
                kind="signup_matcher_matches",
                headline=f"Signup matcher: attributed {matched} new signup(s) to outreach",
                body=json.dumps(matched_details, default=str, indent=2),
                severity=2,
                evidence={"source": "posthog"},
            )

        return ClaudeResult(
            text=json.dumps({
                "scanned_signups": scanned,
                "matched_new": matched,
            }),
            input_tokens=0, output_tokens=0,
            cache_read_tokens=0, cache_creation_tokens=0,
            cost_usd=0.0, model="(no-model/signup_matcher)", raw=None,
        )
