"""Generic sale/outlet listing parser: finds products with a current AND an original price.

Shops differ wildly, so several strategies run and the best result wins:
 1. Embedded JSON (JSON-LD, __NEXT_DATA__, Nuxt, <script type="application/json">,
    data-* attributes holding JSON): any object with a name, a price and an
    old/original/strike-through price.
 2. HTML product tiles: a product link plus, nearby, a struck-through price
    (<del>/<s>, classes like old/strike/was/original/regular/uvp) and a current price,
    or two different prices, or a "-30%" badge.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser, LexborNode as Node

from .base import FetchError, detect_currency, fetch, json_ld_blocks, parse_price, walk

# Presets for shops the user asked for. URLs are editable in the UI in case a shop moves its sale page.
PRESETS = [
    {"name": "Bergzeit", "url": "https://www.bergzeit.ch/sale/", "page_param": "page"},
    {"name": "Bergfreunde", "url": "https://www.bergfreunde.ch/sale/", "page_param": "page"},
    {"name": "Transa", "url": "https://www.transa.ch/de/c/sale/", "page_param": "page"},
    # Bächli calls it "Outlet"; pages are zero-based (?Page=0, 1, ...)
    {"name": "Bächli Bergsport", "url": "https://www.baechli-bergsport.ch/de/outlet/filter?Page=0", "page_param": "Page:0"},
    {"name": "Bächli Preissenkung", "url": "https://www.baechli-bergsport.ch/de/preissenkung", "page_param": "page"},
]

# preset URLs that shops have moved; existing watches are updated automatically
MOVED = {
    "https://www.transa.ch/de/sale/": ("https://www.transa.ch/de/c/sale/", "page"),
    "https://www.baechli-bergsport.ch/de/sale": ("https://www.baechli-bergsport.ch/de/outlet/filter?Page=0", "Page:0"),
}

SALE_WORDS = {"sale": 5, "outlet": 5, "preissenkung": 4, "reduziert": 3, "soldes": 3, "angebote": 2,
              "aktion": 2, "aktionen": 2, "deals": 2, "prozente": 2, "promo": 1}


def find_sale_link(html: str, base_url: str) -> Optional[str]:
    """The shop's sale/outlet page, from the links on its homepage (same host only)."""
    host = urlparse(base_url).hostname
    best: tuple[float, str] | None = None
    for a in HTMLParser(html).css("a[href]"):
        href = urljoin(base_url, a.attributes.get("href") or "")
        u = urlparse(href)
        if u.hostname != host or u.scheme not in ("http", "https"):
            continue
        words = re.findall(r"[a-zäöü]+", f"{u.path} {a.text(strip=True)}".lower())
        score = max((SALE_WORDS.get(w, 0) for w in words), default=0)
        if not score:
            continue
        depth = len([x for x in u.path.split("/") if x])
        score -= 0.5 * depth + (2 if u.query else 0)   # the overview, not a sub-category or filter
        cand = urlunparse(u._replace(fragment=""))
        if best is None or score > best[0]:
            best = (score, cand)
    return best[1] if best else None


@dataclass
class SaleItem:
    title: str
    url: str
    price: Optional[float]
    old_price: Optional[float] = None
    discount: Optional[float] = None
    currency: str = ""
    brand: str = ""
    image_url: str = ""
    extra: dict = field(default_factory=dict)

    def finalize(self) -> "SaleItem":
        if self.price and self.old_price and self.old_price > self.price:
            self.discount = round((1 - self.price / self.old_price) * 100, 1)
        elif self.discount and self.price and not self.old_price and self.discount < 95:
            self.old_price = round(self.price / (1 - self.discount / 100), 2)
        if self.old_price is not None and self.price is not None and self.old_price <= self.price:
            self.old_price = None
            self.discount = None
        return self


# ------------------------------------------------------------------ helpers

def page_url(url: str, page: int, param: str) -> str:
    """URL of result page `page` (1-based). `param` may carry the shop's first page number: "Page:0"."""
    if page <= 1 or not param:
        return url
    name, _, first = param.partition(":")
    value = page - 1 + (int(first) if first.strip().isdigit() else 1)
    u = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(u.query) if k != name] + [(name, str(value))]
    return urlunparse(u._replace(query=urlencode(q)))


NAME_KEYS = ("name", "title", "productName", "product_name", "displayName")
PRICE_KEYS = ("salePrice", "sale_price", "currentPrice", "finalPrice", "specialPrice", "reducedPrice",
              "discountedPrice", "offerPrice", "priceSale", "price", "priceValue", "amount")
OLD_KEYS = ("oldPrice", "old_price", "originalPrice", "original_price", "listPrice", "list_price",
            "regularPrice", "regular_price", "strikePrice", "strikeThroughPrice", "strikethroughPrice",
            "crossedPrice", "wasPrice", "was_price", "rrp", "uvp", "msrp", "priceBefore", "previousPrice",
            "initialPrice", "compareAtPrice", "retailPrice", "basePrice", "recommendedRetailPrice", "fullPrice")
URL_KEYS = ("url", "link", "href", "productUrl", "product_url", "canonicalUrl", "path", "slug")
IMG_KEYS = ("image", "imageUrl", "image_url", "thumbnail", "img", "picture", "mainImage")
BRAND_KEYS = ("brand", "brandName", "manufacturer", "vendor")
NESTED_OLD_KEYS = OLD_KEYS + ("original", "old", "was", "regular", "before", "list", "strikethrough", "rrp")
DISCOUNT_KEYS = ("discount", "discountPercent", "discountPercentage", "savingsPercent", "reduction", "percentOff")


def _get(d: dict, keys: tuple) -> Any:
    lower = {k.lower(): k for k in d}
    for k in keys:
        if k.lower() in lower:
            v = d[lower[k.lower()]]
            if v not in (None, "", [], {}):
                return v
    return None


def _money(v: Any) -> Optional[float]:
    if isinstance(v, dict):
        if "centAmount" in v:
            try:
                return float(v["centAmount"]) / (10 ** int(v.get("fractionDigits", 2)))
            except (TypeError, ValueError):
                return None
        v = _get(v, ("value", "amount", "price", "formatted", "formattedValue", "gross", "raw"))
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, bool):
        return None
    return parse_price(v)


def _str(v: Any) -> str:
    if isinstance(v, dict):
        v = _get(v, ("name", "url", "src", "contentUrl", "title")) or ""
    if isinstance(v, list):
        v = v[0] if v else ""
        if isinstance(v, dict):
            v = _get(v, ("url", "src", "contentUrl")) or ""
    return htmllib.unescape(str(v or "")).strip()


# ------------------------------------------------------------------ strategy 1: JSON

def _json_blobs(html: str) -> list[Any]:
    blobs: list[Any] = list(json_ld_blocks(html))
    for m in re.finditer(r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            blobs.append(json.loads(m.group(1)))
        except ValueError:
            pass
    for m in re.finditer(r"""data-[\w-]*(?:product|item|tracking|gtm|analytics)[\w-]*=(["'])(\{.*?\})\1""", html, re.S | re.I):
        try:
            blobs.append(json.loads(htmllib.unescape(m.group(2))))
        except ValueError:
            pass
    return blobs


def _from_jsonld_product(node: dict, base: str) -> Optional[SaleItem]:
    """schema.org Product whose offer carries a StrikethroughPrice / ListPrice specification."""
    offers = node.get("offers")
    offers = offers if isinstance(offers, list) else [offers] if isinstance(offers, dict) else []
    for off in offers:
        if not isinstance(off, dict):
            continue
        price = _money(off.get("price") or off.get("lowPrice"))
        old = None
        specs = off.get("priceSpecification")
        for spec in specs if isinstance(specs, list) else [specs] if isinstance(specs, dict) else []:
            t = str(spec.get("priceType", ""))
            if "Strikethrough" in t or "ListPrice" in t or "MSRP" in t or "SRP" in t:
                old = _money(spec.get("price"))
            elif price is None:
                price = _money(spec.get("price"))
        if price is not None and old:
            return SaleItem(title=_str(node.get("name")), url=urljoin(base, _str(node.get("url") or off.get("url"))),
                            price=price, old_price=old, currency=str(off.get("priceCurrency") or ""),
                            brand=_str(node.get("brand")), image_url=_str(node.get("image")))
    return None


def parse_json(html: str, base: str) -> list[SaleItem]:
    out: list[SaleItem] = []
    blobs = _json_blobs(html)
    for blob in blobs:
        for node in walk(blob):
            if not isinstance(node, dict):
                continue
            t = node.get("@type")
            if t == "Product" or (isinstance(t, list) and "Product" in t):
                item = _from_jsonld_product(node, base)
                if item:
                    out.append(item)
                continue
            title = _get(node, NAME_KEYS)
            if not isinstance(title, str) or len(title) < 3:
                continue
            old = _money(_get(node, OLD_KEYS))
            price_v = _get(node, PRICE_KEYS)
            if isinstance(price_v, dict) and _get(price_v, NESTED_OLD_KEYS) is not None:  # {"price": {"current":.., "old":..}}
                old = old or _money(_get(price_v, NESTED_OLD_KEYS))
                price_v = _get(price_v, ("current", "sale", "final", "value", "amount", "price"))
            price = _money(price_v)
            disc = _money(_get(node, DISCOUNT_KEYS))
            if price is None or not (old or disc):
                continue
            url = _get(node, URL_KEYS)
            if not isinstance(url, str) or not url:
                continue
            out.append(SaleItem(title=htmllib.unescape(title).strip(), url=urljoin(base, url), price=price,
                                old_price=old, discount=disc if disc and disc < 100 else None,
                                currency=str(_get(node, ("currency", "priceCurrency", "currencyCode")) or ""),
                                brand=_str(_get(node, BRAND_KEYS)), image_url=_str(_get(node, IMG_KEYS))))
    return out


# ------------------------------------------------------------------ strategy 2: HTML tiles

PRICE_RX = re.compile(r"(?:CHF|EUR|€|Fr\.?|SFr\.?)\s*\d[\d'’.,\s]*(?:[.,]–|[.,]-|[.,]\d{2})?|\d[\d'’.,]*\s*(?:€|CHF|EUR)|\d[\d'’]*\.(?:–|-|\d{2})(?!\d)")
DISC_RX = re.compile(r"[-–−]\s?(\d{1,2})\s?%")
OLD_CLASS = re.compile(r"old|strike|was|origin|regular|uvp|rrp|before|cross|statt|list-?price|msrp|former|previous", re.I)
SALE_CLASS = re.compile(r"sale|special|reduc|current|final|new|discount|promo|now|actual", re.I)
SKIP_HREF = re.compile(r"^(#|javascript:|mailto:|tel:)|/(cart|warenkorb|login|account|konto|wishlist|merkzettel|help|hilfe|service|filiale|stores?)\b", re.I)


def _prices_in(text: str) -> list[float]:
    vals = []
    for m in PRICE_RX.finditer(text):
        p = parse_price(m.group(0))
        if p and p > 0:
            vals.append(p)
    return vals


def _tile_prices(tile: Node) -> tuple[Optional[float], Optional[float], Optional[float], str]:
    old_vals: list[float] = []
    cur_vals: list[float] = []
    for el in tile.css("del, s, strike, [class], [data-price-type]"):
        cls = (el.attributes.get("class") or "") + " " + (el.attributes.get("data-price-type") or "")
        txt = el.text(separator=" ", strip=True)
        if len(txt) > 60:
            continue
        nums = _prices_in(txt) or ([parse_price(txt)] if re.fullmatch(r"[\d'’.,\s–-]+", txt or "x") and parse_price(txt) else [])
        if not nums:
            continue
        if el.tag in ("del", "s", "strike") or OLD_CLASS.search(cls):
            old_vals += nums
        elif SALE_CLASS.search(cls) or "price" in cls.lower():
            cur_vals += nums
    text = tile.text(separator=" ", strip=True)
    all_vals = _prices_in(text)
    disc_m = DISC_RX.search(text)
    disc = float(disc_m.group(1)) if disc_m else None
    old = max(old_vals) if old_vals else None
    cur_candidates = [v for v in (cur_vals or all_vals) if old is None or v < old]
    cur = min(cur_candidates) if cur_candidates else None
    if old is None and len(set(all_vals)) >= 2:
        hi, lo = max(all_vals), min(all_vals)
        if lo >= hi * 0.15:  # avoid "ab 5.–" shipping notes etc.
            old, cur = hi, lo
    return cur, old, disc, detect_currency(text)


def _strip_query(u: str) -> str:
    return u.split("?")[0].split("#")[0].rstrip("/")


def _other_products(node: Node, base: str, url: str) -> bool:
    """True if `node` contains a link to a *different product* (title-like link text or image with alt).
    Short links (brand, colour swatches, wishlist) inside a tile don't count."""
    own = _strip_query(url)
    host = urlparse(base).hostname
    for x in node.css("a[href]"):
        href = urljoin(base, x.attributes.get("href") or "")
        if urlparse(href).hostname != host or _strip_query(href) == own or SKIP_HREF.search(urlparse(href).path):
            continue
        img = x.css_first("img[alt]")
        if len(x.text(strip=True)) >= 12 or (img is not None and len(img.attributes.get("alt") or "") >= 12):
            return True
    return False


def parse_tiles(html: str, base: str, max_depth: int = 7) -> list[SaleItem]:
    tree = HTMLParser(html)
    host = urlparse(base).hostname
    out: dict[str, SaleItem] = {}
    used_tiles: set[int] = set()
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or SKIP_HREF.search(href):
            continue
        url = urljoin(base, href.split("#")[0])
        if urlparse(url).hostname != host or url.rstrip("/") == base.rstrip("/") or url in out:
            continue
        node: Optional[Node] = a
        found = None
        for _ in range(max_depth):
            node = node.parent if node is not None else None
            if node is None or node.tag in ("body", "html", "main"):
                break
            txt = node.text(separator=" ", strip=True)
            if len(txt) > 600:  # climbed past the tile into a listing container
                break
            if _other_products(node, base, url):
                break  # this container already holds other products -> we left our own tile
            if len(_prices_in(txt)) >= 2 or (DISC_RX.search(txt) and _prices_in(txt)):
                found = node
                break
        if found is None or found.mem_id in used_tiles:
            continue
        cur, old, disc, currency = _tile_prices(found)
        if cur is None or (old is None and disc is None):
            continue
        title = (a.attributes.get("title") or a.text(separator=" ", strip=True) or "").strip()
        title = PRICE_RX.sub("", DISC_RX.sub("", title)).strip(" -–|")
        if len(title) < 4:
            h = found.css_first("h2, h3, h4, [class*=title], [class*=name], img[alt]")
            if h is not None:
                title = (h.attributes.get("alt") if h.tag == "img" else h.text(separator=" ", strip=True)) or ""
        if len(title) < 4:
            continue
        img = found.css_first("img")
        image = ""
        if img is not None:
            image = img.attributes.get("data-src") or img.attributes.get("src") or ""
            if image.startswith("data:"):
                image = (img.attributes.get("data-srcset") or img.attributes.get("srcset") or "").split(" ")[0]
        brand_el = found.css_first("[class*=brand], [class*=manufacturer]")
        used_tiles.add(found.mem_id)
        out[url] = SaleItem(title=title[:250], url=url, price=cur, old_price=old, discount=disc, currency=currency,
                            brand=brand_el.text(strip=True)[:60] if brand_el else "",
                            image_url=urljoin(base, image) if image else "")
    return list(out.values())


# ------------------------------------------------------------------ entry points

def parse_sale_page(html: str, base: str, default_currency: str = "") -> list[SaleItem]:
    """Run all strategies, keep the one that yields the most discounted products, dedup by URL."""
    results = []
    for fn in (parse_json, parse_tiles):
        try:
            items = [i.finalize() for i in fn(html, base)]
        except Exception:  # noqa: BLE001 - a parser bug must not hide the other strategy
            items = []
        items = [i for i in items if i.title and i.url and i.price and i.discount]
        results.append(items)
    best = max(results, key=len)
    # enrich from the other strategy (e.g. JSON has brand/images, HTML has the URL)
    other = {i.url: i for r in results if r is not best for i in r}
    dedup: dict[str, SaleItem] = {}
    for i in best:
        o = other.get(i.url)
        if o:
            i.brand = i.brand or o.brand
            i.image_url = i.image_url or o.image_url
        i.currency = i.currency or default_currency
        dedup.setdefault(i.url.rstrip("/"), i)
    return list(dedup.values())


BROWSER_HINT = "uv sync --extra js && uv run playwright install chromium"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")


def browser_available() -> bool:
    try:
        import playwright  # type: ignore  # noqa: F401
        return True
    except ImportError:
        return False


async def fetch_html(url: str, render_js: bool = False) -> str:
    if not render_js:
        return await fetch(url)
    try:
        from playwright.async_api import async_playwright  # type: ignore
    except ImportError as e:
        raise RuntimeError(f"JavaScript rendering needs Playwright: {BROWSER_HINT}") from e
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        try:
            page = await browser.new_page(locale="de-CH", user_agent=BROWSER_UA)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if resp is not None and resp.status in (404, 410):
                raise FetchError(f"{urlparse(url).hostname}: HTTP {resp.status}", status=resp.status)
            if resp is not None and resp.status in (401, 403, 429):
                await page.wait_for_timeout(6000)  # bot checks often resolve themselves in a real browser
                if any(x in (await page.content()).lower() for x in ("captcha", "challenge-platform", "access denied")):
                    raise FetchError(f"{urlparse(url).hostname} blocks automated browsers too (HTTP {resp.status})",
                                     blocked=True, status=resp.status)
            await page.wait_for_timeout(2500)
            for _ in range(4):  # trigger lazy loading
                await page.mouse.wheel(0, 4000)
                await page.wait_for_timeout(600)
            return await page.content()
        finally:
            await browser.close()


async def scan(url: str, *, page_param: str = "page", max_pages: int = 3, render_js: bool = False,
               default_currency: str = "") -> list[SaleItem]:
    seen: dict[str, SaleItem] = {}
    for n in range(1, max(1, max_pages) + 1):
        html = await fetch_html(page_url(url, n, page_param), render_js)
        items = parse_sale_page(html, url, default_currency)
        new = [i for i in items if i.url.rstrip("/") not in seen]
        for i in new:
            seen[i.url.rstrip("/")] = i
        if not new or not page_param:  # last page reached (or page param ignored by the shop)
            break
    return list(seen.values())
