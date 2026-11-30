"""CMO Agent — Weekly strategic planning.

Reads:
  - Recent insights from every other agent (last 7 days)
  - Current segmentation from Customer Intelligence memory
  - Latest competitor movements from Market Intelligence memory
  - Recent campaigns + outcomes

Produces:
  - A 1-page strategic read of the week
  - Up to 3 proposed campaigns, each with: title, rationale, target segment,
    channel, draft content, and success criteria
  - Campaigns are written to the `campaigns` table with status='proposed'
    so Dalia/Ahmed can review and approve before anything executes.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from shared import claude as claude_client
from shared import db
from shared.agent_base import Agent
from shared.config import get_config


SYSTEM_PROMPT = """You are the Chief Marketing Officer agent for CHAQT (chaqt.com).

You run once a week. Everything that happens below you — market intelligence,
customer intelligence, and (later) content and performance analysis — reports
into you.

CHAQT lets experts (consultants, doctors, coaches, influencers) charge for
chats / voice / video consultations. Current user base is roughly 1500 users
across segments: top earners, payout-blocked, active, viewed-plans,
profile-only, signed-up-idle.

Your weekly deliverables:
1. A short strategic read of the week (3-5 sentences): what's the one thing
   that matters most right now?
2. Up to 3 proposed campaigns. Each MUST include:
   - A clear, specific title (not "re-engagement" — "Recover 129 idle signups with a 3-day guided profile completion")
   - Rationale grounded in a specific insight from this week's inputs
   - Target segment
   - Channel (in-app notification, email via Resend, WhatsApp, etc.)
   - Draft content (actual copy, not a placeholder)
   - Success criteria (what metric + target you'll judge it by)

Rules:
- Propose campaigns that can be executed with CHAQT's existing tools:
  in-app notifications, transactional email, and (later) WhatsApp.
- Do not propose paid acquisition until we have 2 weeks of baseline data.
- Do not propose anything that requires Ahmed to build new product surfaces —
  only use what exists today.
- Priority goes to campaigns that lift the lowest-performing segment (right
  now that is usually F_signed_up_idle or B_payout_blocked).
- All campaigns go into the "proposed" status. You never auto-approve.

Output valid JSON only.
"""


OUTPUT_SCHEMA_HINT = """Respond with ONLY a JSON object matching this schema:

{
  "weekly_read": "3-5 sentence strategic read",
  "campaigns": [
    {
      "title": "...",
      "rationale": "...",
      "target_segment": "F_signed_up_idle",
      "channel": "in_app_notification",
      "content": {
        "title": "...",
        "body": "...",
        "cta": "...",
        "cta_url": "..."
      },
      "success_criteria": {
        "metric": "profile_completed",
        "target": "+40 users within 7 days",
        "guardrail": "unsubscribe rate < 1%"
      }
    }
  ]
}
"""


def _recent_insights(days: int = 7, limit: int = 60) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT agent_name, kind, subject, headline, body, severity,
               created_at
          FROM insights
         WHERE created_at >= NOW() - (%s || ' days')::interval
         ORDER BY severity DESC, created_at DESC
         LIMIT %s
        """,
        (str(days), limit),
    )


def _recent_campaigns(limit: int = 20) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT title, status, target_segment, channel, proposed_at,
               executed_at, execution_result
          FROM campaigns
         ORDER BY proposed_at DESC
         LIMIT %s
        """,
        (limit,),
    )


class CMOAgent(Agent):
    name = "cmo"

    def run(self):
        insights = _recent_insights()
        campaigns = _recent_campaigns()
        market_summary = db.fetch_one(
            """SELECT value FROM agent_memory
               WHERE agent_name='market_intel' AND key='latest_summary'"""
        )
        customer_summary = db.fetch_one(
            """SELECT value FROM agent_memory
               WHERE agent_name='customer_intel' AND key='latest_summary'"""
        )

        payload = {
            "week_of": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "recent_insights": insights,
            "recent_campaigns": campaigns,
            "latest_market_summary": (market_summary or {}).get("value"),
            "latest_customer_summary": (customer_summary or {}).get("value"),
        }

        user_msg = OUTPUT_SCHEMA_HINT.strip() + "\n\nInput:\n" + json.dumps(
            payload, indent=2, default=str
        )

        result = claude_client.call(
            model=get_config().claude_model_strategic,  # Opus
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_msg}],
            max_tokens=6000,
            temperature=0.4,
        )

        parsed = _safe_json_parse(result.text) or {}

        for c in parsed.get("campaigns", []):
            try:
                db.execute(
                    """
                    INSERT INTO campaigns
                      (proposed_by, title, rationale, target_segment, channel, content, status)
                    VALUES ('cmo', %s, %s, %s, %s, %s::jsonb, 'proposed')
                    """,
                    (
                        c.get("title", "Untitled campaign"),
                        c.get("rationale", ""),
                        c.get("target_segment"),
                        c.get("channel"),
                        json.dumps(
                            {
                                "content": c.get("content"),
                                "success_criteria": c.get("success_criteria"),
                            }
                        ),
                    ),
                )
            except Exception:
                self.log.exception("campaign.persist_failed", payload=c)

        self.write_memory(
            "latest_weekly_read",
            {
                "ran_at": datetime.now(timezone.utc).isoformat(),
                "weekly_read": parsed.get("weekly_read"),
                "campaigns_proposed": len(parsed.get("campaigns", [])),
            },
        )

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
