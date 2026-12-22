"""Sender Agent — sends drafts that Dalia/Ahmed approved from the dashboard.

Only drafts with status='approved' get sent. Suppression list is checked before
each send. All sent drafts are recorded in `outreach_sent` so we can track
opens, clicks, replies, and attribute signups.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from typing import Any

from shared import db
from shared import resend_client
from shared.agent_base import Agent
from shared.claude import ClaudeResult
from shared.config import get_config


MAX_PER_RUN = 50

# URLs in email bodies must be wrapped in <a> tags for Resend to track clicks.
# A plain-text URL bypasses Resend's click rewriter entirely, so clicks on
# it never register. This regex detects them so the HTML builder can wrap
# them.
_URL_RE = re.compile(r'https?://[^\s<>"\']+')


def _approved_drafts(limit: int = MAX_PER_RUN) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT d.id AS draft_id, d.target_id, d.channel, d.subject, d.body,
               t.email, t.full_name, t.first_name
          FROM outreach_drafts d
          JOIN targets t ON t.id = d.target_id
         WHERE d.status = 'approved'
           AND d.channel = 'email'
           AND t.email IS NOT NULL
         ORDER BY d.approved_at ASC
         LIMIT %s
        """,
        (limit,),
    )


def _is_suppressed(email: str) -> bool:
    row = db.fetch_one(
        "SELECT 1 FROM suppressions WHERE email = lower(%s) LIMIT 1",
        (email,),
    )
    return row is not None


def _text_to_html(body: str) -> str:
    """Convert plain text to HTML, wrapping URLs in <a> tags so Resend can
    rewrite them for click tracking. Plain-text URLs in the HTML body
    bypass Resend's click tracker, which only rewrites actual <a href>
    links, so click rate ends up at zero even when recipients click."""
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    rendered_parts = []
    for para in paragraphs:
        urls: list[str] = []

        def _stash(m: re.Match) -> str:
            urls.append(m.group(0))
            return f"\x00URL{len(urls) - 1}\x00"

        with_placeholders = _URL_RE.sub(_stash, para)
        escaped = html.escape(with_placeholders).replace(chr(10), "<br/>")
        for i, url in enumerate(urls):
            escaped = escaped.replace(
                f"\x00URL{i}\x00",
                f'<a href="{html.escape(url, quote=True)}" '
                f'style="color:#2a66c9;text-decoration:underline;">'
                f'{html.escape(url)}</a>',
            )
        rendered_parts.append(f"<p>{escaped}</p>")

    rendered = "".join(rendered_parts)
    unsub = (
        "<hr style='border:none;border-top:1px solid #ddd;margin:24px 0;'/>"
        "<p style='font-size:12px;color:#888;'>"
        "You received this because we thought CHAQT might be useful for your work. "
        "Reply with 'unsubscribe' and we'll remove you from our list immediately."
        "</p>"
    )
    return (
        f"<html><body style='font-family:system-ui,sans-serif;font-size:15px;"
        f"line-height:1.5;color:#1a1a1a;'>{rendered}{unsub}</body></html>"
    )


class SenderAgent(Agent):
    name = "sender"

    def run(self):
        cfg = get_config()
        drafts = _approved_drafts()
        self.log.info("sender.batch", count=len(drafts))

        sent = 0
        failed = 0
        for d in drafts:
            email = (d["email"] or "").strip()
            if not email or _is_suppressed(email):
                db.execute(
                    "UPDATE outreach_drafts SET status='failed' WHERE id = %s",
                    (d["draft_id"],),
                )
                failed += 1
                continue

            try:
                resp = resend_client.send_email(
                    to=email,
                    subject=d["subject"] or "Hi",
                    text=d["body"] + "\n\n---\nYou received this because we thought CHAQT might be useful for your work. Reply with 'unsubscribe' and we'll remove you immediately.",
                    html=_text_to_html(d["body"]),
                    reply_to="support@chaqt.com",
                    tags=[{"name": "campaign", "value": "outreach_v1"}],
                )
                provider_id = resp.get("id")

                db.execute(
                    "UPDATE outreach_drafts SET status='sent', sent_at=NOW() WHERE id = %s",
                    (d["draft_id"],),
                )
                db.execute(
                    """
                    INSERT INTO outreach_sent
                      (draft_id, target_id, provider_message_id, channel, sent_at)
                    VALUES (%s, %s, %s, 'email', NOW())
                    """,
                    (d["draft_id"], d["target_id"], provider_id),
                )
                db.execute(
                    "UPDATE targets SET status='sent', last_touched_at=NOW() WHERE id = %s",
                    (d["target_id"],),
                )
                sent += 1
            except Exception:
                self.log.exception("sender.send_failed", draft_id=d["draft_id"])
                db.execute(
                    "UPDATE outreach_drafts SET status='failed' WHERE id = %s",
                    (d["draft_id"],),
                )
                failed += 1

        self.record_insight(
            run_id=self.current_run_id,
            kind="sender_summary",
            headline=f"Sent {sent} outreach emails ({failed} failed)",
            body=None,
            severity=1,
            evidence={"source": "sender"},
        )

        return ClaudeResult(
            text=json.dumps({"sent": sent, "failed": failed}),
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_creation_tokens=0,
            cost_usd=0.0,
            model="(no-model/sender)",
            raw=None,
        )
