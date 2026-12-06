"""DB helpers shared by research and the tracker: offers, price points, alerts."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select

from . import events
from .config import get_setting
from .models import Alert, Candidate, Item, Offer, PricePoint, utcnow
from .pricing import convert
from .sources.base import Listing, host_of

log = logging.getLogger("shopper.store")


def normalize_url(url: str) -> str:
    return url.split("#")[0].rstrip("/")


def upsert_offer(s: Session, cand: Candidate, l: Listing) -> tuple[Offer, bool, Optional[float], Optional[bool]]:
    """Insert or update an offer from a listing. Returns (offer, created, old_price, old_available)."""
    url = normalize_url(l.url)
    off = s.exec(select(Offer).where(Offer.candidate_id == cand.id, Offer.url == url)).first()
    created = off is None
    old_price = off.price if off else None
    old_avail = off.available if off else None
    if off is None:
        off = Offer(candidate_id=cand.id, source=l.source, url=url)
    off.shop = l.shop or off.shop or host_of(url)
    off.title = l.title or off.title
    off.condition = l.condition or off.condition
    if l.price is not None:
        off.price = l.price
    off.currency = l.currency or off.currency
    if l.shipping is not None:
        off.shipping = l.shipping
    if l.available is not None:
        off.available = l.available
    off.image_url = l.image_url or off.image_url
    off.location = l.location or off.location
    off.last_checked = utcnow()
    off.error = ""
    s.add(off)
    s.commit()
    s.refresh(off)
    if off.price is not None:
        record_price(s, off)
    return off, created, old_price, old_avail


def record_price(s: Session, off: Offer) -> None:
    """Store a price point when the price changed or the last point is older than 12h."""
    last = s.exec(select(PricePoint).where(PricePoint.offer_id == off.id).order_by(PricePoint.ts.desc())).first()
    if last and last.price == off.price and utcnow() - last.ts < timedelta(hours=12):
        return
    s.add(PricePoint(offer_id=off.id, price=off.price))
    s.commit()


def thresholds(item: Item, cand: Candidate) -> tuple[Optional[float], Optional[float]]:
    """(new target, used target) in the item's currency."""
    new_t = cand.target_price or item.price_max
    used_t = cand.used_target_price or (round(new_t * 0.75, 2) if new_t else None)
    return new_t, used_t


def create_alert(s: Session, item: Item, cand: Candidate, off: Optional[Offer], kind: str, title: str,
                 message: str = "") -> Optional[Alert]:
    # de-duplicate: same offer + kind + title within 24h
    since = utcnow() - timedelta(hours=24)
    q = select(Alert).where(Alert.kind == kind, Alert.title == title, Alert.created_at >= since)
    if off is not None:
        q = q.where(Alert.offer_id == off.id)
    if s.exec(q).first():
        return None
    a = Alert(item_id=item.id, candidate_id=cand.id, offer_id=off.id if off else None, kind=kind,
              title=title, message=message, url=off.url if off else "")
    s.add(a)
    s.commit()
    s.refresh(a)
    events.publish("alert", id=a.id, title=a.title, kind=a.kind)
    return a


def evaluate_offer(s: Session, item: Item, cand: Candidate, off: Offer, created: bool,
                   old_price: Optional[float], old_avail: Optional[bool]) -> list[Alert]:
    """Apply alert rules to a freshly updated offer."""
    out: list[Alert] = []
    if off.price is None or off.price <= 0:
        return out
    price = convert(off.price, off.currency, item.currency)
    old = convert(old_price, off.currency, item.currency)
    new_t, used_t = thresholds(item, cand)
    cur = item.currency
    where = off.shop or off.source
    if off.condition == "used":
        if created and used_t and price <= used_t:
            a = create_alert(s, item, cand, off, "new_used",
                             f"Used: {cand.title} for {price:.0f} {cur} on {where}",
                             f"{off.title}\nYour used target: {used_t:.0f} {cur}. {off.location}".strip())
            if a:
                out.append(a)
        elif not created and old and price < old and used_t and price <= used_t:
            a = create_alert(s, item, cand, off, "price_drop",
                             f"Used price drop: {cand.title} {old:.0f} → {price:.0f} {cur} ({where})")
            if a:
                out.append(a)
        return out
    if new_t and price <= new_t and (old is None or old > new_t or created):
        a = create_alert(s, item, cand, off, "target_hit",
                         f"Target reached: {cand.title} for {price:.0f} {cur} at {where}",
                         f"Target {new_t:.0f} {cur}" + (f", was {old:.0f}" if old else ""))
        if a:
            out.append(a)
    elif old and price < old:
        pct = (old - price) / old * 100
        if pct >= float(get_setting("price_drop_alert_percent")):
            a = create_alert(s, item, cand, off, "price_drop",
                             f"Price drop −{pct:.0f}%: {cand.title} {old:.0f} → {price:.0f} {cur} at {where}")
            if a:
                out.append(a)
    if old_avail is False and off.available:
        a = create_alert(s, item, cand, off, "back_in_stock", f"Back in stock: {cand.title} at {where}",
                         f"{price:.0f} {cur}")
        if a:
            out.append(a)
    return out
