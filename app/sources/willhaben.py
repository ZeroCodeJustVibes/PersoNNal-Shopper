"""willhaben.at (Austrian classifieds).

Next.js: __NEXT_DATA__ -> ...advertSummaryList.advertSummary[] with an
`attributes.attribute[]` list of {name, values[]} (HEADING, PRICE, SEO_URL, LOCATION...).
"""
from __future__ import annotations

from urllib.parse import quote_plus

from .base import Listing, fetch, next_data, parse_price, walk
from .cards import extract_cards

NAME = "willhaben"
BASE = "https://www.willhaben.at"


def search_url(query: str) -> str:
    return f"{BASE}/iad/kaufen-und-verkaufen/marktplatz?keyword={quote_plus(query)}&sort=1"


def parse_search(html: str) -> list[Listing]:
    out: list[Listing] = []
    data = next_data(html)
    if data is not None:
        for n in walk(data):
            if isinstance(n, dict) and isinstance(n.get("advertSummary"), list):
                for ad in n["advertSummary"]:
                    attrs = {}
                    for a in ((ad.get("attributes") or {}).get("attribute") or []):
                        if isinstance(a, dict) and a.get("values"):
                            attrs[a.get("name")] = a["values"][0]
                    seo = attrs.get("SEO_URL") or ""
                    out.append(Listing(
                        source=NAME, shop="willhaben.at",
                        title=str(attrs.get("HEADING") or ad.get("description") or ""),
                        url=f"{BASE}/iad/{seo.lstrip('/')}" if seo else f"{BASE}/iad/object?adId={ad.get('id')}",
                        price=parse_price(attrs.get("PRICE")), currency="EUR", condition="used",
                        location=str(attrs.get("LOCATION") or ""),
                        image_url=str(attrs.get("MMO") and f"https://cache.willhaben.at/mmo/{attrs['MMO']}" or ""),
                    ))
                break
    if out:
        return out
    return extract_cards(html, BASE, r"/iad/kaufen-und-verkaufen/d/", NAME, condition="used", default_currency="EUR")


async def search(query: str, region: str = "AT") -> list[Listing]:
    return parse_search(await fetch(search_url(query), lang="de-AT,de;q=0.9"))
