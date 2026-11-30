"""Market Intelligence Agent — Daily competitor + market monitoring.

Fetches each competitor's homepage + pricing page, extracts the readable text,
feeds it to Claude with the previous snapshot, and asks: what changed, what's
worth attention, what does it mean for CHAQT?

Produces structured insights that the CMO reads each Sunday.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from shared import claude as claude_client
from shared import db
from shared.agent_base import Agent
from shared.config import get_config


SYSTEM_PROMPT = """You are the Market Intelligence Agent for CHAQT (chaqt.com).

CHAQT lets experts (doctors, consultants, coaches, influencers) charge for
chat, voice, or video consultations. Monetization is per-message or per-session.

You monitor 6 reference competitors every day:
  - Topmate (1:1 consultations, strong in India)
  - Superpeer (paid calls + content)
  - Cal.com (scheduling, adding paid meetings)
  - Stripe Link / Payment Links (not a competitor product, but a pricing anchor)
  - Cameo (paid personal video messages from celebrities)
  - Intro.co (paid advice calls)

Your job for each run:
  1. Read the fresh page text I give you AND the previous snapshot.
  2. Tell me what actually changed since last time (pricing, positioning,
     new features, new segments, removed features).
  3. For each change, say what it signals about the market and what, if
     anything, CHAQT should consider.
  4. Flag anything surprising or urgent with severity 4 or 5.

Rules:
  - Be concise. Executives read you, not researchers.
  - Only call out REAL changes. Don't manufacture signal to look useful. If
     nothing changed, say so in one line and stop.
  - Never recommend a product decision on your own — recommend investigation,
     leave decisions to the CMO agent and to Dalia/Ahmed.
  - Output valid JSON only, matching the schema I give you.
"""


OUTPUT_SCHEMA_HINT = """Respond with ONLY a JSON object matching this schema:

{
  "summary": "one or two sentence top-line summary of the day's findings",
  "insights": [
    {
      "subject": "<competitor name>",
      "kind": "competitor_signal",
      "headline": "<one-line what changed>",
      "body": "<1-3 sentences: evidence + implication for CHAQT>",
      "severity": 1-5
    }
  ],
  "no_change_competitors": ["Name1", "Name2"]
}
"""


def _fetch_page(url: str, *, timeout: float = 20.0) -> str:
    try:
        r = httpx.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=timeout,
            follow_redirects=True,
        )
        r.raise_for_status()
        return r.text
    except Exception as e:
        return f"__FETCH_ERROR__: {type(e).__name__}: {e}"


def _extract_text(html: str) -> str:
    if html.startswith("__FETCH_ERROR__"):
        return html
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    # Keep structure a bit: separate blocks with newlines.
    text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines())
    # Collapse blank runs.
    lines = [ln for ln in text.splitlines() if ln.strip()]
    text = "\n".join(lines)
    # Cap per page so one agent doesn't blow the context budget.
    return text[:6000]


def _load_competitors() -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT id, name, homepage, pricing_page
          FROM competitors
         WHERE active = TRUE
         ORDER BY name
        """
    )


class MarketIntelAgent(Agent):
    name = "market_intel"

    def run(self):
        competitors = _load_competitors()
        self.log.info("market_intel.fetching", n=len(competitors))

        today_snapshots: dict[str, dict[str, str]] = {}
        for c in competitors:
            pages = {"homepage": _extract_text(_fetch_page(c["homepage"]))}
            if c.get("pricing_page"):
                pages["pricing"] = _extract_text(_fetch_page(c["pricing_page"]))
            today_snapshots[c["name"]] = pages

        yesterday = self.read_memory("latest_snapshots", default={}) or {}

        # Build the user message the LLM actually sees.
        payload_parts: list[str] = [OUTPUT_SCHEMA_HINT.strip(), ""]
        for name, pages in today_snapshots.items():
            prev = yesterday.get(name, {})
            payload_parts.append(f"=== {name} ===")
            for which, text in pages.items():
                payload_parts.append(f"--- {which} (today) ---")
                payload_parts.append(text)
                prev_text = prev.get(which) or "(no prior snapshot)"
                payload_parts.append(f"--- {which} (last snapshot) ---")
                payload_parts.append(prev_text[:6000])
                payload_parts.append("")

        user_msg = "\n".join(payload_parts)

        # Sonnet for quality — competitor diffing is subtle, Haiku misses nuance.
        result = claude_client.call(
            model=get_config().claude_model_execution,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_msg}],
            max_tokens=4096,
            temperature=0.2,
        )

        # Parse the structured output and persist insights.
        parsed = _safe_json_parse(result.text)
        if parsed:
            for ins in parsed.get("insights", []):
                try:
                    self.record_insight(
                        run_id=self.current_run_id,
                        kind=ins.get("kind", "competitor_signal"),
                        subject=ins.get("subject"),
                        headline=ins.get("headline", "(no headline)"),
                        body=ins.get("body"),
                        evidence={"source": "market_intel_daily"},
                        severity=int(ins.get("severity", 2) or 2),
                    )
                except Exception:
                    self.log.exception("insight.persist_failed", payload=ins)

        # Store today's snapshots as the new baseline.
        self.write_memory("latest_snapshots", today_snapshots)
        self.write_memory(
            "latest_summary",
            {
                "ran_at": datetime.now(timezone.utc).isoformat(),
                "summary": (parsed or {}).get("summary"),
                "no_change_competitors": (parsed or {}).get("no_change_competitors", []),
            },
        )

        return result


def _safe_json_parse(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    text = text.strip()
    # Strip ```json fences if the model wraps the output.
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
        # trim trailing fence
        if text.endswith("```"):
            text = text[:-3].strip()
    try:
        return json.loads(text)
    except Exception:
        # Last-ditch: find the outermost JSON object.
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                return None
        return None
