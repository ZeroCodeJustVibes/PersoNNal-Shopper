"""Geizhals (geizhals.de / .at / .eu) price comparison search.

Search: https://geizhals.<tld>/?fs=<query>
Product pages (…-a<id>.html) carry JSON-LD with an AggregateOffer (lowPrice),
so refreshing a Geizhals offer is handled by the generic extractor.
"""
from __future__ import annotations

from urllib.parse import quote_plus

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .base import Listing, detect_currency, fetch, json_ld_blocks, parse_price, walk
from .cards import extract_cards

TLD = {"DE": "de", "AT": "at", "CH": "eu", "EU": "eu"}
NAME = "geizhals"


def search_url(query: str, region: str = "DE") -> str:
    return f"https://geizhals.{TLD.get(region, 'de')}/?fs={quote_plus(query)}"


def parse_search(html: str, base: str) -> list[Listing]:
    out: list[Listing] = []
    tree = HTMLParser(html)
    # current layout (2024+): .productlist__product, older: .listview__item / .galleryview__item
    for row in tree.css(".productlist__product, .listview__item, .galleryview__item, article[data-id]"):
        link = row.css_first("a.productlist__link, a.listview__name-link, a.galleryview__name-link, h3 a, a[href*='-a']")
        price = row.css_first(".productlist__price .price, .listview__price .price, .galleryview__price .price, .price, .gh_price")
        if not link or not price:
            continue
        href = link.attributes.get("href") or ""
        url = href if href.startswith("http") else base.rstrip("/") + "/" + href.lstrip("/")
        img = row.css_first("img")
        ptxt = price.text(strip=True)
        out.append(Listing(
            source=NAME, shop="Geizhals", title=link.text(separator=" ", strip=True), url=url.split("?")[0],
            price=parse_price(ptxt), currency=detect_currency(ptxt, "EUR"),
            image_url=(img.attributes.get("src") or img.attributes.get("data-src") or "") if img else "",
        ))
    if out:
        return out
    # JSON-LD ItemList fallback
    for block in json_ld_blocks(html):
        for node in walk(block):
            if isinstance(node, dict) and node.get("@type") == "Product" and node.get("url"):
                off = node.get("offers") or {}
                if isinstance(off, list):
                    off = off[0] if off else {}
                p = parse_price(off.get("lowPrice") or off.get("price"))
                out.append(Listing(source=NAME, shop="Geizhals", title=str(node.get("name", "")),
                                   url=str(node["url"]), price=p, currency=str(off.get("priceCurrency") or "EUR")))
    if out:
        return out
    return extract_cards(html, base, r"-a\d+\.html", NAME, default_currency="EUR")


async def search(query: str, region: str = "DE") -> list[Listing]:
    url = search_url(query, region)
    html = await fetch(url, lang="de-DE,de;q=0.9,en;q=0.7")
    base = url.split("/?")[0]
    return parse_search(html, base)
