"""ricardo.ch (Swiss marketplace, auctions + buy-now, mostly used).

Search: https://www.ricardo.ch/de/s/<query>
Ricardo is a Next.js app behind Cloudflare; from datacenter IPs it may answer
with a challenge page (reported as "blocked" in the UI). From a home connection
plain requests with browser TLS impersonation usually work.
"""
from __future__ import annotations

from urllib.parse import quote

from .base import Listing, fetch, next_data, parse_price, walk
from .cards import extract_cards

NAME = "ricardo"
BASE = "https://www.ricardo.ch"


def search_url(query: str) -> str:
    return f"{BASE}/de/s/{quote(query)}?sort=newest"


def parse_search(html: str) -> list[Listing]:
    out: list[Listing] = []
    data = next_data(html)
    seen: set[str] = set()
    if data is not None:
        for n in walk(data):
            if not (isinstance(n, dict) and n.get("title") and n.get("id")
                    and any(k in n for k in ("buyNowPrice", "bidPrice", "price"))):
                continue
            aid = str(n["id"])
            if aid in seen:
                continue
            seen.add(aid)
            buy_now = parse_price(n.get("buyNowPrice"))
            bid = parse_price(n.get("bidPrice"))
            price = buy_now if buy_now else (bid if bid is not None else parse_price(n.get("price")))
            cond = str(n.get("conditionKey") or n.get("condition") or "").lower()
            out.append(Listing(
                source=NAME, shop="ricardo.ch", title=str(n["title"]),
                url=f"{BASE}/de/a/{aid}", price=price, currency="CHF",
                condition="new" if cond in ("new", "neu") else "used",
                image_url=str(n.get("image") or n.get("imageUrl") or ""),
                extra={"auction": bool(bid and not buy_now), "bid": bid, "buy_now": buy_now,
                       "end_date": n.get("endDate")},
            ))
    if out:
        return out
    return extract_cards(html, BASE, r"/de/a/", NAME, condition="used", default_currency="CHF")


async def search(query: str, region: str = "CH") -> list[Listing]:
    return parse_search(await fetch(search_url(query)))
