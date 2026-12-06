"""Toppreise.ch (Swiss price comparison).

Search: https://www.toppreise.ch/produktsuche?q=<query>
Product pages: /preisvergleich/<category>/<slug>-p<id>
"""
from __future__ import annotations

from urllib.parse import quote_plus

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .base import Listing, fetch, parse_price
from .cards import extract_cards

NAME = "toppreise"
BASE = "https://www.toppreise.ch"


def search_url(query: str) -> str:
    return f"{BASE}/produktsuche?q={quote_plus(query)}"


def parse_search(html: str) -> list[Listing]:
    out: list[Listing] = []
    tree = HTMLParser(html)
    for row in tree.css(".Plugin_Product, .productItem, [class*='ProductListItem'], [data-product-id]"):
        link = row.css_first("a[href*='/preisvergleich/']")
        price = row.css_first(".Plugin_Price, [class*='price'], [class*='Price']")
        if not link or not price:
            continue
        p = parse_price(price.text(strip=True))
        if p is None:
            continue
        href = link.attributes.get("href") or ""
        title = link.attributes.get("title") or link.text(separator=" ", strip=True)
        img = row.css_first("img")
        out.append(Listing(source=NAME, shop="Toppreise", title=title,
                           url=href if href.startswith("http") else BASE + href,
                           price=p, currency="CHF",
                           image_url=(img.attributes.get("src") or "") if img else ""))
    if out:
        return out
    return extract_cards(html, BASE, r"/preisvergleich/.+-p\d+", NAME, default_currency="CHF")


async def search(query: str, region: str = "CH") -> list[Listing]:
    html = await fetch(search_url(query))
    return parse_search(html)
