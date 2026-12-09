"""Sale watchers: scan shop sale pages, rate deals against the shopping list, alert on great ones."""
from __future__ import annotations

import asyncio
import logging

from sqlmodel import select

from . import ai, events, notify
from .config import get_setting
from .db import session_scope
from .models import Alert, Item, ItemStatus, SaleDeal, SaleWatch, utcnow
from urllib.parse import urlparse

from .sources.base import FetchError, host_of, tokens
from .sources.sales import MOVED, BROWSER_HINT, SaleItem, browser_available, fetch_html, find_sale_link, scan

log = logging.getLogger("shopper.sales")
_active: set[int] = set()
_lock = asyncio.Lock()
BATCH = 50


def open_items() -> list[Item]:
    with session_scope() as s:
        return list(s.exec(select(Item).where(Item.status.not_in([ItemStatus.BOUGHT, ItemStatus.ARCHIVED]))).all())


def keyword_score(items: list[Item], deal: SaleDeal) -> tuple[int, int | None, str]:
    """Fallback without AI: does the deal title contain (most of) an item name?"""
    title = set(tokens(f"{deal.brand} {deal.title}"))
    best = (0, None, "")
    for it in items:
        name = tokens(it.name)
        if not name:
            continue
        share = sum(1 for t in name if t in title or any(w.startswith(t[:5]) for w in title if len(t) > 4)) / len(name)
        if share >= 0.5 and share * 100 > best[0]:
            best = (int(50 + share * 40), it.id, f"matches “{it.name}” (keyword)")
    return best


async def rate(deal_ids: list[int]) -> None:
    """Score unscored deals (or deals whose discount grew by 10+ points since scoring)."""
    if not deal_ids:
        return
    items = open_items()
    interests = get_setting("sale_interests")
    with session_scope() as s:
        deals = [s.get(SaleDeal, i) for i in deal_ids]
    for start in range(0, len(deals), BATCH):
        batch = deals[start:start + BATCH]
        scored = await ai.score_deals(items, interests, batch)
        with session_scope() as s:
            if scored is None:
                for d in batch:
                    row = s.get(SaleDeal, d.id)
                    row.score, row.matched_item_id, row.reason = keyword_score(items, row)
                    row.reason = row.reason or "no keyword match (AI off)"
                    row.scored_discount = row.discount
                    s.add(row)
            else:
                valid_ids = {it.id for it in items}
                by_i = {r["i"]: r for r in scored}
                for i, d in enumerate(batch):
                    row = s.get(SaleDeal, d.id)
                    r = by_i.get(i, {"score": 0, "item_id": None, "reason": "not rated"})
                    row.score = r["score"]
                    row.matched_item_id = r["item_id"] if r["item_id"] in valid_ids else None
                    row.reason = r["reason"]
                    row.scored_discount = row.discount
                    s.add(row)
            s.commit()


async def check_watch(watch_id: int) -> dict:
    if watch_id in _active:
        return {"skipped": True}
    _active.add(watch_id)
    try:
        return await _check_watch(watch_id)
    finally:
        _active.discard(watch_id)


EMPTY = "No discounted products recognised on the page (JS-only, new layout, or nothing on sale right now)."


async def _homepage_sale_url(url: str, render_js: bool) -> str | None:
    """Sale page moved (404): look for the current one on the shop's homepage."""
    u = urlparse(url)
    first = next((x for x in u.path.split("/") if x), "")
    roots = [f"{u.scheme}://{u.netloc}/{first}/"] if len(first) == 2 else []  # language prefix like /de/
    roots.append(f"{u.scheme}://{u.netloc}/")
    for root in roots:
        try:
            html = await fetch_html(root, render_js)
        except Exception as e:  # noqa: BLE001
            log.debug("homepage %s: %s", root, e)
            continue
        found = find_sale_link(html, root)
        if found and found.rstrip("/") != url.rstrip("/"):
            return found
    return None


async def scan_watch(url: str, page_param: str, max_pages: int, render_js: bool) -> tuple[list[SaleItem], str, dict]:
    """Scan with self-healing: moved sale page -> find it on the homepage; blocked or empty -> real browser.
    Returns (items, error, changes to store on the watch, with a "note" for the user)."""
    changes: dict = {}
    notes: list[str] = []
    cur = get_setting("default_currency")

    async def attempt(u: str, js: bool) -> list[SaleItem]:
        return await scan(u, page_param=page_param, max_pages=max_pages, render_js=js, default_currency=cur)

    try:
        try:
            found = await attempt(url, render_js)
        except FetchError as e:
            if e.status not in (404, 410):
                raise
            new = await _homepage_sale_url(url, render_js)
            if not new:
                raise FetchError(f"{e} – the sale page moved and no sale/outlet link was found on the homepage. "
                                 "Edit the URL.", status=e.status) from e
            changes.update(url=new, page_param="page")
            page_param = "page"
            notes.append(f"Sale page moved, now using {new}")
            url = new
            found = await attempt(url, render_js)
        error = "" if found else EMPTY
    except (FetchError, RuntimeError) as e:
        found, error = [], str(e)
    except Exception as e:  # noqa: BLE001
        log.exception("sale scan failed for %s", url)
        found, error = [], f"{type(e).__name__}: {e}"

    blocked = error and (error == EMPTY or "refused" in error or "403" in error or "blocked" in error.lower()
                         or "bot" in error.lower())
    if blocked and not render_js:
        if browser_available():
            try:
                found = await attempt(url, True)
                if found:
                    changes["render_js"] = True
                    notes.append("plain requests were blocked or empty; switched to a real browser")
                    error = ""
                else:
                    error = EMPTY + " (also with a real browser)"
            except Exception as e:  # noqa: BLE001
                error = f"{error} | with a real browser: {e}"
        else:
            error += f" Install the browser add-on to retry like a real visitor: {BROWSER_HINT}"
    if notes:
        changes["note"] = "; ".join(notes)
    return found, error, changes


async def _check_watch(watch_id: int) -> dict:
    with session_scope() as s:
        w = s.get(SaleWatch, watch_id)
        if not w:
            return {}
        if w.url in MOVED:  # preset URL the shop has changed since
            w.url, w.page_param = MOVED[w.url]
            s.add(w)
            s.commit()
        url, page_param, max_pages, render_js = w.url, w.page_param, w.max_pages, w.render_js
    events.publish("sales", watch_id=watch_id, state="running")
    found, error, changes = await scan_watch(url, page_param, max_pages, render_js)
    note = changes.pop("note", "")
    if changes:
        with session_scope() as s:
            w = s.get(SaleWatch, watch_id)
            for k, v in changes.items():
                setattr(w, k, v)
            s.add(w)
            s.commit()
    if note:
        log.info("sale watch %s: %s", watch_id, note)
        error = f"ℹ️ {note}" + (f" | {error}" if error else "")

    to_rate: list[int] = []
    now = utcnow()
    with session_scope() as s:
        w = s.get(SaleWatch, watch_id)
        existing = {d.url: d for d in s.exec(select(SaleDeal).where(SaleDeal.watch_id == watch_id)).all()}
        seen = set()
        for it in found:
            url = it.url.rstrip("/")
            seen.add(url)
            d = existing.get(url) or SaleDeal(watch_id=watch_id, url=url, title=it.title)
            d.title, d.price, d.old_price, d.discount = it.title, it.price, it.old_price, it.discount
            d.brand = it.brand or d.brand
            d.currency = it.currency or d.currency
            d.image_url = it.image_url or d.image_url
            d.active, d.last_seen = True, now
            s.add(d)
            s.commit()
            s.refresh(d)
            # only spend AI tokens on deals that pass the discount bar
            if (d.discount or 0) >= w.min_discount and not d.dismissed and (
                    d.score is None or (d.discount or 0) >= (d.scored_discount or 0) + 10):
                to_rate.append(d.id)
        if found:  # a failed scan must not mark everything as gone
            for url, d in existing.items():
                if url not in seen and d.active:
                    d.active = False
                    s.add(d)
        w.last_checked, w.last_error, w.last_count = now, error, len(found)
        s.add(w)
        s.commit()

    await rate(to_rate)
    alerts = await _alert(watch_id)
    events.publish("sales", watch_id=watch_id, state="idle")
    return {"found": len(found), "rated": len(to_rate), "alerts": alerts, "error": error}


async def _alert(watch_id: int) -> int:
    threshold = int(get_setting("sale_relevance_threshold"))
    with session_scope() as s:
        w = s.get(SaleWatch, watch_id)
        deals = s.exec(select(SaleDeal).where(SaleDeal.watch_id == watch_id, SaleDeal.active == True,  # noqa: E712
                                              SaleDeal.dismissed == False,  # noqa: E712
                                              SaleDeal.discount >= w.min_discount)).all()
        hits = [d for d in deals if (d.score or 0) >= threshold
                and (d.notified_discount is None or (d.discount or 0) >= d.notified_discount + 10)]
        if not hits:
            return 0
        hits.sort(key=lambda d: (-(d.score or 0), -(d.discount or 0)))
        names = {it.id: it.name for it in s.exec(select(Item)).all()}
        lines = []
        for d in hits:
            match = f" → {names[d.matched_item_id]}" if d.matched_item_id in names else ""
            lines.append(f"−{d.discount:.0f}% {d.title}: {d.price:.2f} {d.currency} (statt {d.old_price or '?'}){match}")
            s.add(Alert(item_id=d.matched_item_id, kind="sale",
                        title=f"Sale −{d.discount:.0f}%: {d.title} for {d.price:.0f} {d.currency} at {w.name}",
                        message=d.reason, url=d.url))
            d.notified_discount = d.discount
            s.add(d)
        s.commit()
        shop = w.name
    events.publish("alert", title=f"{len(hits)} interesting sale deal(s) at {shop}", kind="sale")
    if notify.channels():
        body = "\n".join(lines[:12]) + (f"\n… and {len(lines) - 12} more" if len(lines) > 12 else "")
        url = hits[0].url if len(hits) == 1 else ""
        sent = await notify.send(f"🏷️ {len(hits)} sale deal(s) for you at {shop}", body, url)
        if sent:
            with session_scope() as s:
                for a in s.exec(select(Alert).where(Alert.kind == "sale", Alert.sent == False,  # noqa: E712
                                                    Alert.url.in_([d.url for d in hits]))).all():
                    a.sent = True
                    s.add(a)
                s.commit()
    return len(hits)


async def check_all_sales() -> None:
    if _lock.locked():
        return
    async with _lock:
        with session_scope() as s:
            ids = s.exec(select(SaleWatch.id).where(SaleWatch.enabled == True)).all()  # noqa: E712
        for wid in ids:
            try:
                await check_watch(wid)
            except Exception:  # noqa: BLE001
                log.exception("sale watch %s failed", wid)


async def rescore_all() -> int:
    """Re-rate all active deals, e.g. after the shopping list or interest profile changed."""
    with session_scope() as s:
        ids = [d.id for d in s.exec(select(SaleDeal).where(SaleDeal.active == True, SaleDeal.dismissed == False)).all()  # noqa: E712
               if (d.discount or 0) >= (s.get(SaleWatch, d.watch_id).min_discount)]
    await rate(ids)
    with session_scope() as s:
        wids = s.exec(select(SaleWatch.id)).all()
    for wid in wids:
        await _alert(wid)
    events.publish("sales", state="idle")
    return len(ids)


__all__ = ["check_watch", "check_all_sales", "rescore_all", "keyword_score", "host_of"]
