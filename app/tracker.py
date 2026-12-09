"""Background worker: re-checks prices of approved candidates, scans second-hand markets,
raises alerts and pushes notifications."""
from __future__ import annotations

import asyncio
import logging

from sqlmodel import select

from . import ai, events, notify
from . import search as websearch
from .config import get_setting
from .db import session_scope
from .models import Alert, Candidate, CandidateStatus, Item, ItemStatus, Offer, utcnow
from .research import comparison_listings
from .sources import USED_SOURCES, FetchError, refresh_offer, search_many
from .sources.base import relevance
from .store import evaluate_offer, thresholds, upsert_offer

log = logging.getLogger("shopper.tracker")
SEM = asyncio.Semaphore(3)
_lock = asyncio.Lock()
_active: set[int] = set()


async def _refresh(off_id: int, url: str):
    async with SEM:
        try:
            return off_id, await refresh_offer(url), None
        except FetchError as e:
            return off_id, None, e
        except Exception as e:  # noqa: BLE001
            return off_id, None, e


async def check_candidate(cand_id: int, search: bool = True) -> dict:
    """Refresh all offers of one candidate and look for new ones."""
    if cand_id in _active:
        return {"skipped": True}
    _active.add(cand_id)
    try:
        return await _check_candidate(cand_id, search)
    finally:
        _active.discard(cand_id)


async def _check_candidate(cand_id: int, search: bool) -> dict:
    summary = {"refreshed": 0, "new_offers": 0, "alerts": 0, "errors": []}
    with session_scope() as s:
        cand = s.get(Candidate, cand_id)
        if not cand:
            return summary
        item = s.get(Item, cand.item_id)
        offers = s.exec(select(Offer).where(Offer.candidate_id == cand_id, Offer.active == True)).all()  # noqa: E712

    # 1) refresh known offer pages. Used ads are refreshed too: sold ads disappear (404/410).
    results = await asyncio.gather(*(_refresh(o.id, o.url) for o in offers))
    alerts: list[Alert] = []
    with session_scope() as s:
        cand = s.get(Candidate, cand_id)
        for off_id, listing, err in results:
            off = s.get(Offer, off_id)
            if err is not None:
                status = getattr(err, "status", None)
                if status in (404, 410):
                    off.active = False
                    off.error = "listing gone (sold or removed)" if off.source in USED_SOURCES else "page gone (HTTP 404)"
                else:
                    off.error = str(err)[:300]
                off.last_checked = utcnow()
                s.add(off)
                s.commit()
                continue
            if listing is None:
                off.last_checked = utcnow()
                if not off.error:
                    off.error = "no structured price on page; using last known price"
                s.add(off)
                s.commit()
                continue
            listing.source, listing.url = off.source, off.url
            listing.condition = off.condition if listing.condition == "new" else listing.condition
            listing.shop = off.shop
            if not listing.currency:
                listing.currency = off.currency
            off, created, old_price, old_avail = upsert_offer(s, cand, listing)
            summary["refreshed"] += 1
            alerts += evaluate_offer(s, item, cand, off, created, old_price, old_avail)

    if search:
        # 2) comparison sites -> new shops
        comp, errs = await comparison_listings(cand.search_query or cand.title, item.region, cand.title)
        summary["errors"] += errs
        # 2b) search backend: look for new shops at most every `search_discovery_hours`
        if websearch.is_configured() and _discovery_due(cand):
            with session_scope() as s:
                known = set(s.exec(select(Offer.url).where(Offer.candidate_id == cand_id)).all())
            more, errs = await websearch.discover_offers(cand.title, cand.search_query, item.region, item.currency,
                                                         exclude=known)
            comp += more
            summary["errors"] += errs
            with session_scope() as s:
                c = s.get(Candidate, cand_id)
                c.last_discovery = utcnow()
                s.add(c)
                s.commit()
        # 3) second-hand marketplaces
        used_listings = []
        if item.allow_used:
            for r in await search_many("used", cand.search_query or cand.title, item.region):
                if r.error:
                    summary["errors"].append(f"{r.source}: {r.error}")
                used_listings += [l for l in r.listings if l.price is not None]
            used_listings = await _filter_used(cand, item, used_listings)
        with session_scope() as s:
            cand = s.get(Candidate, cand_id)
            for l in comp + used_listings:
                off, created, old_price, old_avail = upsert_offer(s, cand, l)
                if created and l.extra.get("error"):
                    off.error = l.extra["error"][:300]
                    s.add(off)
                summary["new_offers"] += int(created)
                alerts += evaluate_offer(s, item, cand, off, created, old_price, old_avail)

    summary["alerts"] = len(alerts)
    await _dispatch(alerts)
    events.publish("candidate", id=cand_id, item_id=item.id)
    return summary


def _discovery_due(cand: Candidate) -> bool:
    if cand.last_discovery is None:
        return True
    last = cand.last_discovery if cand.last_discovery.tzinfo else cand.last_discovery.replace(tzinfo=utcnow().tzinfo)
    return (utcnow() - last).total_seconds() >= float(get_setting("search_discovery_hours")) * 3600


async def _filter_used(cand: Candidate, item: Item, listings: list) -> list:
    """Drop accessories / wrong models. Cheap keyword pre-filter, then AI if configured."""
    q = cand.search_query or cand.title
    pre = [l for l in listings if max(relevance(q, l.title), relevance(cand.title, l.title)) >= 0.5]
    # implausibly cheap listings are usually accessories or "defekt" ads
    floor = (cand.est_price_low or item.price_min or 0) * 0.2
    pre = [l for l in pre if l.price is None or l.price >= floor]
    pre = [l for l in pre if not any(w in l.title.lower() for w in ("defekt", "suche ", "gesucht", "tausch"))]
    if not pre:
        return []
    with session_scope() as s:
        known = set(s.exec(select(Offer.url).where(Offer.candidate_id == cand.id)).all())
    fresh = [l for l in pre if l.url.rstrip("/") not in known]
    old = [l for l in pre if l.url.rstrip("/") in known]
    if fresh:
        idx = await ai.filter_listings(cand.title, fresh[:40])
        if idx is not None:
            fresh = [fresh[i] for i in idx]
    return old + fresh


async def _dispatch(alerts: list[Alert]) -> None:
    if not alerts or not notify.channels():
        return
    for a in alerts:
        sent = await notify.send(a.title, a.message, a.url)
        if sent:
            with session_scope() as s:
                row = s.get(Alert, a.id)
                row.sent = True
                s.add(row)
                s.commit()


async def check_item(item_id: int) -> dict:
    with session_scope() as s:
        ids = s.exec(select(Candidate.id).where(Candidate.item_id == item_id,
                                                Candidate.status == CandidateStatus.APPROVED)).all()
    total = {"candidates": len(ids), "refreshed": 0, "new_offers": 0, "alerts": 0, "errors": []}
    for cid in ids:
        r = await check_candidate(cid)
        for k in ("refreshed", "new_offers", "alerts"):
            total[k] += r.get(k, 0)
        total["errors"] += r.get("errors", [])
    with session_scope() as s:
        item = s.get(Item, item_id)
        if item:
            item.last_checked = utcnow()
            item.last_error = "\n".join(dict.fromkeys(total["errors"]))[:2000]
            s.add(item)
            s.commit()
    events.publish("item", id=item_id)
    return total


async def check_all() -> None:
    """Scheduled job: check every item in tracking state."""
    if _lock.locked():
        log.info("previous check still running, skipping")
        return
    async with _lock:
        with session_scope() as s:
            ids = s.exec(select(Item.id).where(Item.status == ItemStatus.TRACKING)).all()
        log.info("checking %d tracked items", len(ids))
        events.publish("worker", state="running", items=len(ids))
        for iid in ids:
            try:
                await check_item(iid)
            except Exception:  # noqa: BLE001
                log.exception("check failed for item %s", iid)
        events.publish("worker", state="idle")


async def advise_candidate(cand_id: int) -> dict:
    """Ask the AI for buy/wait advice based on observed prices; falls back to heuristics."""
    from .pricing import candidate_stats

    with session_scope() as s:
        cand = s.get(Candidate, cand_id)
        item = s.get(Item, cand.item_id)
        stats = candidate_stats(s, cand, item.currency)
        offers = s.exec(select(Offer).where(Offer.candidate_id == cand_id, Offer.active == True)).all()  # noqa: E712
    if ai.is_configured():
        res = await ai.advise(item, cand, {k: v for k, v in stats.items() if k != "history"} |
                              {"history_new_last_60": stats["history"]["new"][-60:]}, offers)
        verdict = str(res.get("verdict") or "watch")
        text = str(res.get("advice") or "")
        tp, utp = res.get("target_price"), res.get("used_target_price")
    else:
        h = stats["heuristic"]
        verdict, text, tp, utp = h["verdict"], h["reason"] + " (rule-based, no AI key)", None, None
    with session_scope() as s:
        cand = s.get(Candidate, cand_id)
        cand.advice, cand.advice_verdict, cand.advice_at = text, verdict, utcnow()
        try:
            if tp and not cand.target_price:
                cand.target_price = float(tp)
            if utp and not cand.used_target_price:
                cand.used_target_price = float(utp)
        except (TypeError, ValueError):
            pass
        s.add(cand)
        s.commit()
    events.publish("candidate", id=cand_id, item_id=item.id)
    return {"verdict": verdict, "advice": text}


__all__ = ["check_all", "check_item", "check_candidate", "advise_candidate", "thresholds"]
