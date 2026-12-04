"""Free web search via DuckDuckGo HTML endpoint.

Why DuckDuckGo instead of Google: Google throws captcha after ~100 raw
POSTs from one IP; DuckDuckGo's /html/ endpoint tolerates moderate
traffic without one. No API key, no credit cost.

Client-side rate limit (default 10 s between calls) + random jitter
so we don't look like a bot. On 429 we surface the error and the
caller stops for this run.
"""
from __future__ import annotations

import os
import random
import time
from dataclasses import dataclass
from urllib.parse import urlparse, parse_qs, unquote

import httpx
from bs4 import BeautifulSoup


_UA_POOL = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


class WebSearchError(Exception):
    pass


class DuckDuckGoClient:
    BASE_URL = "https://html.duckduckgo.com/html/"

    def __init__(self, min_interval: float = 10.0, timeout: float = 20.0):
        self.min_interval = float(os.environ.get("WEB_SEARCH_MIN_INTERVAL", min_interval))
        self.timeout = timeout
        self._last_call = 0.0

    def _throttle(self):
        now = time.time()
        wait = self.min_interval - (now - self._last_call)
        if wait > 0:
            time.sleep(wait + random.uniform(0, 1.5))
        self._last_call = time.time()

    def _headers(self):
        return {
            "User-Agent": random.choice(_UA_POOL),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        }

    def search(self, query: str, max_results: int = 25) -> list[SearchResult]:
        self._throttle()
        try:
            resp = httpx.post(
                self.BASE_URL,
                data={"q": query, "kl": "us-en"},
                headers=self._headers(),
                timeout=self.timeout,
                follow_redirects=True,
            )
        except httpx.RequestError as e:
            raise WebSearchError(f"request_failed: {type(e).__name__}") from e
        if resp.status_code == 429:
            raise WebSearchError("rate_limited")
        if resp.status_code >= 400:
            raise WebSearchError(f"http_{resp.status_code}")

        soup = BeautifulSoup(resp.text, "html.parser")
        out: list[SearchResult] = []
        for a in soup.select("a.result__a")[:max_results]:
            raw_href = a.get("href", "")
            url = _clean_duckduckgo_url(raw_href)
            if not url:
                continue
            title = a.get_text(strip=True)
            parent = a.find_parent("div", class_="result")
            snippet_el = parent.select_one(".result__snippet") if parent else None
            snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
            out.append(SearchResult(title=title, url=url, snippet=snippet))
        return out


def _clean_duckduckgo_url(href: str) -> str | None:
    """DDG wraps results as //duckduckgo.com/l/?uddg=<encoded>."""
    if not href:
        return None
    if href.startswith("//"):
        href = "https:" + href
    try:
        parsed = urlparse(href)
    except Exception:
        return None
    if "duckduckgo.com" in (parsed.netloc or "") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        inner = qs.get("uddg", [None])[0]
        if inner:
            return unquote(inner)
    if href.startswith(("http://", "https://")):
        return href
    return None
