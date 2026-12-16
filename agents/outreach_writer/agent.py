"""Outreach Writer Agent - turns scouted targets into personalized emails.

Pulls targets with status='new' that don't yet have a draft, writes a
personalized cold email for each, and saves them to `outreach_drafts` with
status='approved' (auto-approve mode) so the Sender picks them up on the
next cycle without human review. The dashboard still shows every draft under
"Recent sends" after they go out.

The CHAQT signature block (sample link, app downloads, founder sign-off) is
appended by this code AFTER Claude writes the pitch, so it can never be
dropped by the model - which was happening for sensitive targets like
therapists where Claude added a compliance caveat and then cut the links
to stay under the word limit.
"""
from __future__ import annotations

import json
import re
from typing import Any

from shared import claude as claude_client
from shared import db
from shared.agent_base import Agent
from shared.config import get_config


SIGNATURE_BLOCK = """

A live example of a CHAQT expert page:
https://app.chaqt.com/@ahmedalkiremli

Download the CHAQT app:
iOS: https://apps.apple.com/app/chaqt/id6743349098
Android: https://play.google.com/store/apps/details?id=com.chaqtapp

Ahmed Al Kiremli
Founder, CHAQT
https://chaqt.com"""


SYSTEM_PROMPT = """You write cold outreach emails on behalf of CHAQT (chaqt.com).

CHAQT is one link that replaces the stack experts cobble together to sell
their time: Topmate (for paid chat), Calendly (for booking), Stripe (for
payment), Zoom (for the call). With CHAQT, clients land on ONE page, pick
chat / voice call / video session, pay, and the booking is set, all without
the expert gluing four tools together.

Who you're writing to: independent experts in the US, Canada, UK, or
Australia. Coaches, therapists, nutritionists, financial advisors,
consultants who already sell 1:1 time or clearly could.

The pitch in one sentence: "Stop stitching Topmate + Calendly + Stripe +
Zoom. One link does all of it, with a lower platform fee than Topmate."

Write a single cold email in ENGLISH. (These targets are US/Canada/UK/AU, so
Arabic never applies here.)

Rules:
  - Short. Under 130 words in the body. People scan.
  - Personal first line that references something specific from their profile
    (title, company, visible focus). Do NOT make things up - if you don't have
    something specific to reference, say what caught your eye about their role.
  - Lead with the ALL-IN-ONE angle by default (chat + call + booking +
    payment in one link). Only fall back to "lower fees" if the profile hints
    they're already using Topmate / Superpeer / similar.
  - Name the tools you're replacing ("your Calendly + Stripe + Zoom stack")
    so the value is concrete.
  - Clear single ask: a 10-min demo call OR "want me to set up your CHAQT
    page for free?". Pick whichever fits their persona better.
  - No fake urgency, no "circling back", no "quick question", no "hope this
    finds you well". Human, direct, specific.
  - Subject line: concrete and specific to them. Not "Opportunity for you".

DO NOT include any signature, sample links, app download links, or sign-off
in your output. The system appends a standard CHAQT signature block after
your body automatically. Just write the pitch and end with your CTA
sentence (e.g. "Want me to set up your CHAQT page for free?") - nothing
after that.

Include one short rationale line for the human reviewer explaining WHY
this message for THIS person - this is NOT part of the email.

You MUST call the `emit_email` tool exactly once with the email content.
Do not reply with plain text."""


EMIT_EMAIL_TOOL = {
    "name": "emit_email",
    "description": "Emit a drafted cold outreach email for one target.",
    "input_schema": {
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "description": "Email subject line, concrete and specific to this person.",
            },
            "body": {
                "type": "string",
                "description": (
                    "Email body, plain text (use \\n\\n for paragraph breaks). "
                    "Under 130 words. The pitch only - do NOT include any "
                    "signature, sample links, or sign-off. Those are appended "
                    "by the system automatically."
                ),
            },
            "language": {
                "type": "string",
                "enum": ["en"],
                "description": "Always 'en'. All current targets are US/CA/UK/AU.",
            },
            "rationale": {
                "type": "string",
                "description": "One line, for the human reviewer: why this message for this person.",
            },
            "primary_angle": {
                "type": "string",
                "enum": [
                    "all_in_one",
                    "lower_fees",
                    "simpler_than_topmate",
                    "faster_setup",
                    "other",
                ],
                "description": "Which CHAQT advantage this email leads with.",
            },
        },
        "required": ["subject", "body", "language", "rationale", "primary_angle"],
    },
}


def _pending_targets(limit: int = 20) -> list[dict[str, Any]]:
    """Targets scored as a fit that don't yet have a draft."""
    return db.fetch_all(
        """
        SELECT t.id, t.external_id, t.full_name, t.first_name, t.last_name,
               t.title, t.company, t.email, t.linkedin_url, t.country, t.city,
               t.tags, t.bio, t.fit_score, t.fit_reason
          FROM targets t
          LEFT JOIN outreach_drafts d ON d.target_id = t.id
         WHERE t.status = 'new'
           AND t.email IS NOT NULL
           AND d.id IS NULL
         ORDER BY t.fit_score DESC NULLS LAST, t.created_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _extract_tool_use(result) -> dict[str, Any] | None:
    """Pull the emit_email tool-use block from a ClaudeResult's raw response."""
    raw = getattr(result, "raw", None)
    if raw is None:
        return None
    content = getattr(raw, "content", None) or []
    for block in content:
        btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
        if btype == "tool_use":
            name = getattr(block, "name", None) or (block.get("name") if isinstance(block, dict) else None)
            if name == "emit_email":
                return getattr(block, "input", None) or (block.get("input") if isinstance(block, dict) else None)
    return None


def _append_signature(pitch_body: str) -> str:
    """Attach the standard CHAQT signature block to the pitch."""
    pitch = (pitch_body or "").replace(chr(92) + "n", chr(10)).rstrip()
    return pitch + SIGNATURE_BLOCK


class OutreachWriterAgent(Agent):
    name = "outreach_writer"

    batch_size = 15

    def run(self):
        targets = _pending_targets(limit=self.batch_size)
        self.log.info("writer.targets", count=len(targets))

        last_result = None
        drafted = 0
        total_cost = 0.0

        for t in targets:
            profile = {
                "full_name": t.get("full_name"),
                "first_name": t.get("first_name"),
                "title": t.get("title"),
                "company": t.get("company"),
                "country": t.get("country"),
                "city": t.get("city"),
                "linkedin_url": t.get("linkedin_url"),
                "tags": t.get("tags") or [],
                "bio": t.get("bio"),
                "fit_reason": t.get("fit_reason"),
            }
            user_msg = (
                "Target profile:\n"
                + json.dumps(profile, ensure_ascii=False, indent=2)
                + "\n\nCall the emit_email tool with the drafted email."
            )

            try:
                result = claude_client.call(
                    model=get_config().claude_model_execution,
                    system=SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": user_msg}],
                    max_tokens=2048,
                    temperature=0.4,
                    tools=[EMIT_EMAIL_TOOL],
                )
            except Exception:
                self.log.exception("writer.claude_failed", target_id=t["id"])
                continue

            parsed = _extract_tool_use(result)
            if not parsed:
                parsed = _safe_json_parse(result.text)

            # Auto-approve guard: reject anything too short or missing
            if not parsed or not parsed.get("body") or len(parsed.get("body") or "") < 50:
                self.log.warning(
                    "writer.parse_empty",
                    target_id=t["id"],
                    raw_text=(result.text or "")[:800],
                    stop_reason=getattr(result.raw, "stop_reason", None) if result.raw else None,
                )
                continue

            full_body = _append_signature(parsed["body"])

            try:
                db.execute(
                    """
                    INSERT INTO outreach_drafts
                      (target_id, channel, subject, body, rationale, model, cost_usd,
                       status, approved_by, approved_at)
                    VALUES (%s, 'email', %s, %s, %s, %s, %s,
                            'approved', 'auto', NOW())
                    """,
                    (
                        t["id"],
                        (parsed.get("subject") or "")[:300],
                        full_body,
                        parsed.get("rationale"),
                        result.model,
                        result.cost_usd,
                    ),
                )
                db.execute(
                    "UPDATE targets SET status='drafted', last_touched_at=NOW() WHERE id = %s",
                    (t["id"],),
                )
                drafted += 1
                total_cost += result.cost_usd
                last_result = result
            except Exception:
                self.log.exception("writer.insert_failed", target_id=t["id"])

        self.record_insight(
            run_id=self.current_run_id,
            kind="writer_summary",
            headline=f"Drafted {drafted} outreach emails",
            body=None,
            severity=1,
            evidence={"source": "outreach_writer", "cost_usd": total_cost},
        )

        if last_result is None:
            from shared.claude import ClaudeResult
            return ClaudeResult(
                text="{}", input_tokens=0, output_tokens=0,
                cache_read_tokens=0, cache_creation_tokens=0,
                cost_usd=0.0,
                model=get_config().claude_model_execution, raw=None,
            )
        return last_result


_CONTROL_CHARS_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _safe_json_parse(text: str) -> dict[str, Any] | None:
    """Fallback JSON parser for plain-text responses. Strips control chars."""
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
    text = _CONTROL_CHARS_RE.sub("", text)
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
