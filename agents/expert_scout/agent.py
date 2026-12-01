"""Expert Scout Agent — find CHAQT's ICP (experts who monetize their time).

Pipeline each run:
  1. Pull a page of candidates from Apollo matching CHAQT's ICP filters.
  2. Ask Claude to score each one for fit (1-10) + tag them.
  3. Insert the strong ones into `targets` with status='new' so the Outreach
     Writer picks them up next.

Deduped by email on insert — re-running is safe.
"""
from __future__ import annotations

import json
from typing import Any

from shared import apollo_client
from shared import claude as claude_client
from shared import db
from shared.agent_base import Agent
from shared.config import get_config


# ICP: people already monetizing their expertise OR obviously able to.
# MENA / Arabic-speaking skew because that's where CHAQT has the strongest hook
# (lower fees vs western platforms, Arabic UI, local payment rails).
ICP_SEARCHES = [
    {
        "person_titles": ["coach", "business coach", "life coach", "executive coach"],
        "person_locations": [
            "United Arab Emirates", "Saudi Arabia", "Egypt", "Jordan",
        ],
    },
    {
        "person_titles": ["psychologist", "therapist", "counselor", "nutritionist"],
        "person_locations": [
            "United Arab Emirates", "Saudi Arabia", "Egypt", "Jordan",
        ],
    },
    {
        "person_titles": ["consultant", "advisor", "mentor"],
        "person_locations": ["United Arab Emirates", "Saudi Arabia", "Egypt"],
    },
]


SYSTEM_PROMPT = """You are the Expert Scout agent for CHAQT (chaqt.com).

CHAQT lets experts (coaches, doctors, consultants, therapists, influencers)
charge for chats / voice / video consultations. Lower fees than Western
platforms and native Arabic UI are the biggest hooks.

You get a batch of people pulled from Apollo. For each one, decide:
  - fit_score 1-10: how well they match our ICP
  - fit_reason: one short sentence
  - tags: short labels like coach, mentor, arabic, MENA, already_monetizes, high_follower, team_lead

Scoring guide:
  - 9-10: Clearly monetizes 1:1 time, MENA-based or Arabic-speaking, visible audience.
  - 7-8: Solid professional who could monetize, right geo, no explicit proof yet.
  - 5-6: Decent profile but doesn't fit the core wedge.
  - 1-4: Weak fit — corporate role, no monetization angle, no audience.

Skip anyone with fit_score < 6 in your output. Never fabricate — if a field is
missing, leave it out.

Output valid JSON only."""


OUTPUT_SCHEMA_HINT = """Respond with ONLY a JSON object matching this schema:

{
  "selections": [
    {
      "external_id": "...",       // apollo person id, verbatim
      "fit_score": 1-10,
      "fit_reason": "one sentence",
      "tags": ["tag1", "tag2"]
    }
  ]
}
"""


class ExpertScoutAgent(Agent):
    name = "expert_scout"

    # How many ICP search slices we run per invocation
    searches_per_run = 1

    # Apollo credits are finite — cap the batch
    per_page = 10

    # Hard cap on enrichment credits per run — protects the Apollo budget.
    max_enrichments_per_run = 5

    def run(self):
        # Remember how many searches we've done so we rotate through slices.
        offset = int(self.read_memory("search_cursor", default=0) or 0)
        total_inserted = 0
        total_scored = 0
        enriched_count = 0

        last_api_result: Any = None
        for i in range(self.searches_per_run):
            idx = (offset + i) % len(ICP_SEARCHES)
            query = ICP_SEARCHES[idx]
            self.log.info("scout.search", idx=idx, query=query)

            try:
                api = apollo_client.mixed_people_search(
                    per_page=self.per_page, page=1, **query
                )
            except Exception:
                self.log.exception("scout.apollo_failed", idx=idx)
                continue
            last_api_result = api

            # Apollo returns results under either 'people' or 'contacts' depending
            # on the endpoint + plan. Union them.
            people = (api.get("people") or []) + (api.get("contacts") or [])
            self.log.info(
                "scout.response",
                idx=idx,
                keys=list(api.keys()),
                people_count=len(api.get("people") or []),
                contacts_count=len(api.get("contacts") or []),
                pagination=api.get("pagination"),
            )
            if not people:
                continue

            # Compact the people payload before sending to Claude.
            compact = []
            for p in people:
                compact.append(
                    {
                        "external_id": p.get("id"),
                        "name": p.get("name"),
                        "title": p.get("title"),
                        "company": (p.get("organization") or {}).get("name"),
                        "linkedin_url": p.get("linkedin_url"),
                        "twitter_url": p.get("twitter_url"),
                        "country": p.get("country"),
                        "city": p.get("city"),
                        "headline": (p.get("headline") or "")[:300],
                    }
                )

            user_msg = (
                OUTPUT_SCHEMA_HINT.strip()
                + "\n\nICP search criteria for this batch:\n"
                + json.dumps(query, indent=2)
                + "\n\nCandidates:\n"
                + json.dumps(compact, ensure_ascii=False, indent=2)
            )

            result = claude_client.call(
                model=get_config().claude_model_execution,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_msg}],
                max_tokens=3072,
                temperature=0.2,
            )

            parsed = _safe_json_parse(result.text) or {}
            selections = parsed.get("selections") or []

            by_id = {p.get("id"): p for p in people}
            for sel in selections:
                p = by_id.get(sel.get("external_id"))
                if not p:
                    continue
                score = int(sel.get("fit_score", 0) or 0)
                total_scored += 1
                if score < 7:
                    continue

                email = (p.get("email") or "").strip() or None
                # Apollo api_search returns anonymized people with no email.
                # For strong matches, spend 1 lead credit to enrich by Apollo id.
                if not email and p.get("id") and enriched_count < self.max_enrichments_per_run:
                    try:
                        enriched_count += 1
                        enriched = apollo_client.enrich_person(person_id=p.get("id"))
                        person = enriched.get("person") or {}
                        email = (person.get("email") or "").strip() or None
                        # Merge enriched fields back into our record
                        for k in ("name", "first_name", "last_name", "title",
                                  "country", "city", "linkedin_url",
                                  "twitter_url", "headline", "email_status"):
                            if person.get(k) and not p.get(k):
                                p[k] = person.get(k)
                    except Exception as e:
                        self.log.error("scout.enrich_failed",
                                       ext_id=p.get("id"), err=str(e)[:200])
                if not email:
                    continue

                try:
                    db.execute(
                        """
                        INSERT INTO targets
                          (external_id, source, full_name, first_name, last_name,
                           title, company, email, email_status, linkedin_url,
                           twitter_handle, country, city, tags, bio,
                           evidence, fit_score, fit_reason, status)
                        VALUES (%s, 'apollo', %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s::jsonb, %s, %s, 'new')
                        ON CONFLICT (lower(email))
                        WHERE email IS NOT NULL
                        DO NOTHING
                        """,
                        (
                            p.get("id"),
                            p.get("name"),
                            p.get("first_name"),
                            p.get("last_name"),
                            p.get("title"),
                            (p.get("organization") or {}).get("name"),
                            email,
                            p.get("email_status"),
                            p.get("linkedin_url"),
                            (p.get("twitter_url") or "").rsplit("/", 1)[-1] or None,
                            p.get("country"),
                            p.get("city"),
                            sel.get("tags") or [],
                            (p.get("headline") or "")[:500],
                            json.dumps({"apollo": p, "selection": sel}, default=str),
                            score,
                            sel.get("fit_reason"),
                        ),
                    )
                    total_inserted += 1
                except Exception:
                    self.log.exception("scout.insert_failed", ext_id=p.get("id"))

        # Rotate cursor + save a short summary
        self.write_memory("search_cursor", offset + self.searches_per_run)
        self.write_memory("last_run_summary", {
            "scored": total_scored,
            "inserted": total_inserted,
            "enriched": enriched_count,
        })
        self.record_insight(
            run_id=self.current_run_id,
            kind="scout_summary",
            headline=(
                f"Scored {total_scored}, enriched {enriched_count}, "
                f"added {total_inserted} new targets"
            ),
            body=None,
            evidence={"source": "expert_scout"},
            severity=1,
        )
        self.log.info(
            "scout.done",
            scored=total_scored,
            enriched=enriched_count,
            inserted=total_inserted,
        )

        return result if total_scored else _dummy_result_for_empty_run(last_api_result)


def _dummy_result_for_empty_run(api_result):
    """When Apollo returned nothing, we still want an agent_runs row to record
    the work. Produce a ClaudeResult-shaped object with zero tokens."""
    from shared.claude import ClaudeResult
    return ClaudeResult(
        text=json.dumps({"selections": []}),
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_creation_tokens=0,
        cost_usd=0.0,
        model=get_config().claude_model_execution,
        raw=api_result,
    )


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
