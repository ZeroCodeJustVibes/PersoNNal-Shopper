"""FastAPI app: JSON API + static web UI + scheduler."""
from __future__ import annotations

import asyncio
import base64
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlmodel import Session, delete, select

from . import ai, chat, events, notify, research, sales, tracker
from . import search as websearch
from .config import EDITABLE_SETTINGS, env, get_setting
from .db import get_session, init_db, write_setting
from .models import (Alert, Candidate, CandidateStatus, ChatMessage, Item, ItemStatus, Offer, PricePoint, SaleDeal,
                     SaleWatch, utcnow)
from .links import primary_link
from .pricing import candidate_stats, effective_price
from .sources import FetchError, refresh_offer
from .sources.base import Listing, host_of
from .sources.sales import PRESETS
from .store import upsert_offer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shopper")

scheduler = AsyncIOScheduler()
_tasks: set[asyncio.Task] = set()
STATIC = Path(__file__).parent / "static"


_loop: Optional[asyncio.AbstractEventLoop] = None


def spawn(coro) -> None:
    """Run a coroutine in the background. Works from async endpoints and from sync
    endpoints (which FastAPI runs in a worker thread without an event loop)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if _loop is None:
            raise
        asyncio.run_coroutine_threadsafe(coro, _loop)
        return
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def schedule_worker() -> None:
    minutes = max(5, int(get_setting("check_interval_minutes")))
    scheduler.add_job(tracker.check_all, "interval", minutes=minutes, id="check_all",
                      replace_existing=True, max_instances=1, coalesce=True)
    log.info("price check every %d minutes", minutes)
    sale_minutes = max(15, int(get_setting("sale_check_interval_minutes")))
    scheduler.add_job(sales.check_all_sales, "interval", minutes=sale_minutes, id="check_sales",
                      replace_existing=True, max_instances=1, coalesce=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _loop
    _loop = asyncio.get_running_loop()
    init_db()
    scheduler.start()
    schedule_worker()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="PersoNNal Shopper", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if env.app_password and request.url.path != "/healthz":
        hdr = request.headers.get("authorization", "")
        ok = False
        if hdr.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(hdr[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, env.app_user) and secrets.compare_digest(pw, env.app_password)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return JSONResponse({"detail": "auth required"}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="shopper"'})
    return await call_next(request)


# ------------------------------------------------------------------ schemas

class ItemIn(BaseModel):
    name: str
    purpose: str = ""
    quality: str = ""
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    currency: Optional[str] = None
    region: Optional[str] = None
    allow_used: bool = False
    notes: str = ""
    research_now: bool = True


class ItemPatch(BaseModel):
    name: Optional[str] = None
    purpose: Optional[str] = None
    quality: Optional[str] = None
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    currency: Optional[str] = None
    region: Optional[str] = None
    allow_used: Optional[bool] = None
    notes: Optional[str] = None
    status: Optional[str] = None


class ResearchIn(BaseModel):
    feedback: str = ""


class ChatIn(BaseModel):
    message: str


class DeclineIn(BaseModel):
    reason: str = ""


class CandidatePatch(BaseModel):
    target_price: Optional[float] = None
    used_target_price: Optional[float] = None
    search_query: Optional[str] = None
    title: Optional[str] = None


class CandidateIn(BaseModel):
    title: str
    search_query: str = ""
    url: str = ""
    approve: bool = True


class OfferIn(BaseModel):
    url: str
    condition: str = "new"


class OfferPatch(BaseModel):
    active: Optional[bool] = None


# ------------------------------------------------------------------ helpers

def _get(s: Session, model, id_: int):
    obj = s.get(model, id_)
    if not obj:
        raise HTTPException(404, f"{model.__name__} not found")
    return obj


def _item_summary(s: Session, item: Item) -> dict:
    cands = s.exec(select(Candidate).where(Candidate.item_id == item.id)).all()
    best = None
    for c in cands:
        if c.status != CandidateStatus.APPROVED:
            continue
        st = candidate_stats(s, c, item.currency, days=30)
        for key in ("current_new", "current_used"):
            if st[key] is not None and (best is None or st[key] < best["price"]):
                best = {"price": st[key], "candidate": c.title, "condition": key.split("_")[1]}
    return {
        **item.model_dump(),
        "researching": research.is_running(item.id),
        "counts": {
            "pending": sum(c.status == CandidateStatus.PENDING for c in cands),
            "approved": sum(c.status == CandidateStatus.APPROVED for c in cands),
            "declined": sum(c.status == CandidateStatus.DECLINED for c in cands),
        },
        "best": best,
    }


def _candidate_detail(s: Session, c: Candidate, currency: str) -> dict:
    offers = s.exec(select(Offer).where(Offer.candidate_id == c.id)).all()
    st = candidate_stats(s, c, currency)
    rows = []
    for o in offers:
        rows.append({**o.model_dump(), "effective_price": effective_price(o, currency)})
    rows.sort(key=lambda r: (not r["active"], r["effective_price"] is None, r["effective_price"] or 0))
    item = s.get(Item, c.item_id)
    link = primary_link(offers, query=c.search_query or c.title, region=item.region if item else "CH",
                        currency=currency)
    return {**c.model_dump(), "offers": rows, "stats": st, "link": link}


# ------------------------------------------------------------------ items

@app.get("/api/items")
def list_items(s: Session = Depends(get_session)):
    items = s.exec(select(Item).order_by(Item.created_at.desc())).all()
    return [_item_summary(s, i) for i in items]


@app.post("/api/items")
def create_item(body: ItemIn, s: Session = Depends(get_session)):
    data = body.model_dump(exclude={"research_now"})
    data["currency"] = (body.currency or get_setting("default_currency")).upper()
    data["region"] = (body.region or get_setting("default_region")).upper()
    item = Item(**data)
    s.add(item)
    s.commit()
    s.refresh(item)
    if body.research_now:
        spawn(research.run_research(item.id))
    events.publish("item", id=item.id)
    return _item_summary(s, item)


@app.get("/api/items/{item_id}")
def get_item(item_id: int, s: Session = Depends(get_session)):
    item = _get(s, Item, item_id)
    cands = s.exec(select(Candidate).where(Candidate.item_id == item_id).order_by(Candidate.created_at)).all()
    return {**_item_summary(s, item), "candidates": [_candidate_detail(s, c, item.currency) for c in cands]}


@app.patch("/api/items/{item_id}")
def patch_item(item_id: int, body: ItemPatch, s: Session = Depends(get_session)):
    item = _get(s, Item, item_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(item, k, v.upper() if k in ("currency", "region") and v else v)
    item.updated_at = utcnow()
    s.add(item)
    s.commit()
    events.publish("item", id=item.id)
    return _item_summary(s, item)


@app.delete("/api/items/{item_id}")
def delete_item(item_id: int, s: Session = Depends(get_session)):
    item = _get(s, Item, item_id)
    cand_ids = s.exec(select(Candidate.id).where(Candidate.item_id == item_id)).all()
    if cand_ids:
        offer_ids = s.exec(select(Offer.id).where(Offer.candidate_id.in_(cand_ids))).all()
        if offer_ids:
            s.exec(delete(PricePoint).where(PricePoint.offer_id.in_(offer_ids)))
            s.exec(delete(Offer).where(Offer.id.in_(offer_ids)))
        s.exec(delete(Candidate).where(Candidate.id.in_(cand_ids)))
    s.exec(delete(Alert).where(Alert.item_id == item_id))
    s.exec(delete(ChatMessage).where(ChatMessage.item_id == item_id))
    s.delete(item)
    s.commit()
    events.publish("item", id=item_id, deleted=True)
    return {"ok": True}


@app.post("/api/items/{item_id}/research")
def start_research(item_id: int, body: ResearchIn, s: Session = Depends(get_session)):
    item = _get(s, Item, item_id)
    _start_research(s, item, body.feedback)
    return {"ok": True}


def _start_research(s: Session, item: Item, feedback: str) -> None:
    if research.is_running(item.id):
        raise HTTPException(409, "research already running")
    item.feedback = feedback.strip()
    s.add(item)
    s.commit()
    spawn(research.run_research(item.id))


# ------------------------------------------------------------------ review chat

@app.get("/api/items/{item_id}/chat")
def get_chat(item_id: int, s: Session = Depends(get_session)):
    _get(s, Item, item_id)
    return {"messages": [chat.as_dict(m) for m in chat.messages(s, item_id)], "pending": chat.is_pending(item_id),
            "ai": ai.is_configured()}


@app.post("/api/items/{item_id}/chat")
def post_chat(item_id: int, body: ChatIn, s: Session = Depends(get_session)):
    _get(s, Item, item_id)
    text = body.message.strip()
    if not text:
        raise HTTPException(400, "empty message")
    if not ai.is_configured():
        raise HTTPException(400, "AI is not configured (Settings)")
    if chat.is_pending(item_id):
        raise HTTPException(409, "the AI is still answering the previous message")
    m = chat.add(s, item_id, "user", text[:4000])
    events.publish("chat", item_id=item_id)
    spawn(chat.reply(item_id))
    return chat.as_dict(m)


@app.delete("/api/items/{item_id}/chat")
def clear_chat(item_id: int, s: Session = Depends(get_session)):
    _get(s, Item, item_id)
    s.exec(delete(ChatMessage).where(ChatMessage.item_id == item_id))
    s.commit()
    events.publish("chat", item_id=item_id)
    return {"ok": True}


@app.post("/api/items/{item_id}/chat/{mid}/actions/{idx}")
def apply_chat_action(item_id: int, mid: int, idx: int, s: Session = Depends(get_session)):
    item = _get(s, Item, item_id)
    msg = _get(s, ChatMessage, mid)
    acts = chat.as_dict(msg)["actions"]
    if msg.item_id != item_id or not 0 <= idx < len(acts):
        raise HTTPException(404, "action not found")
    a = acts[idx]
    if a.get("applied"):
        raise HTTPException(409, "already applied")
    if a["type"] == "refine":
        _start_research(s, item, a["feedback"])
    else:
        c = _get(s, Candidate, a["candidate_id"])
        if c.item_id != item_id:
            raise HTTPException(404, "candidate not found")
        if a["type"] == "approve":
            _set_status(s, c, CandidateStatus.APPROVED)
            spawn(tracker.check_candidate(c.id))
        elif a["type"] == "decline":
            _set_status(s, c, CandidateStatus.DECLINED, str(a.get("reason") or "").strip())
        elif a["type"] == "set_target":
            c.target_price = a["target_price"]
            s.add(c)
            s.commit()
            events.publish("candidate", id=c.id, item_id=item_id)
    done = chat.mark_applied(s, msg, idx)
    chat.add(s, item_id, "event", f"User applied: {a.get('label') or a['type']}.")
    events.publish("chat", item_id=item_id)
    return done


@app.post("/api/items/{item_id}/check")
async def check_item_now(item_id: int, s: Session = Depends(get_session)):
    _get(s, Item, item_id)
    spawn(tracker.check_item(item_id))
    return {"ok": True}


# ------------------------------------------------------------------ candidates

def _set_status(s: Session, c: Candidate, status: str, reason: str = "") -> None:
    c.status = status
    c.decline_reason = reason if status == CandidateStatus.DECLINED else ""
    s.add(c)
    item = s.get(Item, c.item_id)
    statuses = [x.status for x in s.exec(select(Candidate).where(Candidate.item_id == item.id)).all()]
    if item.status not in (ItemStatus.BOUGHT, ItemStatus.ARCHIVED, ItemStatus.RESEARCHING):
        if CandidateStatus.APPROVED in statuses:
            item.status = ItemStatus.TRACKING
        else:
            item.status = ItemStatus.REVIEW if statuses else ItemStatus.DRAFT
    s.add(item)
    s.commit()
    events.publish("item", id=item.id)


@app.post("/api/candidates/{cid}/approve")
def approve(cid: int, s: Session = Depends(get_session)):
    c = _get(s, Candidate, cid)
    _set_status(s, c, CandidateStatus.APPROVED)
    spawn(tracker.check_candidate(cid))  # immediate first check incl. second-hand markets
    return {"ok": True}


@app.post("/api/candidates/{cid}/decline")
def decline(cid: int, body: DeclineIn, s: Session = Depends(get_session)):
    c = _get(s, Candidate, cid)
    _set_status(s, c, CandidateStatus.DECLINED, body.reason.strip())
    return {"ok": True}


@app.post("/api/candidates/{cid}/reset")
def reset(cid: int, s: Session = Depends(get_session)):
    c = _get(s, Candidate, cid)
    _set_status(s, c, CandidateStatus.PENDING)
    return {"ok": True}


@app.patch("/api/candidates/{cid}")
def patch_candidate(cid: int, body: CandidatePatch, s: Session = Depends(get_session)):
    c = _get(s, Candidate, cid)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    s.add(c)
    s.commit()
    events.publish("candidate", id=cid, item_id=c.item_id)
    return {"ok": True}


@app.post("/api/items/{item_id}/candidates")
async def add_candidate(item_id: int, body: CandidateIn, s: Session = Depends(get_session)):
    """Manually add a product (optionally with a shop URL) without AI research."""
    item = _get(s, Item, item_id)
    c = Candidate(item_id=item_id, title=body.title, search_query=body.search_query or body.title,
                  reasoning="Added manually", status=CandidateStatus.PENDING)
    s.add(c)
    s.commit()
    s.refresh(c)
    if body.url:
        await _add_offer(s, c, body.url, "new", item.currency)
    if body.approve:
        _set_status(s, c, CandidateStatus.APPROVED)
        spawn(tracker.check_candidate(c.id))
    events.publish("item", id=item_id)
    return {"id": c.id}


@app.post("/api/candidates/{cid}/check")
def check_candidate_now(cid: int, s: Session = Depends(get_session)):
    _get(s, Candidate, cid)
    spawn(tracker.check_candidate(cid))
    return {"ok": True}


@app.post("/api/candidates/{cid}/advise")
async def advise(cid: int, s: Session = Depends(get_session)):
    _get(s, Candidate, cid)
    try:
        return await tracker.advise_candidate(cid)
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from e


# ------------------------------------------------------------------ offers

async def _add_offer(s: Session, c: Candidate, url: str, condition: str, currency: str) -> Offer:
    try:
        listing = await refresh_offer(url)
        err = "" if listing else "no structured price found on page"
    except FetchError as e:
        listing, err = None, str(e)
    if listing is None:
        listing = Listing(source="shop", shop=host_of(url), title=c.title, url=url, price=None, currency=currency)
    listing.condition = condition
    off, *_ = upsert_offer(s, c, listing)
    if err:
        off.error = err
        s.add(off)
        s.commit()
    return off


@app.post("/api/candidates/{cid}/offers")
async def add_offer(cid: int, body: OfferIn, s: Session = Depends(get_session)):
    c = _get(s, Candidate, cid)
    item = s.get(Item, c.item_id)
    off = await _add_offer(s, c, body.url.strip(), body.condition, item.currency)
    events.publish("candidate", id=cid, item_id=c.item_id)
    return off.model_dump()


@app.patch("/api/offers/{oid}")
def patch_offer(oid: int, body: OfferPatch, s: Session = Depends(get_session)):
    o = _get(s, Offer, oid)
    if body.active is not None:
        o.active = body.active
    s.add(o)
    s.commit()
    return {"ok": True}


@app.get("/api/offers/{oid}/history")
def offer_history(oid: int, s: Session = Depends(get_session)):
    _get(s, Offer, oid)
    pts = s.exec(select(PricePoint).where(PricePoint.offer_id == oid).order_by(PricePoint.ts)).all()
    return [{"ts": p.ts.isoformat(), "price": p.price} for p in pts]


# ------------------------------------------------------------------ alerts

@app.get("/api/alerts")
def list_alerts(limit: int = 100, s: Session = Depends(get_session)):
    rows = s.exec(select(Alert).order_by(Alert.created_at.desc()).limit(limit)).all()
    return [a.model_dump() for a in rows]


@app.post("/api/alerts/read")
def read_alerts(s: Session = Depends(get_session)):
    for a in s.exec(select(Alert).where(Alert.read == False)).all():  # noqa: E712
        a.read = True
        s.add(a)
    s.commit()
    return {"ok": True}


# ------------------------------------------------------------------ settings / status

@app.get("/api/settings")
def get_settings():
    out = {}
    for k, kind in EDITABLE_SETTINGS.items():
        v = get_setting(k)
        out[k] = {"kind": kind, "value": ("" if not v else "••••" + str(v)[-4:]) if kind == "secret" else v,
                  "set": bool(v)}
    return out


@app.put("/api/settings")
def put_settings(body: dict):
    changed = []
    for k, v in body.items():
        if k not in EDITABLE_SETTINGS:
            continue
        if EDITABLE_SETTINGS[k] == "secret" and isinstance(v, str) and v.startswith("••••"):
            continue  # masked value sent back unchanged
        write_setting(k, "" if v is None else str(v))
        changed.append(k)
    if {"check_interval_minutes", "sale_check_interval_minutes"} & set(changed):
        schedule_worker()
    return {"changed": changed}


@app.post("/api/settings/test-notify")
async def test_notify():
    if not notify.channels():
        raise HTTPException(400, "No notification channel configured")
    sent = await notify.send("PersoNNal Shopper test", "Notifications are working 🎉")
    return {"sent": sent}


@app.post("/api/settings/test-ai")
async def test_ai():
    """Tiny round trip to check the configured provider (and the Claude Code login)."""
    if not ai.is_configured():
        raise HTTPException(400, "AI provider not configured (no API key, or claude CLI not found)")
    try:
        reply = await ai.chat([{"role": "system", "content": "Answer with exactly one word."},
                               {"role": "user", "content": "Say OK."}], cheap=True, max_tokens=20)
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from e
    return {"provider": ai.provider(), "model": ai.model_label(), "reply": reply.strip()[:100]}


@app.post("/api/settings/test-search")
async def test_search():
    if not websearch.is_configured():
        raise HTTPException(400, "No search provider configured")
    results, errors = await websearch.search("Sony WH-1000XM5 kaufen", get_setting("default_region"), n=5)
    return {"providers": websearch.providers(), "results": len(results), "errors": errors,
            "sample": [{"title": r.title, "url": r.url, "provider": r.provider, "price": r.price} for r in results[:5]]}


@app.post("/api/worker/run")
def run_worker():
    spawn(tracker.check_all())
    return {"ok": True}


@app.get("/api/status")
def status(s: Session = Depends(get_session)):
    job = scheduler.get_job("check_all")
    return {
        "ai": ai.is_configured(),
        "model": ai.model_label(),
        "provider": ai.provider(),
        "search": websearch.providers(),
        "notify": notify.channels(),
        "next_check": job.next_run_time.isoformat() if job and job.next_run_time else None,
        "next_sale_check": (lambda j: j.next_run_time.isoformat() if j and j.next_run_time else None)(scheduler.get_job("check_sales")),
        "interval_minutes": get_setting("check_interval_minutes"),
        "unread_alerts": len(s.exec(select(Alert.id).where(Alert.read == False)).all()),  # noqa: E712
        "pending_reviews": len(s.exec(select(Candidate.id).where(Candidate.status == CandidateStatus.PENDING)).all()),
    }


@app.get("/api/events")
async def sse(request: Request):
    q = events.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})



# ------------------------------------------------------------------ sale watchers

class WatchIn(BaseModel):
    name: str
    url: str
    page_param: str = "page"
    max_pages: int = 3
    min_discount: float = 30.0
    render_js: bool = False
    enabled: bool = True


class WatchPatch(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    page_param: Optional[str] = None
    max_pages: Optional[int] = None
    min_discount: Optional[float] = None
    render_js: Optional[bool] = None
    enabled: Optional[bool] = None


class TrackDealIn(BaseModel):
    item_id: Optional[int] = None


@app.get("/api/sales/presets")
def sale_presets():
    return PRESETS


@app.get("/api/sales/watches")
def list_watches(s: Session = Depends(get_session)):
    out = []
    for w in s.exec(select(SaleWatch).order_by(SaleWatch.created_at)).all():
        deals = s.exec(select(SaleDeal).where(SaleDeal.watch_id == w.id, SaleDeal.active == True)).all()  # noqa: E712
        out.append({**w.model_dump(), "deals": len(deals),
                    "qualifying": sum((d.discount or 0) >= w.min_discount for d in deals)})
    return out


@app.post("/api/sales/watches")
def create_watch(body: WatchIn, s: Session = Depends(get_session)):
    w = SaleWatch(**body.model_dump())
    s.add(w)
    s.commit()
    s.refresh(w)
    spawn(sales.check_watch(w.id))
    return w.model_dump()


@app.patch("/api/sales/watches/{wid}")
def patch_watch(wid: int, body: WatchPatch, s: Session = Depends(get_session)):
    w = _get(s, SaleWatch, wid)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(w, k, v)
    s.add(w)
    s.commit()
    return w.model_dump()


@app.delete("/api/sales/watches/{wid}")
def delete_watch(wid: int, s: Session = Depends(get_session)):
    w = _get(s, SaleWatch, wid)
    s.exec(delete(SaleDeal).where(SaleDeal.watch_id == wid))
    s.delete(w)
    s.commit()
    return {"ok": True}


@app.post("/api/sales/watches/{wid}/check")
def check_watch_now(wid: int, s: Session = Depends(get_session)):
    _get(s, SaleWatch, wid)
    spawn(sales.check_watch(wid))
    return {"ok": True}


@app.post("/api/sales/check")
def check_all_watches():
    spawn(sales.check_all_sales())
    return {"ok": True}


@app.post("/api/sales/rescore")
def rescore_deals():
    spawn(sales.rescore_all())
    return {"ok": True}


@app.get("/api/sales/deals")
def list_deals(show: str = "relevant", s: Session = Depends(get_session)):
    """show = relevant (score >= threshold) | all (every deal above the watch's discount bar) | dismissed"""
    threshold = int(get_setting("sale_relevance_threshold"))
    watches = {w.id: w for w in s.exec(select(SaleWatch)).all()}
    names = {it.id: it.name for it in s.exec(select(Item)).all()}
    q = select(SaleDeal).where(SaleDeal.active == True)  # noqa: E712
    q = q.where(SaleDeal.dismissed == (show == "dismissed"))
    out = []
    for d in s.exec(q).all():
        w = watches.get(d.watch_id)
        if not w or (d.discount or 0) < w.min_discount:
            continue
        if show == "relevant" and (d.score or 0) < threshold:
            continue
        out.append({**d.model_dump(), "shop": w.name, "item_name": names.get(d.matched_item_id, "")})
    out.sort(key=lambda d: (-(d["score"] or 0), -(d["discount"] or 0)))
    return out[:500]


@app.post("/api/sales/deals/{did}/dismiss")
def dismiss_deal(did: int, s: Session = Depends(get_session)):
    d = _get(s, SaleDeal, did)
    d.dismissed = not d.dismissed
    s.add(d)
    s.commit()
    return {"dismissed": d.dismissed}


@app.post("/api/sales/deals/{did}/track")
def track_deal(did: int, body: TrackDealIn, s: Session = Depends(get_session)):
    """Put a deal on the shopping list: as approved candidate of an item (matched or chosen),
    or as a new item, and start price tracking."""
    d = _get(s, SaleDeal, did)
    item_id = body.item_id or d.matched_item_id
    item = s.get(Item, item_id) if item_id else None
    if item is None:
        item = Item(name=d.title, purpose=f"Sale find ({d.reason})" if d.reason else "Sale find",
                    price_max=d.price, currency=d.currency or get_setting("default_currency"),
                    region=get_setting("default_region"), status=ItemStatus.TRACKING)
        s.add(item)
        s.commit()
        s.refresh(item)
    c = Candidate(item_id=item.id, title=d.title, brand=d.brand, search_query=d.title,
                  reasoning=f"From sale page ({d.discount:.0f}% off). {d.reason}".strip(),
                  target_price=d.price, image_url=d.image_url, status=CandidateStatus.APPROVED)
    s.add(c)
    s.commit()
    s.refresh(c)
    upsert_offer(s, c, Listing(source="shop", shop=host_of(d.url), title=d.title, url=d.url, price=d.price,
                               currency=d.currency, image_url=d.image_url))
    if item.status not in (ItemStatus.BOUGHT, ItemStatus.ARCHIVED):
        item.status = ItemStatus.TRACKING
        s.add(item)
        s.commit()
    events.publish("item", id=item.id)
    return {"item_id": item.id, "candidate_id": c.id}


@app.get("/healthz")
def healthz():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


def run() -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host=env.host, port=env.port)
