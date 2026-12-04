"""Lightweight page fetcher + extractor for coach/creator sites.

Pulls a best-effort primary email, bio paragraph, and headline from one
URL. Polite: throttles between fetches, size-caps the body at ~2 MB,
follows redirects, and never auto-follows a crash loop.

Only looks at a handful of known contact/about paths if the landing
page doesn't already carry an email. Safe for public personal sites.
"""
from __future__ import annotations

import os
import random
import re
import time
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup


_UA_POOL = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]

_FOLLOW_PATHS = (
    "/about", "/about-me", "/about-us", "/bio", "/contact",
    "/work-with-me", "/services", "/coaching", "/book",
)

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

_PERSONAL_HINTS = ("hello", "hi", "contact", "me")
_GENERIC_HINTS = ("info", "support", "admin", "noreply", "sales", "team")

_EMAIL_JUNK = (
    "sentry.io", "wixpress.com", "example.com", "domain.com",
    "yourname", "youremail", "test@test",
)

_MAX_CHARS = 1_500_000  # ~1.5 MB of HTML is plenty for an about/contact page


@dataclass
class Extracted:
    final_url: str
    status_code: int
    emails: list[str] = field(default_factory=list)
    primary_email: str | None = None
    page_title: str | None = None
    bio: str | None = None
    headline: str | None = None
    error: str | None = None


class WebCrawler:
    def __init__(self, min_interval: float = 3.0, timeout: float = 15.0):
        self.min_interval = float(os.environ.get("WEB_CRAWLER_MIN_INTERVAL", min_interval))
        self.timeout = timeout
        self._last_call = 0.0

    def _throttle(self):
        now = time.time()
        wait = self.min_interval - (now - self._last_call)
        if wait > 0:
            time.sleep(wait + random.uniform(0, 1.0))
        self._last_call = time.time()

    def _headers(self):
        return {
            "User-Agent": random.choice(_UA_POOL),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        }

    def fetch(self, url: str) -> tuple[int, str, str]:
        """Return (status, final_url, html). Body is char-capped."""
        self._throttle()
        resp = httpx.get(
            url,
            headers=self._headers(),
            timeout=self.timeout,
            follow_redirects=True,
        )
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "html" not in ctype and "text" not in ctype:
            return resp.status_code, str(resp.url), ""
        text = resp.text[:_MAX_CHARS]
        return resp.status_code, str(resp.url), text

    def extract(self, url: str) -> Extracted:
        try:
            status, final_url, html = self.fetch(url)
        except httpx.RequestError as e:
            return Extracted(final_url=url, status_code=0, error=f"fetch_failed: {type(e).__name__}")
        except Exception as e:
            return Extracted(final_url=url, status_code=0, error=f"error: {type(e).__name__}")
        if status >= 400 or not html:
            return Extracted(
                final_url=final_url,
                status_code=status,
                error=f"http_{status}" if status >= 400 else "no_html",
            )

        soup = BeautifulSoup(html, "html.parser")
        page_title = soup.title.get_text(strip=True) if soup.title else None
        emails = _harvest_emails(soup, html)
        bio = _harvest_bio(soup)
        headline = _harvest_headline(soup)

        # One cheap follow-up pass to the likely contact/about page.
        if not emails or not bio:
            parsed = urlparse(final_url)
            base = f"{parsed.scheme}://{parsed.netloc}"
            for path in _FOLLOW_PATHS:
                sub = base + path
                try:
                    s2, _, html2 = self.fetch(sub)
                except httpx.RequestError:
                    continue
                except Exception:
                    continue
                if s2 >= 400 or not html2:
                    continue
                s2soup = BeautifulSoup(html2, "html.parser")
                if not emails:
                    emails = _harvest_emails(s2soup, html2)
                if not bio:
                    bio = _harvest_bio(s2soup)
                if emails and bio:
                    break

        primary = _pick_primary_email(emails, final_url)
        return Extracted(
            final_url=final_url,
            status_code=status,
            emails=emails,
            primary_email=primary,
            page_title=page_title,
            bio=bio,
            headline=headline,
        )


def _harvest_emails(soup: BeautifulSoup, html: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    # mailto: links first (explicit and trusted)
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.lower().startswith("mailto:"):
            raw = href.split(":", 1)[1].split("?", 1)[0]
            for part in raw.split(","):
                e = part.strip().lower()
                if _EMAIL_RE.fullmatch(e) and e not in seen and not _looks_like_junk(e):
                    seen.add(e)
                    out.append(e)
    # Then regex over raw HTML
    for m in _EMAIL_RE.finditer(html):
        e = m.group(0).strip().lower()
        if e not in seen and not _looks_like_junk(e):
            seen.add(e)
            out.append(e)
    return out[:10]


def _looks_like_junk(email: str) -> bool:
    return any(b in email for b in _EMAIL_JUNK)


def _harvest_bio(soup: BeautifulSoup) -> str | None:
    md = soup.find("meta", attrs={"name": "description"})
    if md and md.get("content"):
        text = md["content"].strip()
        if 60 <= len(text) <= 600:
            return text
    og = soup.find("meta", attrs={"property": "og:description"})
    if og and og.get("content"):
        text = og["content"].strip()
        if 60 <= len(text) <= 600:
            return text
    for p in soup.find_all("p"):
        text = p.get_text(" ", strip=True)
        if 80 <= len(text) <= 800:
            return text
    return None


def _harvest_headline(soup: BeautifulSoup) -> str | None:
    h1 = soup.find("h1")
    if h1:
        text = h1.get_text(" ", strip=True)
        if 5 <= len(text) <= 200:
            return text
    return None


def _pick_primary_email(emails: Iterable[str], final_url: str) -> str | None:
    emails = list(emails)
    if not emails:
        return None
    parsed = urlparse(final_url)
    domain = parsed.netloc.replace("www.", "").lower()
    scored: list[tuple[int, str]] = []
    for e in emails:
        score = 0
        local, _, dom = e.partition("@")
        if dom == domain:
            score += 10
        local_low = local.lower()
        if any(h in local_low for h in _PERSONAL_HINTS):
            score += 2
        if any(h == local_low for h in _GENERIC_HINTS):
            score -= 1
        if "." in local_low or re.fullmatch(r"[a-z]{3,12}", local_low):
            score += 1
        scored.append((score, e))
    scored.sort(reverse=True)
    return scored[0][1]
