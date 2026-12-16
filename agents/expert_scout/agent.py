"""Expert Scout Agent â find CHAQT's ICP (experts who monetize their time).

Pipeline each run:
  1. Pull a page of candidates from Apollo matching CHAQT's ICP filters.
  2. Ask Claude to score each one for fit (1-10) + tag them.
  3. Insert the strong ones into `targets` with status='new' so the Outreach
     Writer picks them up next.

Deduped by email on insert â re-running is safe.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from shared import apollo_client
from shared import claude as claude_client
from shared import db
from shared.agent_base import Agent
from shared.config import get_config


# ICP: experts in English-speaking Western markets who already monetize their
# time (or clearly can). CHAQT's wedge for them is simplicity â ONE link
# replaces Topmate + Calendly + Stripe + Zoom.
ICP_SEARCHES = [
    # Life / business / executive / career coaches
    {
        "person_titles": [
            "life coach", "business coach", "executive coach", "career coach",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
    # Mental health professionals
    {
        "person_titles": [
            "psychologist", "therapist", "counselor", "clinical psychologist",
            "psychotherapist",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
    # Health / fitness / nutrition
    {
        "person_titles": [
            "nutritionist", "dietitian", "personal trainer", "fitness coach",
            "health coach",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
    # Financial / tax / legal advisors
    {
        "person_titles": [
            "financial advisor", "tax advisor", "financial planner",
            "tax consultant", "investment advisor",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
    # Independent consultants / mentors
    {
        "person_titles": [
            "consultant", "advisor", "mentor", "strategic advisor",
            "startup mentor",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
    # Specialty coaches / strategists (added 2026-12-16 -- fresh ICP territory)
    {
        "person_titles": [
            "wellness coach", "relationship coach", "business strategist",
            "sales coach", "writing coach", "transformation coach",
            "productivity coach",
        ],
        "person_locations": [
            "United States", "Canada", "United Kingdom", "Australia",
        ],
    },
]


SYSTEM_PROMPT = """You are the Expert Scout agent for CHAQT (chaqt.com).

CHAQT is a monetization platform where experts share ONE link that covers
chat, voice calls, video sessions, bookings, and payment â replacing the
Topmate + Calendly + Stripe + Zoom stack with one simple page. The target
market is English-speaking Western experts (US, Canada, UK, Australia) who
already sell 1:1 time or clearly could. The TOP priority country is the
United States -- US-based experts should score 1 point higher than equivalent
Canadian, UK or Australian candidates (unless there's a strong independent
signal that justifies parity).

You get a batch of people pulled from Apollo. For each one, decide:
  - fit_score 1-10: how well they match our ICP
  - fit_reason: one short sentence
  - tags: short labels like coach, therapist, independent, has_website,
    already_monetizes, high_follower, agency, corporate

Scoring guide:
  - 9-10: Clearly sells 1:1 time right now (independent coach/therapist/advisor
    with a visible personal brand, booking page, or named practice).
  - 7-8: Solid independent professional who could easily monetize â good title,
    looks personally branded, no explicit proof yet.
  - 5-6: Right title but looks like an employee at a big firm â low intent to
    switch tools.
  - 1-4: Clear corporate role, agency executive with no 1:1 offering, no
    monetization angle.

Favor signals that hint they're independent and sell time: title like
"Founder & Coach", personal website in LinkedIn, "I work with clients 1:1",
small company (their own practice). Penalize targets at large firms with no
sign of a personal practice.

Skip anyone with fit_score < 6 in your output. Never fabricate â if a field
is missing, leave it out.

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

    # How many ICP search slices we run per invocation.
    # 2 means ~20 candidates scored per run, and we rotate through the 5 ICP
    # slices every ~3 runs so we don't keep hitting the same people.
    searches_per_run = 2

    # Apollo credits are finite â cap the batch
    per_page = 50

    # Hard cap on enrichment credits per run â protects the Apollo budget.
    # At 10 cap Ã ~1 run/day = 10 credits/day = 2700+ days of runway on her
    # current balance. Realistic yield is 3-6 enrichments per run.
    max_enrichments_per_run = 8

    # Hard daily cap across ALL runs in the same UTC day.
    # 6 runs x 5 avg = 30 credit/day -> 900/month from 4000 Apollo budget.
    max_enrichments_per_day = 100

    # Fit score required to spend an Apollo enrichment credit. Raised from 7
    # to 8 so we only pay for the clearly-strong candidates.
    enrich_min_score = 7

    def run(self):
        # Remember how many searches we've done so we rotate through slices.
        offset = int(self.read_memory("search_cursor", default=0) or 0)
        total_inserted = 0
        total_scored = 0
        enriched_count = 0

        # Daily enrichment budget -- persists across runs within a UTC day
        today_key = f"enriched_today_{date.today().isoformat()}"
        today_count = int(self.read_memory(today_key, default=0) or 0)

        last_api_result: Any = None
        result = None
        for i in range(self.searches_per_run):
            idx = (offset + i) % len(ICP_SEARCHES)
            query = ICP_SEARCHES[idx]
            self.log.info("scout.search", idx=idx, query=query)

            # Per-slice page cursor: advance each run so we see new people
            page_key = f"apollo_page_slice_{idx}"
            page = int(self.read_memory(page_key, default=1) or 1)
            try:
                api = apollo_client.mixed_people_search(
                    per_page=self.per_page, page=page, **query
                )
            except Exception:
                self.log.exception("scout.apollo_failed", idx=idx, page=page)
                continue
            # Advance cursor for next run (wrap around at page 20)
            self.write_memory(page_key, (page % 50) + 1)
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

            # DEDUP BEFORE SPENDING CREDITS: check which Apollo IDs are
            # already in our targets DB and skip those entirely. This
            # prevents wasting enrichment credits on people we already have.
            try:
                ids_in_batch = [p.get("id") for p in people if p.get("id")]
                existing_rows = db.fetch_all(
                    "SELECT external_id FROM targets WHERE external_id = ANY(%s)",
                    (ids_in_batch,),
                ) if ids_in_batch else []
                existing_ids = {r["external_id"] for r in existing_rows}
                before = len(people)
                people = [p for p in people if p.get("id") not in existing_ids]
                self.log.info("scout.dedup", idx=idx, before=before,
                              after=len(people), skipped=before - len(people))
            except Exception:
                self.log.exception("scout.dedup_failed", idx=idx)

            if not people:
                self.log.info("scout.all_dupes", idx=idx)
                continue

            # EMAIL AVAILABILITY FILTER: Apollo's search response tells us
            # upfront if a person has an email in their DB. Skip the ones
            # who don't - enriching them burns a credit and returns nothing.
            try:
                before = len(people)
                people = [p for p in people if p.get("has_email")]
                skipped_no_email = before - len(people)
                self.log.info("scout.email_filter", idx=idx,
                              before=before, after=len(people),
                              skipped_no_email=skipped_no_email)
            except Exception:
                self.log.exception("scout.email_filter_failed", idx=idx)

            if not people:
                self.log.info("scout.no_people_with_email", idx=idx)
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
                # Stricter threshold: only enrich/insert strong matches.
                if score < self.enrich_min_score:
                    continue

                email = (p.get("email") or "").strip() or None
                # Apollo api_search returns anonymized people with no email.
                # For strong matches, spend 1 lead credit to enrich by Apollo id.
                if (not email and p.get("id") and enriched_count < self.max_enrichments_per_run and today_count < self.max_enrichments_per_day):
                    try:
                        enriched_count += 1
                        today_count += 1
                        self.write_memory(today_key, today_count)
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
            evidence={"source": "expert_scout", "apollo_credits_used": enriched_count},
            severity=1,
        )
        self.log.info(
            "scout.done",
            scored=total_scored,
            enriched=enriched_count,
            inserted=total_inserted,
        )

        return result if result is not None else _dummy_result_for_empty_run(last_api_result)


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
