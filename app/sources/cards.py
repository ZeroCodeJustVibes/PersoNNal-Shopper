"""Heuristic "result card" extraction used as a fallback when a site's markup changes.

Finds links whose href matches a product-URL pattern, climbs to the smallest
ancestor that also contains a price-looking text, and reads title + price from it.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser, LexborNode as Node

from .base import Listing, detect_currency, parse_price

PRICE_TEXT = re.compile(r"(?:CHF|EUR|€|Fr\.)\s*\d[\d'’.,\s]*(?:[.,]–|[.,]-|[.,]\d{2})?|\d[\d'’.,]*\s*(?:€|CHF|EUR)|\d[\d'’]*\.[–-]")


def _price_in(node: Node) -> Optional[str]:
    txt = node.text(separator=" ", strip=True)
    m = PRICE_TEXT.search(txt)
    return m.group(0) if m else None


def extract_cards(html: str, base_url: str, href_re: str, source: str, *, condition: str = "new",
                  default_currency: str = "", max_depth: int = 6, limit: int = 40) -> list[Listing]:
    tree = HTMLParser(html)
    rx = re.compile(href_re)
    seen: set[str] = set()
    out: list[Listing] = []
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        if not rx.search(href):
            continue
        url = urljoin(base_url, href.split("#")[0])
        if url in seen:
            continue
        node: Optional[Node] = a
        price_txt = None
        for _ in range(max_depth):
            node = node.parent if node is not None else None
            if node is None:
                break
            price_txt = _price_in(node)
            if price_txt:
                break
        if not price_txt or node is None:
            continue
        title = (a.attributes.get("title") or a.text(separator=" ", strip=True) or "").strip()
        if len(title) < 4:
            h = node.css_first("h2, h3, h4, [class*=title], [class*=name]")
            title = h.text(separator=" ", strip=True) if h else title
        if len(title) < 4:
            continue
        img = node.css_first("img")
        image = ""
        if img is not None:
            image = img.attributes.get("src") or img.attributes.get("data-src") or ""
            if image.startswith("data:"):
                image = img.attributes.get("data-src") or ""
        seen.add(url)
        out.append(Listing(
            source=source, title=title[:300], url=url, price=parse_price(price_txt),
            currency=detect_currency(price_txt, default_currency), condition=condition,
            image_url=urljoin(base_url, image) if image else "",
        ))
        if len(out) >= limit:
            break
    return out
