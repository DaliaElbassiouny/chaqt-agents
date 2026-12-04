"""Replies Watcher Agent — polls Reamaze for new conversations and matches
them to the outreach emails we sent.

Flow per run:
  1. Pull recent Reamaze conversations updated in the last 48 hours.
  2. For each one, look at the originator (or latest customer message)
     sender email.
  3. If that email matches a target we emailed in the last 30 days AND
     the row has no replied_at yet, mark replied_at = NOW() and store the
     reply snippet + Reamaze URL in outreach_sent.

Idempotent: every run only touches rows where replied_at IS NULL.
Safe: READ-only on Reamaze. Nothing is posted back.
"""
from __future__ import annotations

import datetime as _dt
import json
from typing import Any

from shared import db
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.reamaze_client import ReamazeClient, ReamazeError


# How far back to scan Reamaze on each poll.
LOOKBACK_HOURS = 48

# How far back an outreach_sent row can be and still count as "a reply
# to this outreach" (don't attribute a message 6 months later to a
# single old email).
MATCH_SENT_WITHIN_DAYS = 30


def _extract_customer_email(conversation: dict[str, Any]) -> str | None:
    """Best-effort pull the customer's email from a Reamaze conversation."""
    # Common shapes across Reamaze API responses
    for key in ("origin_email", "last_customer_email", "author_email"):
        v = conversation.get(key)
        if v and isinstance(v, str):
            return v.strip().lower()
    author = conversation.get("author") or conversation.get("originator") or {}
    if isinstance(author, dict):
        v = author.get("email")
        if v and isinstance(v, str):
            return v.strip().lower()
    return None


def _extract_latest_customer_body(conversation: dict[str, Any]) -> str | None:
    """Best-effort pull the most recent customer message body."""
    # Different Reamaze endpoints embed messages differently
    msgs = conversation.get("messages") or []
    if isinstance(msgs, list):
        for m in reversed(msgs):
            if (m.get("author_role") or m.get("role") or "").lower() in ("customer", "visitor", ""):
                body = m.get("body") or m.get("text")
                if body:
                    return str(body)[:2000]
    body = conversation.get("last_message_body") or conversation.get("body")
    if body:
        return str(body)[:2000]
    return None


def _conversation_url(brand: str, conversation: dict[str, Any]) -> str | None:
    slug = conversation.get("slug") or conversation.get("id")
    if not slug:
        return None
    return f"https://{brand}.reamaze.com/admin/conversations/{slug}"


class RepliesWatcherAgent(Agent):
    name = "replies_watcher"

    def run(self):
        try:
            client = ReamazeClient()
        except ReamazeError as e:
            self.log.warning("replies_watcher.config_missing", error=str(e))
            return ClaudeResult(
                text=json.dumps({"skipped": True, "reason": str(e)}),
                input_tokens=0, output_tokens=0,
                cache_read_tokens=0, cache_creation_tokens=0,
                cost_usd=0.0, model="(no-model/replies_watcher)", raw=None,
            )

        since = (_dt.datetime.now(_dt.timezone.utc)
                 - _dt.timedelta(hours=LOOKBACK_HOURS)).isoformat()

        scanned = 0
        matched = 0
        matched_details: list[dict[str, Any]] = []

        for conv in client.iter_recent_conversations(updated_since_iso=since):
            scanned += 1
            email = _extract_customer_email(conv)
            if not email:
                continue
            body = _extract_latest_customer_body(conv) or ""
            conv_url = _conversation_url(client.brand, conv)

            # Find any sent row to that recipient in the last N days that
            # hasn't been marked replied yet. Match on lower(target.email).
            row = db.fetch_one(
                """
                SELECT s.id AS sent_id, t.id AS target_id, t.full_name, t.email
                  FROM outreach_sent s
                  JOIN targets t ON t.id = s.target_id
                 WHERE s.replied_at IS NULL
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
                       SET replied_at             = NOW(),
                           reply_text             = %s,
                           reply_conversation_url = %s,
                           reply_from_email       = %s
                     WHERE id = %s
                       AND replied_at IS NULL
                    """,
                    (body, conv_url, email, row["sent_id"]),
                )
                matched += 1
                matched_details.append({
                    "sent_id": row["sent_id"],
                    "name": row["full_name"],
                    "email": email,
                    "url": conv_url,
                })
            except Exception:
                self.log.exception("replies_watcher.update_failed", sent_id=row["sent_id"])

        if matched:
            self.record_insight(
                run_id=self.current_run_id,
                kind="replies_watcher_matches",
                headline=f"Replies watcher: matched {matched} new reply(ies)",
                body=json.dumps(matched_details, default=str, indent=2),
                severity=1,
                evidence={"source": "reamaze"},
            )

        return ClaudeResult(
            text=json.dumps({
                "scanned_conversations": scanned,
                "matched_new_replies": matched,
            }),
            input_tokens=0, output_tokens=0,
            cache_read_tokens=0, cache_creation_tokens=0,
            cost_usd=0.0, model="(no-model/replies_watcher)", raw=None,
        )
