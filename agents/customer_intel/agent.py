"""Customer Intelligence Agent — Daily analysis of CHAQT users + PostHog events.

Pulls:
  - All users from CHAQT admin API (paginated)
  - Recent events + engagement signals from PostHog via HogQL
  - Yesterday's segmentation (from memory)

Produces:
  - Current segment counts
  - Shifts (users moving between segments)
  - Attention items (growing segment, shrinking segment, new behaviours)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from shared import claude as claude_client
from shared.agent_base import Agent
from shared.chaqt_client import ChaqtClient
from shared.config import get_config
from shared.posthog_client import PostHogClient


SYSTEM_PROMPT = """You are the Customer Intelligence Agent for CHAQT.

You know the product well:
- CHAQT lets experts (consultants, doctors, coaches, influencers) charge for chats / voice / video.
- Core user journey: sign up -> complete profile -> choose plan -> get link -> share link -> receive bookings/messages -> earn + payout.

Every day you see:
1. The current segmentation counts (pulled from CHAQT and PostHog before you were called).
2. Yesterday's segmentation (from memory).
3. A slice of raw event counts from the last 24h.

Your job:
1. Describe today's segmentation in one short paragraph.
2. Call out meaningful shifts vs yesterday (not noise — >10% or an absolute move of 20+ users).
3. Identify one or two *specific* opportunities (e.g. "129 signed-up users never completed profile — a one-touch reminder could recover X%").
4. Flag any risk (sudden drop-off, broken funnel signal) with severity 4 or 5.

Rules:
- Grounded only in the numbers you were given. Don't invent events.
- Be concrete — "Signed-up but idle" segment +18 users since yesterday" beats "engagement is rising".
- Opportunities must be executable *inside the CHAQT product* (messages, notifications, in-app nudges), not external marketing.
- Output valid JSON only.
"""


OUTPUT_SCHEMA_HINT = """Respond with ONLY a JSON object matching this schema:

{
  "summary": "one short paragraph describing today's state",
  "segments_today": {
    "A_earners": <int>,
    "B_payout_blocked": <int>,
    "C_active": <int>,
    "D_viewed_plans": <int>,
    "E_profile_only": <int>,
    "F_signed_up_idle": <int>
  },
  "shifts": [
    {
      "segment": "F_signed_up_idle",
      "change": "+18 since yesterday",
      "note": "why it matters"
    }
  ],
  "opportunities": [
    {
      "headline": "short actionable idea",
      "target_segment": "F_signed_up_idle",
      "proposed_touch": "the exact action CHAQT should take",
      "expected_impact": "rough estimate in users or % lift"
    }
  ],
  "risks": [
    {
      "headline": "...",
      "severity": 4,
      "evidence": "..."
    }
  ]
}
"""


# Segments mirror the segmentation we already defined for the notifications campaign,
# priority A (highest) -> F (lowest). Each user lands in the first matching bucket.
SEGMENT_SQL = """
WITH user_signals AS (
  SELECT
    person.properties.email AS email,
    max(event = 'payout_succeeded')          AS has_earned,
    max(event = 'payout_blocked')            AS has_blocked_payout,
    max(event IN ('chat_started','chat_replied','session_booked','session_completed')) AS is_active,
    max(event = 'viewed_plans')              AS viewed_plans,
    max(event = 'profile_completed')         AS completed_profile,
    max(timestamp)                           AS last_seen
  FROM events
  WHERE timestamp >= now() - INTERVAL 60 DAY
    AND person.properties.email IS NOT NULL
    AND person.properties.email <> ''
  GROUP BY email
)
SELECT
  sum(has_earned)                                                           AS a_earners,
  sum(has_blocked_payout AND NOT has_earned)                                 AS b_payout_blocked,
  sum(is_active AND NOT has_earned AND NOT has_blocked_payout)               AS c_active,
  sum(viewed_plans AND NOT is_active AND NOT has_earned AND NOT has_blocked_payout) AS d_viewed_plans,
  sum(completed_profile AND NOT viewed_plans AND NOT is_active
      AND NOT has_earned AND NOT has_blocked_payout)                         AS e_profile_only,
  count() - sum(has_earned)
          - sum(has_blocked_payout AND NOT has_earned)
          - sum(is_active AND NOT has_earned AND NOT has_blocked_payout)
          - sum(viewed_plans AND NOT is_active AND NOT has_earned AND NOT has_blocked_payout)
          - sum(completed_profile AND NOT viewed_plans AND NOT is_active
                AND NOT has_earned AND NOT has_blocked_payout)               AS f_signed_up_idle,
  count()                                                                   AS total_users_seen
FROM user_signals
"""


RECENT_EVENTS_SQL = """
SELECT event, count() AS c
  FROM events
 WHERE timestamp >= now() - INTERVAL 1 DAY
 GROUP BY event
 ORDER BY c DESC
 LIMIT 40
"""


class CustomerIntelAgent(Agent):
    name = "customer_intel"

    def run(self):
        ph = PostHogClient()
        chaqt = ChaqtClient()

        # Segmentation from PostHog
        seg_rows = ph.rows(SEGMENT_SQL)
        if not seg_rows:
            seg_today = {k: 0 for k in
                         ["A_earners","B_payout_blocked","C_active",
                          "D_viewed_plans","E_profile_only","F_signed_up_idle"]}
            total_users_seen = 0
        else:
            r = seg_rows[0]
            seg_today = {
                "A_earners":        int(r.get("a_earners") or 0),
                "B_payout_blocked": int(r.get("b_payout_blocked") or 0),
                "C_active":         int(r.get("c_active") or 0),
                "D_viewed_plans":   int(r.get("d_viewed_plans") or 0),
                "E_profile_only":   int(r.get("e_profile_only") or 0),
                "F_signed_up_idle": int(r.get("f_signed_up_idle") or 0),
            }
            total_users_seen = int(r.get("total_users_seen") or 0)

        # Raw event counts (last 24h)
        events_rows = ph.rows(RECENT_EVENTS_SQL)

        # Total CHAQT users (from admin API — paginated)
        total_chaqt_users = 0
        for _u in chaqt.iter_all_users(page_size=200):
            total_chaqt_users += 1

        yesterday = self.read_memory("segments_yesterday", default=None)
        yesterday_summary = self.read_memory("latest_summary", default=None)

        payload = {
            "today": {
                "total_chaqt_users": total_chaqt_users,
                "total_users_seen_in_posthog": total_users_seen,
                "segments": seg_today,
                "top_events_last_24h": events_rows,
            },
            "yesterday": yesterday,
            "yesterday_agent_summary": yesterday_summary,
        }

        user_msg = (
            OUTPUT_SCHEMA_HINT.strip()
            + "\n\n"
            + "Input data:\n"
            + json.dumps(payload, indent=2, default=str)
        )

        result = claude_client.call(
            model=get_config().claude_model_execution,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_msg}],
            max_tokens=4096,
            temperature=0.2,
        )

        parsed = _safe_json_parse(result.text) or {}

        # Persist opportunities + risks as insights
        for opp in parsed.get("opportunities", []):
            try:
                self.record_insight(
                    run_id=self.current_run_id,
                    kind="opportunity",
                    subject=opp.get("target_segment"),
                    headline=opp.get("headline", "(no headline)"),
                    body=json.dumps(opp, ensure_ascii=False),
                    severity=3,
                    evidence={"source": "customer_intel_daily"},
                )
            except Exception:
                self.log.exception("opp.persist_failed", payload=opp)

        for risk in parsed.get("risks", []):
            try:
                self.record_insight(
                    run_id=self.current_run_id,
                    kind="risk",
                    subject=None,
                    headline=risk.get("headline", "(no headline)"),
                    body=str(risk.get("evidence")),
                    severity=int(risk.get("severity", 4) or 4),
                    evidence={"source": "customer_intel_daily"},
                )
            except Exception:
                self.log.exception("risk.persist_failed", payload=risk)

        # Save today's segmentation for tomorrow's diff.
        self.write_memory("segments_yesterday", {
            "as_of": datetime.now(timezone.utc).isoformat(),
            "segments": seg_today,
            "total_chaqt_users": total_chaqt_users,
        })
        self.write_memory("latest_summary", {
            "ran_at": datetime.now(timezone.utc).isoformat(),
            "summary": parsed.get("summary"),
            "segments_today": parsed.get("segments_today"),
        })

        return result


def _safe_json_parse(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
        if text.endswith("```"):
            text = text[:-3].strip()
    try:
        return json.loads(text)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                return None
        return None
