"""kleinanzeigen.de (German classifieds).

Card parsing adapted from rofldark/kleinanzeigen-radar (MIT License,
Copyright (c) 2026 rofldark). See NOTICE.md.

Result cards look like:
  <li data-clickable="card"> <article data-adid=… data-href=…> <h3><a>title</a></h3>
  … <p class="… text-title3 …">1.250 € VB</p> … </article></li>
"""
from __future__ import annotations

import html as htmllib
import re
from urllib.parse import quote

from .base import Listing, fetch, parse_price
from .cards import extract_cards

NAME = "kleinanzeigen"
BASE = "https://www.kleinanzeigen.de"

_CARD_RE = re.compile(r'<li\b[^>]*data-clickable="card"[^>]*>(.*?)</li>', re.S)
_ARTICLE_RE = re.compile(r'<article\b[^>]*\bdata-adid="(\d+)"[^>]*>', re.S)
_HREF_RE = re.compile(r'\bdata-href="([^"]+)"')
_TITLE_RE = re.compile(r"<h2\b[^>]*>\s*<a\b[^>]*>(.*?)</a>|<h3\b[^>]*>\s*<a\b[^>]*>(.*?)</a>", re.S)
_PRICE_RE = re.compile(r'<p\b[^>]*class="[^"]*(?:text-title3|aditem-main--middle--price)[^"]*"[^>]*>(.*?)</p>', re.S)
_IMG_RE = re.compile(r'<img\b[^>]*\b(?:src|data-imgsrc)="(https://[^"]+)"')
_LOC_RE = re.compile(r'aditem-main--top--left"[^>]*>(.*?)</div>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(_TAG_RE.sub(" ", fragment))).strip()


def search_url(query: str, price_min: float | None = None, price_max: float | None = None) -> str:
    segs = []
    if price_min is not None or price_max is not None:
        segs.append(f"preis:{'' if price_min is None else int(price_min)}:{'' if price_max is None else int(price_max)}")
    segs.append(quote(re.sub(r"\s+", "-", query.strip().lower())))
    return f"{BASE}/s-{'/'.join(segs)}/k0"


def parse_search(html: str) -> list[Listing]:
    out: list[Listing] = []
    for card in _CARD_RE.findall(html):
        art = _ARTICLE_RE.search(card)
        if not art:
            continue
        tag = art.group(0)
        href_m = _HREF_RE.search(tag)
        title_m = _TITLE_RE.search(card)
        price_m = _PRICE_RE.search(card)
        if not title_m:
            continue
        title = _text(title_m.group(1) or title_m.group(2) or "")
        price_txt = _text(price_m.group(1)) if price_m else ""
        if "gesuch" in card.lower() and "gesuch" in title.lower():
            continue  # "wanted" ads are not offers
        img = _IMG_RE.search(card)
        loc = _LOC_RE.search(card)
        href = href_m.group(1) if href_m else f"/s-anzeige/{art.group(1)}"
        out.append(Listing(
            source=NAME, shop="kleinanzeigen.de", title=title, url=BASE + href if href.startswith("/") else href,
            price=parse_price(price_txt), currency="EUR", condition="used",
            image_url=htmllib.unescape(img.group(1)) if img else "",
            location=_text(loc.group(1)) if loc else "",
            extra={"negotiable": "VB" in price_txt},
        ))
    if out:
        return out
    return extract_cards(html, BASE, r"/s-anzeige/", NAME, condition="used", default_currency="EUR")


async def search(query: str, region: str = "DE") -> list[Listing]:
    return parse_search(await fetch(search_url(query), lang="de-DE,de;q=0.9"))
