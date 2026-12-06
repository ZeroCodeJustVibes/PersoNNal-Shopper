"""Research phase: AI proposes candidates, sources verify them with real prices."""
from __future__ import annotations

import asyncio
import logging

from sqlmodel import Session, delete, select

from . import ai, events
from .db import session_scope
from .models import Candidate, CandidateStatus, Item, ItemStatus, Offer, PricePoint, utcnow
from .sources import FetchError, Listing, refresh_offer, search_many
from .sources.base import host_of, relevance
from .store import upsert_offer

log = logging.getLogger("shopper.research")

_running: set[int] = set()
SEM = asyncio.Semaphore(4)


def is_running(item_id: int) -> bool:
    return item_id in _running


def _num(v):
    try:
        return float(v) if v not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return None


def _join(v) -> str:
    if isinstance(v, list):
        return "\n".join(str(x) for x in v)
    return str(v or "")


async def _verify(url: str, fallback: Listing) -> Listing:
    """Fetch the shop page to confirm the AI-provided price. Keeps the AI price on failure."""
    async with SEM:
        try:
            got = await refresh_offer(url)
        except FetchError as e:
            fallback.extra["error"] = str(e)
            return fallback
        except Exception as e:  # noqa: BLE001
            fallback.extra["error"] = f"{type(e).__name__}: {e}"
            return fallback
    if got is None:
        fallback.extra["error"] = "no structured price found on page (AI estimate shown)"
        return fallback
    got.shop = fallback.shop or got.shop
    got.title = got.title or fallback.title
    if not got.currency:
        got.currency = fallback.currency
    return got


async def comparison_listings(query: str, region: str, title: str, min_score: float = 0.6,
                              per_source: int = 4) -> tuple[list[Listing], list[str]]:
    results = await search_many("comparison", query, region)
    out, errors = [], []
    for r in results:
        if r.error:
            errors.append(f"{r.source}: {r.error}")
        scored = sorted(((max(relevance(query, l.title), relevance(title, l.title)), l)
                         for l in r.listings if l.price), key=lambda x: -x[0])
        out += [l for sc, l in scored if sc >= min_score][:per_source]
    return out, errors


def _clear_pending(s: Session, item_id: int) -> None:
    pend = s.exec(select(Candidate.id).where(Candidate.item_id == item_id,
                                             Candidate.status == CandidateStatus.PENDING)).all()
    if not pend:
        return
    offer_ids = s.exec(select(Offer.id).where(Offer.candidate_id.in_(pend))).all()
    if offer_ids:
        s.exec(delete(PricePoint).where(PricePoint.offer_id.in_(offer_ids)))
        s.exec(delete(Offer).where(Offer.id.in_(offer_ids)))
    s.exec(delete(Candidate).where(Candidate.id.in_(pend)))
    s.commit()


async def run_research(item_id: int) -> None:
    if item_id in _running:
        return
    _running.add(item_id)
    try:
        await _run(item_id)
    except Exception as e:  # noqa: BLE001
        log.exception("research failed for item %s", item_id)
        with session_scope() as s:
            item = s.get(Item, item_id)
            if item:
                item.last_error = f"{type(e).__name__}: {e}"
                item.status = ItemStatus.REVIEW if _has_candidates(s, item_id) else ItemStatus.DRAFT
                s.add(item)
                s.commit()
        events.publish("item", id=item_id)
    finally:
        _running.discard(item_id)


def _has_candidates(s: Session, item_id: int) -> bool:
    return s.exec(select(Candidate.id).where(Candidate.item_id == item_id)).first() is not None


async def _run(item_id: int) -> None:
    with session_scope() as s:
        item = s.get(Item, item_id)
        if not item:
            return
        item.status = ItemStatus.RESEARCHING
        item.last_error = ""
        s.add(item)
        s.commit()
        cands = s.exec(select(Candidate).where(Candidate.item_id == item_id)).all()
        declined = [c for c in cands if c.status == CandidateStatus.DECLINED]
        approved = [c for c in cands if c.status == CandidateStatus.APPROVED]
    events.publish("item", id=item_id, status="researching")

    notes: list[str] = []
    if ai.is_configured():
        data = await ai.research(item, declined, approved)
    else:
        # Works without AI: one candidate from the item name, prices from comparison sites.
        notes.append("No AI key configured: searched comparison sites for the item name only.")
        data = {"summary": "", "candidates": [{"title": item.name, "search_query": item.name,
                                               "reasoning": "Direct search (AI disabled)", "offers": []}]}

    with session_scope() as s:
        _clear_pending(s, item_id)
        item = s.get(Item, item_id)
        item.research_summary = str(data.get("summary") or "")
        s.add(item)
        s.commit()

    known = {c.title.lower() for c in declined + approved}
    for raw in data["candidates"][:8]:
        if not isinstance(raw, dict) or not raw.get("title"):
            continue
        if str(raw["title"]).lower() in known:
            continue
        with session_scope() as s:
            cand = Candidate(
                item_id=item_id, title=str(raw["title"])[:200], brand=str(raw.get("brand") or ""),
                model=str(raw.get("model") or ""), reasoning=_join(raw.get("reasoning")),
                pros=_join(raw.get("pros")), cons=_join(raw.get("cons")),
                search_query=str(raw.get("search_query") or raw["title"])[:200],
                est_price_low=_num(raw.get("est_price_low")), est_price_high=_num(raw.get("est_price_high")),
                target_price=_num(raw.get("target_price")),
            )
            s.add(cand)
            s.commit()
            s.refresh(cand)
        events.publish("item", id=item_id)

        # 1) verify the shop links the AI found
        ai_offers = []
        for o in (raw.get("offers") or [])[:5]:
            if isinstance(o, dict) and str(o.get("url", "")).startswith("http"):
                ai_offers.append(Listing(source="shop", shop=str(o.get("shop") or host_of(o["url"])),
                                         title=cand.title, url=str(o["url"]), price=_num(o.get("price")),
                                         currency=str(o.get("currency") or item.currency),
                                         condition="used" if o.get("condition") == "used" else "new"))
        verified = await asyncio.gather(*(_verify(l.url, l) for l in ai_offers))
        # 2) price comparison sites
        comp, errs = await comparison_listings(cand.search_query, item.region, cand.title)
        notes += errs
        with session_scope() as s:
            cand = s.get(Candidate, cand.id)
            for l in list(verified) + comp:
                off, *_ = upsert_offer(s, cand, l)
                if l.extra.get("error"):
                    off.error = l.extra["error"][:300]
                    s.add(off)
                if not cand.image_url and l.image_url:
                    cand.image_url = l.image_url
            s.add(cand)
            s.commit()
        events.publish("item", id=item_id)

    with session_scope() as s:
        item = s.get(Item, item_id)
        has_approved = s.exec(select(Candidate.id).where(Candidate.item_id == item_id,
                                                         Candidate.status == CandidateStatus.APPROVED)).first()
        has_pending = s.exec(select(Candidate.id).where(Candidate.item_id == item_id,
                                                        Candidate.status == CandidateStatus.PENDING)).first()
        item.status = ItemStatus.REVIEW if has_pending or not has_approved else ItemStatus.TRACKING
        # keep only distinct notes, they are shown in the UI
        uniq = list(dict.fromkeys(notes))
        item.last_error = "\n".join(uniq)[:2000]
        item.updated_at = utcnow()
        s.add(item)
        s.commit()
    events.publish("item", id=item_id, status="review")
