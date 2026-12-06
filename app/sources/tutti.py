"""tutti.ch (Swiss classifieds, used items).

Tutti is a Next.js app; search results are server-rendered into the
`__NEXT_DATA__` JSON island as `...listings.edges[].node`. Approach learned from
sinhos/RicardoScraperBot (reimplemented here, no code copied).
"""
from __future__ import annotations

from urllib.parse import quote

from .base import Listing, fetch, next_data, parse_price, walk
from .cards import extract_cards

NAME = "tutti"
BASE = "https://www.tutti.ch"


def search_url(query: str) -> str:
    return f"{BASE}/de/q/suche?query={quote(query)}&sorting=newest"


def _image(node: dict) -> str:
    for key in ("thumbnail", "images"):
        v = node.get(key)
        if isinstance(v, list):
            v = v[0] if v else None
        if isinstance(v, dict):
            for r in ("normalRendition", "retinaRendition"):
                if isinstance(v.get(r), dict) and v[r].get("src"):
                    return str(v[r]["src"])
            if v.get("src"):
                return str(v["src"])
        if isinstance(v, str):
            return v
    return ""


def parse_search(html: str) -> list[Listing]:
    data = next_data(html)
    nodes: list[dict] = []
    if data is not None:
        for cur in walk(data):
            if isinstance(cur, dict) and isinstance(cur.get("listings"), dict) and isinstance(cur["listings"].get("edges"), list):
                nodes = [e["node"] for e in cur["listings"]["edges"] if isinstance(e, dict) and isinstance(e.get("node"), dict)]
                if nodes:
                    break
    out: list[Listing] = []
    for n in nodes:
        lid = n.get("listingID") or n.get("id")
        if not lid:
            continue
        slug = (n.get("seoInformation") or {}).get("deSlug") or ""
        pc = n.get("postcodeInformation") or {}
        out.append(Listing(
            source=NAME, shop="tutti.ch", title=str(n.get("title") or ""),
            url=f"{BASE}/de/vi/{slug}/{lid}" if slug else f"{BASE}/de/vi/{lid}",
            price=parse_price(n.get("formattedPrice") or n.get("price")), currency="CHF", condition="used",
            image_url=_image(n),
            location=" ".join(str(x) for x in (pc.get("postcode"), pc.get("locationName")) if x),
            extra={"description": (n.get("body") or "")[:500], "posted": n.get("timestamp")},
        ))
    if out:
        return out
    return extract_cards(html, BASE, r"/de/vi/", NAME, condition="used", default_currency="CHF")


async def search(query: str, region: str = "CH") -> list[Listing]:
    return parse_search(await fetch(search_url(query)))
