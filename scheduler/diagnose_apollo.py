"""Zero-cost Apollo diagnostic.

Calls Apollo's api_search with a single search and prints the raw response
structure. No Claude calls, no DB writes, no enrichments. One lead credit at
most — usually zero (search alone doesn't spend credits).
"""
from __future__ import annotations

import json

from shared import apollo_client
from shared.logger import get_logger


def main():
    log = get_logger("diag_apollo")
    log.info("diag.start")

    resp = apollo_client.mixed_people_search(
        person_titles=["coach"],
        person_locations=["United Arab Emirates"],
        per_page=3,
    )

    print("--- Apollo /mixed_people/api_search response structure ---")
    print(f"Top-level keys: {list(resp.keys())}")
    for key in ("people", "contacts"):
        items = resp.get(key) or []
        print(f"  {key}: {len(items)} item(s)")
        if items:
            # Print just the fields we care about for the first item.
            first = items[0]
            interesting = {
                k: first.get(k) for k in
                ("id", "name", "title", "email", "email_status",
                 "country", "city", "linkedin_url", "organization")
                if first.get(k) is not None
            }
            print(f"  first {key}[0]: {json.dumps(interesting, indent=2, default=str)}")

    pag = resp.get("pagination") or {}
    print(f"Pagination: {json.dumps(pag, default=str)}")

    print("DONE")


if __name__ == "__main__":
    main()
