"""Price statistics, currency normalisation and a rule-based buy/wait heuristic."""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import timedelta
from statistics import mean
from typing import Optional

from sqlmodel import Session, select

from .models import Candidate, Offer, PricePoint, utcnow

# Rough conversion rates (to CHF) for comparing offers in different currencies.
# Override e.g. FX_EUR=0.93 in the environment.
FX_TO_CHF = {
    "CHF": 1.0,
    "EUR": float(os.environ.get("FX_EUR", "0.94")),
    "USD": float(os.environ.get("FX_USD", "0.80")),
    "GBP": float(os.environ.get("FX_GBP", "1.10")),
}


def convert(price: Optional[float], src: str, dst: str) -> Optional[float]:
    if price is None:
        return None
    src = (src or dst or "CHF").upper()
    dst = (dst or "CHF").upper()
    if src == dst or src not in FX_TO_CHF or dst not in FX_TO_CHF:
        return price
    return round(price * FX_TO_CHF[src] / FX_TO_CHF[dst], 2)


def effective_price(o: Offer, currency: str) -> Optional[float]:
    p = convert(o.price, o.currency, currency)
    if p is None:
        return None
    return round(p + (convert(o.shipping, o.currency, currency) or 0), 2)


def candidate_stats(s: Session, cand: Candidate, currency: str, days: int = 180) -> dict:
    offers = s.exec(select(Offer).where(Offer.candidate_id == cand.id, Offer.active == True)).all()  # noqa: E712
    current = {"new": None, "used": None}
    best_offer = {"new": None, "used": None}
    for o in offers:
        if o.available is False:
            continue
        p = effective_price(o, currency)
        if p is None or p <= 0:
            continue
        if current[o.condition] is None or p < current[o.condition]:
            current[o.condition] = p
            best_offer[o.condition] = o

    # daily minimum per condition across all offers -> history series
    since = utcnow() - timedelta(days=days)
    offer_map = {o.id: o for o in s.exec(select(Offer).where(Offer.candidate_id == cand.id)).all()}
    points = s.exec(
        select(PricePoint).where(PricePoint.offer_id.in_(list(offer_map) or [-1]), PricePoint.ts >= since)
        .order_by(PricePoint.ts)
    ).all() if offer_map else []
    daily: dict[str, dict[str, float]] = {"new": {}, "used": {}}
    for pp in points:
        o = offer_map[pp.offer_id]
        price = convert(pp.price, o.currency, currency)
        if price is None or price <= 0:
            continue
        day = pp.ts.date().isoformat()
        cur = daily[o.condition].get(day)
        if cur is None or price < cur:
            daily[o.condition][day] = price

    new_series = sorted(daily["new"].items())
    used_series = sorted(daily["used"].items())
    vals = [v for _, v in new_series] + ([current["new"]] if current["new"] is not None else [])
    last30 = [v for d, v in new_series if d >= (utcnow() - timedelta(days=30)).date().isoformat()]
    stats = {
        "currency": currency,
        "current_new": current["new"],
        "current_used": current["used"],
        "best_new_offer_id": best_offer["new"].id if best_offer["new"] else None,
        "best_used_offer_id": best_offer["used"].id if best_offer["used"] else None,
        "min_new": min(vals) if vals else None,
        "max_new": max(vals) if vals else None,
        "avg_new_30d": round(mean(last30), 2) if last30 else None,
        "days_observed": len(new_series),
        "offers": len(offers),
        "history": {"new": new_series, "used": used_series},
        "target_price": cand.target_price,
        "used_target_price": cand.used_target_price,
    }
    stats["heuristic"] = heuristic_verdict(stats)
    return stats


def heuristic_verdict(st: dict) -> dict:
    cur, lo, avg = st.get("current_new"), st.get("min_new"), st.get("avg_new_30d")
    target = st.get("target_price")
    if cur is None:
        return {"verdict": "watch", "reason": "No current new price known yet."}
    if target and cur <= target:
        return {"verdict": "buy", "reason": f"Current price {cur:.2f} is at/below your target {target:.2f}."}
    if st.get("days_observed", 0) < 5 or lo is None:
        return {"verdict": "watch", "reason": "Not enough price history yet (need ~1 week)."}
    if cur <= lo * 1.02:
        return {"verdict": "buy", "reason": f"Current price is at the observed low ({lo:.2f})."}
    if avg and cur > avg * 1.08:
        return {"verdict": "wait", "reason": f"Current price is {((cur / avg) - 1) * 100:.0f}% above the 30-day average."}
    return {"verdict": "watch", "reason": "Price is within its normal range."}


def series_by_offer(s: Session, cand_id: int) -> dict[int, list[tuple[str, float]]]:
    out: dict[int, list] = defaultdict(list)
    offers = s.exec(select(Offer.id).where(Offer.candidate_id == cand_id)).all()
    if not offers:
        return {}
    for pp in s.exec(select(PricePoint).where(PricePoint.offer_id.in_(offers)).order_by(PricePoint.ts)).all():
        out[pp.offer_id].append((pp.ts.isoformat(), pp.price))
    return out
