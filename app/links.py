"""Every candidate always gets a ready-to-click product link.

Ranking (best first):
  1. "verified"   – shop/comparison page where the current price was read successfully (cheapest wins)
  2. "comparison" – Toppreise/Geizhals product page (price list of all shops)
  3. "unverified" – shop product page the AI found, page could not be checked (blocked), but not dead
  4. "search"     – price-comparison search for the product (always works)
New-condition offers are preferred over used ones within each rank.
"""
from __future__ import annotations

from typing import Iterable, Optional
from urllib.parse import quote_plus

from .pricing import effective_price

COMPARISON_SOURCES = {"geizhals", "toppreise"}
DEAD_MARKERS = ("listing gone", "page gone", "HTTP 404", "HTTP 410")


def search_link(query: str, region: str) -> tuple[str, str]:
    q = quote_plus(query)
    if (region or "").upper() == "CH":
        return f"https://www.toppreise.ch/produktsuche?q={q}", "Toppreise"
    tld = "at" if (region or "").upper() == "AT" else "de"
    return f"https://geizhals.{tld}/?fs={q}", "Geizhals"


def is_dead(offer) -> bool:
    return any(m in (offer.error or "") for m in DEAD_MARKERS)


def primary_link(offers: Iterable, *, query: str, region: str, currency: str) -> dict:
    usable = [o for o in offers if o.active and o.url and not is_dead(o)]

    def best(cands: list) -> Optional[object]:
        if not cands:
            return None
        new = [o for o in cands if o.condition != "used"] or cands
        return min(new, key=lambda o: (effective_price(o, currency) is None, effective_price(o, currency) or 0))

    verified = [o for o in usable if o.price is not None and not o.error]
    comparison = [o for o in usable if o.source in COMPARISON_SOURCES]
    unverified = [o for o in usable if o.source not in COMPARISON_SOURCES]
    for kind, group in (("verified", verified), ("comparison", comparison), ("unverified", unverified)):
        o = best(group)
        if o is not None:
            p = effective_price(o, currency)
            label = o.shop or o.source
            if p is not None:
                label += f" · {p:,.2f} {currency}".replace(",", "'")
            return {"url": o.url, "kind": kind, "label": label, "offer_id": o.id}
    url, site = search_link(query, region)
    return {"url": url, "kind": "search", "label": f"Search on {site}", "offer_id": None}


def has_usable_link(offers: Iterable) -> bool:
    return any(o.active and o.url and not is_dead(o) for o in offers)
