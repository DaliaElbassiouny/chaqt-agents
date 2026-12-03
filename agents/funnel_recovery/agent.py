"""Funnel Recovery Agent — sends in-app notifications to CHAQT users stuck at
known drop-off points in their journey.

Flow per run:
  1. For each of 6 scenarios, run a HogQL query against PostHog to find
     users currently stuck at that step (within the last N hours).
  2. Filter out any user we already notified for the SAME scenario within
     the cooldown window (default 7 days).
  3. Send the in-app notification via CHAQT admin API
     (POST /api/v1/admin/notifications).
  4. Record the send in funnel_notifications_sent so we don't re-spam.

Approved by Ahmed Al Kiremli on WhatsApp, per Dalia's confirmation.
Copy follows his rules: clear, non-fishy, no braces/placeholders, plain English,
concrete examples.
"""
from __future__ import annotations

import json
from typing import Any

from shared import db
from shared.agent_base import Agent
from shared.chaqt_client import ChaqtClient
from shared.claude import ClaudeResult
from shared.config import get_config
from shared.posthog_client import PostHogClient


# Cooldown: don't send the same scenario to the same user more than once in N days.
COOLDOWN_DAYS = 7

# Hard cap on notifications per run to avoid spiky sends.
MAX_NOTIFICATIONS_PER_RUN = 300

# Per-scenario cap — don't blast all users in one scenario at once.
MAX_PER_SCENARIO_PER_RUN = 100


# Six funnel-recovery scenarios. Each carries:
#   - key: stable identifier for cooldown bookkeeping
#   - lookback_hours: how recent the drop-off must be
#   - title + body: notification copy (approved by Ahmed)
#   - hogql: PostHog query that returns a column named "chaqt_user_id"
#
# NOTE on PostHog event names: CHAQT's PostHog tracking was rolled out June
# 2026 and Omar prepared an events PR (login_failed, social_auth_completed,
# account_verified, etc.). If any event name here doesn't match what actually
# fires, the query just returns zero rows — safe, no spam.
SCENARIOS = [
    {
        "key": "login_failed_stuck",
        "lookback_hours": 48,
        "title": "Having trouble logging in?",
        "body": "Looks like your last few sign-ins didn't work. Try 'Forgot password', or switch to Google or Apple sign-in — faster, no password to remember.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE event = 'login_failed'
               AND timestamp > now() - interval 48 hour
               AND distinct_id IS NOT NULL
               AND distinct_id != ''
          GROUP BY distinct_id
            HAVING count() >= 2
             LIMIT 100
        """,
    },
    {
        "key": "signup_not_verified",
        "lookback_hours": 72,
        "title": "One click left to activate your CHAQT account",
        "body": "You started signing up but didn't verify your email yet. Open the verification email we sent — check spam if you can't find it, or request a new one from the app.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE distinct_id IN (
                     SELECT distinct_id FROM events
                      WHERE event IN ('signup_started','signup_completed')
                        AND timestamp > now() - interval 72 hour
                   )
               AND distinct_id NOT IN (
                     SELECT distinct_id FROM events
                      WHERE event = 'account_verified'
                   )
          GROUP BY distinct_id
             LIMIT 100
        """,
    },
    {
        "key": "profile_empty",
        "lookback_hours": 168,  # 7 days
        "title": "Add your profile so clients can find you",
        "body": "You've got a CHAQT account but your profile is empty. Add a photo, a short bio, and a title — experts with a full profile get far more views.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE event = 'account_verified'
               AND timestamp > now() - interval 168 hour
               AND distinct_id NOT IN (
                     SELECT distinct_id FROM events
                      WHERE event IN ('profile_updated','profile_photo_uploaded','bio_updated')
                   )
          GROUP BY distinct_id
             LIMIT 100
        """,
    },
    {
        "key": "no_offering_created",
        "lookback_hours": 168,
        "title": "Create your first service to start earning",
        "body": "Your profile is ready. Add a chat, a call, or a video session, pick a price, and your CHAQT link will be ready to share.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE event IN ('profile_updated','profile_photo_uploaded')
               AND timestamp > now() - interval 168 hour
               AND distinct_id NOT IN (
                     SELECT distinct_id FROM events
                      WHERE event IN ('offering_created','service_created')
                   )
          GROUP BY distinct_id
             LIMIT 100
        """,
    },
    {
        "key": "booking_not_completed",
        "lookback_hours": 48,
        "title": "Your booking is still open",
        "body": "You started a booking a few hours ago and didn't finish. It's 2 clicks to confirm — don't lose your spot.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE event = 'booking_started'
               AND timestamp > now() - interval 48 hour
               AND distinct_id IS NOT NULL
               AND distinct_id NOT IN (
                     SELECT distinct_id FROM events
                      WHERE event IN ('booking_completed','payment_completed')
                        AND timestamp > now() - interval 48 hour
                   )
          GROUP BY distinct_id
             LIMIT 100
        """,
    },
    {
        "key": "browsing_without_booking",
        "lookback_hours": 48,
        "title": "Still browsing experts?",
        "body": "If you have a question, book a quick 10-minute chat with any expert — it's often faster than reading through profiles.",
        "hogql": """
            SELECT distinct_id AS chaqt_user_id
              FROM events
             WHERE event = 'expert_page_viewed'
               AND timestamp > now() - interval 48 hour
               AND distinct_id IS NOT NULL
               AND distinct_id NOT IN (
                     SELECT distinct_id FROM events
                      WHERE event = 'booking_started'
                        AND timestamp > now() - interval 48 hour
                   )
          GROUP BY distinct_id
            HAVING count() >= 3
             LIMIT 100
        """,
    },
]


def _recently_notified_user_ids(scenario_key: str) -> set[str]:
    """Users we've already hit with this scenario in the cooldown window."""
    rows = db.fetch_all(
        """
        SELECT chaqt_user_id
          FROM funnel_notifications_sent
         WHERE scenario = %s
           AND sent_at > NOW() - INTERVAL '%s days'
        """.replace("'%s days'", f"'{COOLDOWN_DAYS} days'"),
        (scenario_key,),
    )
    return {r["chaqt_user_id"] for r in rows}


def _find_eligible_users(hogql: str) -> list[str]:
    try:
        rows = PostHogClient().rows(hogql)
    except Exception:
        return []
    out = []
    for r in rows:
        uid = r.get("chaqt_user_id") or r.get("distinct_id")
        if uid and isinstance(uid, str):
            out.append(uid)
    return out


class FunnelRecoveryAgent(Agent):
    name = "funnel_recovery"

    def run(self):
        chaqt = ChaqtClient()
        total_sent = 0
        total_skipped_cooldown = 0
        total_eligible = 0

        per_scenario_summary = []

        for scen in SCENARIOS:
            key = scen["key"]
            eligible = _find_eligible_users(scen["hogql"])
            total_eligible += len(eligible)

            if not eligible:
                per_scenario_summary.append(
                    f"{key}: 0 eligible"
                )
                continue

            cooling_down = _recently_notified_user_ids(key)
            fresh = [u for u in eligible if u not in cooling_down][:MAX_PER_SCENARIO_PER_RUN]
            cooldown_blocked = len(eligible) - len([u for u in eligible if u not in cooling_down])
            total_skipped_cooldown += cooldown_blocked

            if not fresh:
                per_scenario_summary.append(
                    f"{key}: {len(eligible)} eligible / all in cooldown"
                )
                continue

            # Respect the run-wide cap
            room = max(0, MAX_NOTIFICATIONS_PER_RUN - total_sent)
            batch = fresh[:room]

            if not batch:
                self.log.info("funnel_recovery.run_cap_reached", key=key)
                per_scenario_summary.append(
                    f"{key}: {len(fresh)} fresh / blocked by run cap"
                )
                continue

            try:
                resp = chaqt.send_notification(
                    user_ids=batch,
                    title=scen["title"],
                    body=scen["body"],
                    data={"scenario": key, "source": "funnel_recovery"},
                )
            except Exception:
                self.log.exception("funnel_recovery.send_failed", key=key, batch_size=len(batch))
                per_scenario_summary.append(
                    f"{key}: {len(batch)} tried / ERROR"
                )
                continue

            # Log each one for cooldown bookkeeping
            provider_json = json.dumps(resp, default=str)[:4000] if resp else None
            for uid in batch:
                try:
                    db.execute(
                        """
                        INSERT INTO funnel_notifications_sent
                          (scenario, chaqt_user_id, title, body, provider_response)
                        VALUES (%s, %s, %s, %s, %s::jsonb)
                        """,
                        (key, uid, scen["title"], scen["body"], provider_json),
                    )
                except Exception:
                    self.log.exception("funnel_recovery.insert_log_failed", uid=uid, key=key)

            total_sent += len(batch)
            per_scenario_summary.append(
                f"{key}: sent to {len(batch)} (eligible {len(eligible)}, cooldown {cooldown_blocked})"
            )

        self.record_insight(
            run_id=self.current_run_id,
            kind="funnel_recovery_summary",
            headline=f"Funnel-recovery: sent {total_sent} notifications across {len([s for s in per_scenario_summary if 'sent to' in s])} scenarios",
            body="\n".join(per_scenario_summary),
            severity=1,
            evidence={"source": "funnel_recovery"},
        )

        return ClaudeResult(
            text=json.dumps({
                "sent": total_sent,
                "skipped_cooldown": total_skipped_cooldown,
                "eligible": total_eligible,
                "per_scenario": per_scenario_summary,
            }),
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_creation_tokens=0,
            cost_usd=0.0,
            model="(no-model/funnel_recovery)",
            raw=None,
        )
