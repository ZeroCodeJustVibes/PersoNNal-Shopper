"""Price extraction from an arbitrary shop product page.

Strategy (most to least reliable):
 1. schema.org JSON-LD `Product` -> `offers` (Offer / AggregateOffer)
 2. Next.js / embedded JSON with `price` + `priceCurrency`
 3. meta tags: product:price:amount, og:price:amount, itemprop=price
Nearly every serious shop (Digitec, Galaxus, Brack, Interdiscount, MediaMarkt,
Amazon partially, Alternate, Mindfactory, ...) ships JSON-LD for SEO, so this
covers "check the price directly on the shop" without per-shop scrapers.
"""
from __future__ import annotations

import html as htmllib
import re
from typing import Any, Optional

from .base import Listing, detect_currency, fetch, host_of, json_ld_blocks, next_data, parse_price, walk

USED_MARKERS = ("UsedCondition", "RefurbishedCondition", "DamagedCondition")


def _types(node: dict) -> list[str]:
    t = node.get("@type")
    if isinstance(t, list):
        return [str(x) for x in t]
    return [str(t)] if t else []


def _first_str(v: Any) -> str:
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, dict):
        v = v.get("url") or v.get("contentUrl") or v.get("name") or ""
    return str(v or "")


def _offer_price(offer: dict) -> tuple[Optional[float], str, Optional[bool], str]:
    price = parse_price(offer.get("price") if offer.get("price") not in (None, "") else offer.get("lowPrice"))
    if price is None:
        spec = offer.get("priceSpecification")
        if isinstance(spec, list):
            spec = spec[0] if spec else None
        if isinstance(spec, dict):
            price = parse_price(spec.get("price"))
    cur = str(offer.get("priceCurrency") or "")
    avail = offer.get("availability")
    available = None
    if avail:
        a = str(avail)
        available = not any(x in a for x in ("OutOfStock", "SoldOut", "Discontinued"))
    cond = "used" if any(x in str(offer.get("itemCondition", "")) for x in USED_MARKERS) else "new"
    return price, cur, available, cond


def parse_product_page(html: str, url: str) -> Optional[Listing]:
    shop = host_of(url)
    # 1. JSON-LD
    for block in json_ld_blocks(html):
        for node in walk(block):
            if not isinstance(node, dict) or "Product" not in _types(node) and "ProductGroup" not in _types(node):
                continue
            offers = node.get("offers")
            if isinstance(offers, dict):
                offers = [offers]
            if not isinstance(offers, list):
                # ProductGroup -> hasVariant[].offers
                offers = []
                for v in node.get("hasVariant") or []:
                    if isinstance(v, dict) and isinstance(v.get("offers"), (dict, list)):
                        o = v["offers"]
                        offers.extend(o if isinstance(o, list) else [o])
            best: Optional[tuple] = None
            for off in offers:
                if not isinstance(off, dict):
                    continue
                inner = off.get("offers")  # AggregateOffer with nested offers
                cands = [off] + ([o for o in inner if isinstance(o, dict)] if isinstance(inner, list) else [])
                for o in cands:
                    p = _offer_price(o)
                    if p[0] is not None and (best is None or p[0] < best[0]):
                        best = p
            if best:
                price, cur, available, cond = best
                return Listing(
                    source="shop", shop=shop, url=url,
                    title=htmllib.unescape(str(node.get("name") or "")).strip() or _title(html),
                    price=price, currency=cur or detect_currency(html[:20000]),
                    available=available, condition=cond,
                    image_url=_first_str(node.get("image")),
                )
    # 2. embedded JSON (Next.js etc.)
    nd = next_data(html)
    if nd:
        for node in walk(nd):
            if isinstance(node, dict) and "price" in node and ("priceCurrency" in node or "currency" in node):
                p = parse_price(node.get("price") if not isinstance(node.get("price"), dict)
                                else node["price"].get("amount"))
                if p:
                    return Listing(source="shop", shop=shop, url=url, title=_title(html), price=p,
                                   currency=str(node.get("priceCurrency") or node.get("currency") or ""))
    # 3. meta tags
    meta_patterns = [
        r'<meta[^>]+(?:property|name)=["\'](?:product:price:amount|og:price:amount)["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:product:price:amount|og:price:amount)',
        r'itemprop=["\']price["\'][^>]+content=["\']([^"\']+)',
        r'content=["\']([^"\']+)["\'][^>]+itemprop=["\']price["\']',
    ]
    for pat in meta_patterns:
        m = re.search(pat, html, re.I)
        if m and parse_price(m.group(1)) is not None:
            cm = re.search(r'(?:product:price:currency|og:price:currency|itemprop=["\']priceCurrency)["\'][^>]+content=["\']([A-Z]{3})', html)
            return Listing(source="shop", shop=shop, url=url, title=_title(html),
                           price=parse_price(m.group(1)),
                           currency=cm.group(1) if cm else detect_currency(html[:20000]))
    return None


def _title(html: str) -> str:
    m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', html, re.I)
    if not m:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return htmllib.unescape(m.group(1)).strip() if m else ""


async def fetch_product(url: str) -> Optional[Listing]:
    html = await fetch(url)
    return parse_product_page(html, url)
