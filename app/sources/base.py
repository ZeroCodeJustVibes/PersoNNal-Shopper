"""Shared plumbing for all sources: result type, polite HTTP fetching and parsing helpers."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import httpx

from ..config import env

log = logging.getLogger("shopper.sources")


@dataclass
class Listing:
    """A single price observation from any source."""

    source: str
    title: str
    url: str
    price: Optional[float]
    currency: str = ""
    condition: str = "new"  # new | used
    shop: str = ""
    shipping: Optional[float] = None
    available: Optional[bool] = None
    image_url: str = ""
    location: str = ""
    extra: dict = field(default_factory=dict)


class FetchError(Exception):
    def __init__(self, message: str, blocked: bool = False, status: int | None = None):
        super().__init__(message)
        self.blocked = blocked
        self.status = status


BLOCK_MARKERS = (
    "just a moment",
    "cf-chl",
    "captcha",
    "datadome",
    "access denied",
    "are you a robot",
    "bot protection",
)

# ---------------------------------------------------------------- fetching

_host_last: dict[str, float] = {}
_host_locks: dict[str, asyncio.Lock] = {}


def _headers(lang: str) -> dict:
    return {
        "User-Agent": env.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
        "Accept-Language": lang,
    }


async def fetch(url: str, *, lang: str = "de-CH,de;q=0.9,en;q=0.7", accept_json: bool = False,
                extra_headers: dict | None = None) -> str:
    """GET a page politely (per-host delay). Uses curl_cffi browser impersonation when
    available (helps with TLS-fingerprint based bot walls), otherwise httpx."""
    host = urlparse(url).hostname or ""
    lock = _host_locks.setdefault(host, asyncio.Lock())
    async with lock:
        wait = env.request_delay_seconds - (time.monotonic() - _host_last.get(host, 0))
        if wait > 0:
            await asyncio.sleep(wait)
        headers = _headers(lang)
        if accept_json:
            headers["Accept"] = "application/json, text/plain, */*"
        if extra_headers:
            headers.update(extra_headers)
        try:
            status, text = await _do_get(url, headers)
        finally:
            _host_last[host] = time.monotonic()

    if status in (401, 403, 429, 503):
        raise FetchError(f"{host} refused the request (HTTP {status})", blocked=True, status=status)
    if status >= 400:
        raise FetchError(f"{host}: HTTP {status}", status=status)
    head = text[:4000].lower()
    if "<title>" in head and any(m in head for m in BLOCK_MARKERS) and len(text) < 60000:
        raise FetchError(f"{host} answered with a bot check page", blocked=True, status=status)
    return text


async def _do_get(url: str, headers: dict) -> tuple[int, str]:
    if env.use_curl_cffi:
        try:
            from curl_cffi.requests import AsyncSession  # type: ignore

            async with AsyncSession(impersonate="chrome", timeout=env.request_timeout) as s:
                # curl_cffi sets a matching UA itself; passing ours keeps Accept-Language etc.
                h = {k: v for k, v in headers.items() if k != "User-Agent"}
                r = await s.get(url, headers=h, allow_redirects=True)
                return r.status_code, r.text
        except ImportError:
            pass
        except Exception as e:  # network error -> fall through to httpx for a second try
            log.debug("curl_cffi failed for %s: %s", url, e)
    try:
        async with httpx.AsyncClient(timeout=env.request_timeout, follow_redirects=True,
                                     headers=headers) as c:
            r = await c.get(url)
            return r.status_code, r.text
    except httpx.HTTPError as e:
        raise FetchError(f"network error for {urlparse(url).hostname}: {e}") from e


# ---------------------------------------------------------------- parsing helpers

_NUM_RE = re.compile(r"\d[\d'’   .,]*")


def parse_price(text: Any) -> Optional[float]:
    """Parse prices in Swiss, German and English notation.

    "CHF 1'299.–" -> 1299.0, "1.299,00 €" -> 1299.0, "€1,299.99" -> 1299.99,
    "349.-" -> 349.0, "Zu verschenken" -> 0.0, "VB" -> None
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip()
    if not s:
        return None
    if re.search(r"verschenk|gratis|free", s, re.I):
        return 0.0
    m = _NUM_RE.search(s)
    if not m:
        return None
    num = re.sub(r"[\s'’  ]", "", m.group(0)).rstrip(".,")
    if "," in num and "." in num:
        # whichever comes last is the decimal separator
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        head, _, tail = num.rpartition(",")
        num = (head.replace(",", "") + "." + tail) if len(tail) in (1, 2) else num.replace(",", "")
    elif "." in num:
        head, _, tail = num.rpartition(".")
        if len(tail) == 3 and head:  # 1.299 -> thousands separator
            num = num.replace(".", "")
        else:
            num = head.replace(".", "") + "." + tail
    try:
        return float(num)
    except ValueError:
        return None


def detect_currency(text: str, default: str = "") -> str:
    t = text or ""
    if "CHF" in t or "Fr." in t or "SFr" in t:
        return "CHF"
    if "€" in t or "EUR" in t:
        return "EUR"
    if "$" in t or "USD" in t:
        return "USD"
    return default


def next_data(html: str) -> Any:
    """Return the parsed Next.js __NEXT_DATA__ JSON island, or None."""
    m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def json_ld_blocks(html: str) -> list[Any]:
    out = []
    for m in re.finditer(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        raw = m.group(1).strip()
        try:
            out.append(json.loads(raw))
        except ValueError:
            # some shops put several objects or trailing commas; try a lenient fix
            try:
                out.append(json.loads(re.sub(r",\s*([}\]])", r"\1", raw)))
            except ValueError:
                continue
    return out


def walk(obj: Any) -> Iterable[Any]:
    """Breadth-first iteration over every dict/list node of a JSON structure (keeps document order)."""
    queue = deque([obj])
    while queue:
        cur = queue.popleft()
        yield cur
        if isinstance(cur, dict):
            queue.extend(cur.values())
        elif isinstance(cur, list):
            queue.extend(cur)


_STOP = {"the", "and", "der", "die", "das", "und", "mit", "for", "für", "von", "set", "neu", "new"}


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t not in _STOP and len(t) > 1]


def relevance(query: str, title: str) -> float:
    """Share of query tokens found in the title (0..1). Model numbers (tokens with
    digits) are required: if one is missing the score is capped at 0.4."""
    q = tokens(query)
    if not q:
        return 0.0
    t = set(tokens(title))
    joined = "".join(tokens(title))
    hits = [tok for tok in q if tok in t or (len(tok) > 3 and tok in joined)]
    score = len(hits) / len(q)
    if any(any(ch.isdigit() for ch in tok) and tok not in hits for tok in q):
        score = min(score, 0.4)
    return score


def host_of(url: str) -> str:
    h = (urlparse(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h
