"""eBay search (ebay.de by default; ebay.at for AT).

Search: https://www.ebay.<tld>/sch/i.html?_nkw=<q>&LH_BIN=1[&LH_ItemCondition=3000]
Result items are `li.s-item` (classic) or `li.s-card` (2025 layout).
"""
from __future__ import annotations

from urllib.parse import quote_plus

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .base import Listing, detect_currency, fetch, parse_price
from .cards import extract_cards

NAME = "ebay"
TLD = {"DE": "de", "AT": "at", "CH": "de"}


def search_url(query: str, region: str = "DE", used: bool = True) -> str:
    u = f"https://www.ebay.{TLD.get(region, 'de')}/sch/i.html?_nkw={quote_plus(query)}&LH_BIN=1&_sop=10"
    if used:
        u += "&LH_ItemCondition=3000"
    if region == "CH":
        u += "&LH_PrefLoc=3"  # worldwide incl. shipping to CH
    return u


def parse_search(html: str, base: str = "https://www.ebay.de", used: bool = True) -> list[Listing]:
    out: list[Listing] = []
    tree = HTMLParser(html)
    for row in tree.css("li.s-item, li.s-card"):
        link = row.css_first("a.s-item__link, a.su-link, a[href*='/itm/']")
        title = row.css_first(".s-item__title, .s-card__title, [role=heading]")
        price = row.css_first(".s-item__price, .s-card__price")
        if not link or not title or not price:
            continue
        t = title.text(separator=" ", strip=True).replace("Neues Angebot", "").strip()
        if not t or t.lower().startswith("shop on ebay"):
            continue
        ptxt = price.text(strip=True)
        img = row.css_first("img")
        out.append(Listing(
            source=NAME, shop="eBay", title=t, url=(link.attributes.get("href") or "").split("?")[0],
            price=parse_price(ptxt), currency=detect_currency(ptxt, "EUR"),
            condition="used" if used else "new",
            image_url=(img.attributes.get("src") or img.attributes.get("data-src") or "") if img else "",
        ))
    if out:
        return out
    return extract_cards(html, base, r"/itm/\d+", NAME, condition="used" if used else "new", default_currency="EUR")


async def search(query: str, region: str = "DE", used: bool = True) -> list[Listing]:
    url = search_url(query, region, used)
    return parse_search(await fetch(url, lang="de-DE,de;q=0.9"), url.split("/sch/")[0], used)
