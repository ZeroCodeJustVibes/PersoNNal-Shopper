"""Pluggable search backend: finds more shops and product pages than the comparison sites alone.

Providers (any combination; results are merged and de-duplicated):
- free web search via the `ddgs` library (MIT; Bing/DuckDuckGo/Google/Brave/Mojeek/Yahoo; no key, on by default)
- SearXNG (self-hosted metasearch: Google, Bing, DuckDuckGo, ... ; free)
- Brave Search API (independent index; free tier)
- SerpAPI Google Shopping (structured offers with prices from many shops)

Web results are only kept when they look like a product page of the wanted product, and are then
verified by reading the page's structured price data (same extractor as for shop offers).
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx

from .config import env, get_setting
from .sources.base import FetchError, Listing, host_of, parse_price, relevance
from .sources.generic import fetch_product

log = logging.getLogger("shopper.search")

REGION = {
    "CH": {"ddgs": "ch-de", "lang": "de-CH", "country": "ch", "gl": "ch", "google_domain": "google.ch", "tld": ".ch", "buy": "kaufen"},
    "DE": {"ddgs": "de-de", "lang": "de-DE", "country": "de", "gl": "de", "google_domain": "google.de", "tld": ".de", "buy": "kaufen"},
    "AT": {"ddgs": "at-de", "lang": "de-AT", "country": "at", "gl": "at", "google_domain": "google.at", "tld": ".at", "buy": "kaufen"},
}

# never product offers
NON_SHOP_HOSTS = (
    "youtube.", "reddit.", "wikipedia.", "facebook.", "instagram.", "tiktok.", "pinterest.", "twitter.", "x.com",
    "trustpilot.", "rtings.", "chip.de", "computerbild.", "testberichte.", "test.de", "srf.ch", "ktipp.ch",
    "techradar.", "theverge.", "notebookcheck.", "idealo.", "google.", "bing.", "duckduckgo.", "quora.",
)
NON_PRODUCT_PATH = re.compile(
    r"/(search|suche|s|q|find|catalogsearch|kategorie|category|categories|c|brand|marke|marken|blog|magazin|"
    r"ratgeber|news|forum|vergleich|compare|test)(/|\?|$)|[?&](q|query|search|keyword|fs)=", re.I)
SECOND_HAND_HOSTS = ("tutti.ch", "ricardo.ch", "kleinanzeigen.de", "ebay.", "willhaben.at", "anibis.ch")


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    provider: str = ""
    price: Optional[float] = None
    currency: str = ""
    shop: str = ""
    is_offer: bool = False  # came from a shopping vertical (merchant + price)


def providers() -> list[str]:
    out = []
    if get_setting("free_search") and _ddgs_available():
        out.append("web")
    if get_setting("searxng_url"):
        out.append("searxng")
    if get_setting("brave_api_key"):
        out.append("brave")
    if get_setting("serpapi_key"):
        out.append("serpapi")
    return out


def is_configured() -> bool:
    return bool(providers())


# ------------------------------------------------------------------ providers

def _ddgs_available() -> bool:
    try:
        import ddgs  # noqa: F401
        return True
    except ImportError:
        return False


def _ddgs_text(q: str, region: str, n: int) -> list[dict]:
    from ddgs import DDGS
    try:
        return DDGS(timeout=int(env.request_timeout)).text(q, region=REGION[region]["ddgs"], max_results=n)
    except Exception as e:  # noqa: BLE001 - ddgs raises a generic exception for "nothing found"
        if "no results" in str(e).lower():
            return []
        raise


async def _web(c: httpx.AsyncClient, q: str, region: str, n: int) -> list[SearchResult]:
    """Keyless metasearch (ddgs is synchronous -> run it in a thread)."""
    rows = await asyncio.to_thread(_ddgs_text, q, region, n)
    return [SearchResult(title=x.get("title", "") or "", url=x.get("href", "") or "", snippet=x.get("body", "") or "",
                         provider="web") for x in rows or [] if x.get("href")]


async def _searxng(c: httpx.AsyncClient, q: str, region: str, n: int) -> list[SearchResult]:
    base = get_setting("searxng_url").rstrip("/")
    r = await c.get(f"{base}/search", params={"q": q, "format": "json", "language": REGION[region]["lang"],
                                              "safesearch": 0})
    if r.status_code == 403:
        raise RuntimeError("SearXNG refused JSON output: add 'json' to search.formats in its settings.yml")
    r.raise_for_status()
    return [SearchResult(title=x.get("title", ""), url=x.get("url", ""), snippet=x.get("content", "") or "",
                         provider="searxng") for x in r.json().get("results", [])[:n] if x.get("url")]


async def _brave(c: httpx.AsyncClient, q: str, region: str, n: int) -> list[SearchResult]:
    r = await c.get("https://api.search.brave.com/res/v1/web/search",
                    params={"q": q, "country": REGION[region]["country"], "search_lang": "de", "count": min(n, 20)},
                    headers={"X-Subscription-Token": get_setting("brave_api_key"), "Accept": "application/json"})
    r.raise_for_status()
    out = []
    for x in (r.json().get("web") or {}).get("results", [])[:n]:
        price, cur = None, ""
        prod = x.get("product") or {}
        offer = (prod.get("offers") or [{}])[0] if isinstance(prod.get("offers"), list) else prod.get("offers") or {}
        if isinstance(offer, dict) and offer.get("price"):
            price, cur = parse_price(offer.get("price")), offer.get("priceCurrency", "")
        out.append(SearchResult(title=x.get("title", ""), url=x.get("url", ""), snippet=x.get("description", "") or "",
                                provider="brave", price=price, currency=cur))
    return out


async def _serpapi_shopping(c: httpx.AsyncClient, q: str, region: str, n: int) -> list[SearchResult]:
    reg = REGION[region]
    r = await c.get("https://serpapi.com/search.json",
                    params={"engine": "google_shopping", "q": q, "gl": reg["gl"], "hl": "de",
                            "google_domain": reg["google_domain"], "api_key": get_setting("serpapi_key"), "num": n})
    r.raise_for_status()
    data = r.json()
    if data.get("error"):
        raise RuntimeError(f"SerpAPI: {data['error']}")
    out = []
    for x in (data.get("shopping_results") or [])[:n]:
        link = x.get("link") or ""
        if not link or "google." in (urlparse(link).hostname or ""):
            continue  # only direct merchant links; Google's own product pages are not shops
        out.append(SearchResult(
            title=x.get("title", ""), url=link, provider="serpapi", is_offer=True, shop=x.get("source", ""),
            price=x.get("extracted_price") if isinstance(x.get("extracted_price"), (int, float)) else parse_price(x.get("price")),
            currency="CHF" if region == "CH" else "EUR"))
    return out


PROVIDERS = {"web": _web, "searxng": _searxng, "brave": _brave, "serpapi": _serpapi_shopping}


async def search(query: str, region: str = "CH", n: Optional[int] = None) -> tuple[list[SearchResult], list[str]]:
    """Query every configured provider in parallel. Returns (merged results, error messages)."""
    region = region if region in REGION else "CH"
    n = n or int(get_setting("search_max_results"))
    names = providers()
    if not names:
        return [], []
    async with httpx.AsyncClient(timeout=env.request_timeout, follow_redirects=True) as c:
        res = await asyncio.gather(*(PROVIDERS[p](c, query, region, n) for p in names), return_exceptions=True)
    merged: dict[str, SearchResult] = {}
    errors = []
    for name, r in zip(names, res):
        if isinstance(r, Exception):
            log.warning("%s search failed: %s", name, r)
            errors.append(f"{name}: {r}")
            continue
        for x in r:
            key = x.url.split("#")[0].rstrip("/")
            if key and key not in merged:
                merged[key] = x
    return list(merged.values()), errors


# ------------------------------------------------------------------ filtering + verification

def _host_in(host: str, patterns) -> bool:
    """'ebay.' matches any ebay.<tld> (and subdomains); 'x.com' matches x.com / www.x.com, not apex.com."""
    labels = host.split(".")
    for p in patterns:
        if p.endswith("."):
            if p[:-1] in labels[:-1]:
                return True
        elif host == p or host.endswith("." + p):
            return True
    return False


def looks_like_product_page(r: SearchResult, query: str, title: str) -> bool:
    host = (urlparse(r.url).hostname or "").lower()
    if not host or _host_in(host, NON_SHOP_HOSTS) or _host_in(host, SECOND_HAND_HOSTS):
        return False
    path = urlparse(r.url).path
    if NON_PRODUCT_PATH.search(r.url) or path in ("", "/"):
        return False
    text = f"{r.title} {r.url.replace('-', ' ').replace('_', ' ')}"
    return max(relevance(query, text), relevance(title, text)) >= 0.6


def _prefer_region(results: list[SearchResult], region: str) -> list[SearchResult]:
    tld = REGION.get(region, REGION["CH"])["tld"]
    return sorted(results, key=lambda r: (not r.is_offer, not (urlparse(r.url).hostname or "").endswith(tld)))


async def discover_offers(title: str, query: str, region: str, currency: str, *, limit: int = 6,
                          exclude: set[str] | None = None) -> tuple[list[Listing], list[str]]:
    """Search the web for shops selling `title`, verify each product page, return priced listings.
    Pages that block us but are clearly product pages are kept (unverified) up to 2."""
    exclude = {u.rstrip("/") for u in (exclude or set())}
    q = f"{query or title} {REGION.get(region, REGION['CH'])['buy']}"
    results, errors = await search(q, region)
    cands = [r for r in _prefer_region(results, region)
             if r.url.rstrip("/") not in exclude and (r.is_offer or looks_like_product_page(r, query, title))]
    # one page per shop is enough
    seen_hosts: set[str] = set()
    picked = []
    for r in cands:
        h = host_of(r.url)
        if h in seen_hosts:
            continue
        seen_hosts.add(h)
        picked.append(r)
        if len(picked) >= limit:
            break

    sem = asyncio.Semaphore(4)

    async def verify(r: SearchResult) -> Optional[Listing]:
        async with sem:
            try:
                got = await fetch_product(r.url)
            except FetchError as e:
                if e.status in (404, 410):
                    return None
                if r.is_offer and r.price:  # trust the shopping vertical's price, mark unverified
                    return Listing(source="search", shop=r.shop or host_of(r.url), title=r.title, url=r.url,
                                   price=r.price, currency=r.currency or currency, extra={"error": str(e)})
                return Listing(source="search", shop=r.shop or host_of(r.url), title=r.title, url=r.url, price=None,
                               currency=currency, extra={"error": f"not checked: {e}", "unverified": True})
            except Exception as e:  # noqa: BLE001
                log.debug("verify %s failed: %s", r.url, e)
                return None
        if got is None:
            if r.is_offer and r.price:
                return Listing(source="search", shop=r.shop or host_of(r.url), title=r.title, url=r.url,
                               price=r.price, currency=r.currency or currency,
                               extra={"error": "price from Google Shopping (page has no structured price)"})
            return None  # no structured product data -> probably not a product page
        # the page must really be about the product
        if max(relevance(query, got.title), relevance(title, got.title)) < 0.5:
            return None
        got.source = "search"
        got.shop = r.shop or got.shop or host_of(r.url)
        return got

    listings = [l for l in await asyncio.gather(*(verify(r) for r in picked)) if l is not None]
    verified = [l for l in listings if not l.extra.get("unverified")]
    unverified = [l for l in listings if l.extra.get("unverified")][:2]
    return verified + unverified, errors


async def research_context(item, n: int = 12) -> str:
    """Top web results for the shopping-list entry, handed to the AI as grounding."""
    reg = REGION.get(item.region, REGION["CH"])
    q = " ".join(x for x in (item.name, item.quality[:60] if item.quality else "", reg["buy"]) if x)
    results, _ = await search(q, item.region, n=n)
    if not results:
        return ""
    lines = [f"- {r.title} — {r.url}" + (f" — {r.price} {r.currency} at {r.shop}" if r.price else "")
             + (f"\n  {r.snippet[:200]}" if r.snippet else "") for r in results[:n]]
    return ("Web search results for this item (use them to find current products and real shop URLs; "
            "you may search further):\n" + "\n".join(lines))
