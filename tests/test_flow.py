"""End-to-end flow with AI and network mocked: research -> review -> track -> alerts."""
from fastapi.testclient import TestClient
from sqlmodel import select

import app.research as research
import app.tracker as tracker
from app import ai
from app.db import init_db, session_scope
from app.main import app
from app.models import Alert, Offer, PricePoint
from app.sources import SourceResult
from app.sources.base import Listing

PRICES = {"shop": 300.0}


def fake_ai(monkeypatch):
    async def research_fn(item, declined, approved, extra_hint="", **kw):
        return {"summary": "Two good options.", "candidates": [
            {"title": "Sony WH-1000XM5", "search_query": "Sony WH-1000XM5", "reasoning": "best ANC",
             "pros": ["ANC", "comfort"], "cons": ["price"], "est_price_low": 250, "est_price_high": 350,
             "target_price": 260, "offers": [{"shop": "Digitec", "url": "https://shop.example/xm5", "price": 310}]},
            {"title": "Bose QC Ultra", "search_query": "Bose QuietComfort Ultra", "offers": []},
        ]}

    async def filter_fn(product, listings):
        return [i for i, l in enumerate(listings) if "case" not in l.title.lower()]

    monkeypatch.setattr(ai, "is_configured", lambda: True)
    monkeypatch.setattr(ai, "research", research_fn)
    monkeypatch.setattr(ai, "filter_listings", filter_fn)


def fake_sources(monkeypatch):
    async def search_many(kind, query, region):
        if kind == "comparison":
            return [SourceResult("toppreise", [
                Listing("toppreise", f"{query} schwarz", f"https://www.toppreise.ch/p-{len(query)}", 289.0, "CHF"),
                Listing("toppreise", "Something unrelated 123", "https://www.toppreise.ch/other", 10.0, "CHF")])]
        return [SourceResult("tutti", [
            Listing("tutti", f"{query} wie neu", f"https://www.tutti.ch/de/vi/{len(query)}", 180.0, "CHF", condition="used"),
            Listing("tutti", f"{query} Case", "https://www.tutti.ch/de/vi/case", 90.0, "CHF", condition="used")]),
            SourceResult("ricardo", [], error="ricardo.ch refused the request (HTTP 403)", blocked=True)]

    async def refresh(url):
        if "shop.example" in url:
            return Listing("shop", "Sony WH-1000XM5", url, PRICES["shop"], "CHF", available=True)
        return None

    for mod in (research, tracker):
        monkeypatch.setattr(mod, "search_many", search_many, raising=False)
        monkeypatch.setattr(mod, "refresh_offer", refresh, raising=False)
    import app.main as main
    monkeypatch.setattr(main, "refresh_offer", refresh)


async def test_full_flow(monkeypatch):
    init_db()
    fake_ai(monkeypatch)
    fake_sources(monkeypatch)
    client = TestClient(app)

    r = client.post("/api/items", json={"name": "Noise cancelling headphones", "purpose": "commuting",
                                        "price_max": 320, "region": "CH", "allow_used": True, "research_now": False})
    item_id = r.json()["id"]
    assert r.json()["currency"] == "CHF"

    await research.run_research(item_id)
    detail = client.get(f"/api/items/{item_id}").json()
    assert detail["status"] == "review" and detail["research_summary"] == "Two good options."
    sony, bose = detail["candidates"]
    assert sony["status"] == "pending" and sony["pros"] == "ANC\ncomfort"
    urls = {o["url"] for o in sony["offers"]}
    assert "https://shop.example/xm5" in urls                    # AI link verified
    assert any("toppreise.ch/p-" in u for u in urls)             # comparison result kept
    assert not any("other" in u for u in urls)                   # irrelevant one filtered
    assert next(o for o in sony["offers"] if "shop.example" in o["url"])["price"] == 300.0  # real, not AI price

    # review: decline Bose with reason, approve Sony
    assert client.post(f"/api/candidates/{bose['id']}/decline", json={"reason": "too bulky"}).status_code == 200
    monkeypatch.setattr("app.main.spawn", lambda coro: coro.close())
    client.post(f"/api/candidates/{sony['id']}/approve", json={})
    assert client.get(f"/api/items/{item_id}").json()["status"] == "tracking"

    # first tracking run: used listing found (case filtered by AI), used alert since 180 <= 0.75*260
    res = await tracker.check_candidate(sony["id"])
    assert res["new_offers"] >= 1 and any("ricardo" in e for e in res["errors"])
    with session_scope() as s:
        offers = s.exec(select(Offer).where(Offer.candidate_id == sony["id"])).all()
        assert any(o.condition == "used" and o.price == 180.0 for o in offers)
        assert not any("case" in o.url for o in offers)
        kinds = [a.kind for a in s.exec(select(Alert)).all()]
    assert "new_used" in kinds

    # price drops to below target -> target_hit alert + new price point
    PRICES["shop"] = 255.0
    await tracker.check_candidate(sony["id"], search=False)
    with session_scope() as s:
        alerts = s.exec(select(Alert).where(Alert.kind == "target_hit")).all()
        assert any("255" in a.title for a in alerts)
        shop = s.exec(select(Offer).where(Offer.candidate_id == sony["id"], Offer.url == "https://shop.example/xm5")).first()
        assert [p.price for p in s.exec(select(PricePoint).where(PricePoint.offer_id == shop.id))] == [300.0, 255.0]

    # same check again must not duplicate the alert
    await tracker.check_candidate(sony["id"], search=False)
    with session_scope() as s:
        assert len(s.exec(select(Alert).where(Alert.kind == "target_hit")).all()) == 1

    # heuristic advice without AI
    monkeypatch.setattr(ai, "is_configured", lambda: False)
    adv = client.post(f"/api/candidates/{sony['id']}/advise", json={}).json()
    assert adv["verdict"] == "buy"

    # refine: re-research keeps declined, sends it to the AI
    seen = {}

    async def research_fn2(item, declined, approved, extra_hint="", **kw):
        seen["declined"] = [(c.title, c.decline_reason) for c in declined]
        seen["feedback"] = item.feedback
        return {"candidates": [{"title": "Sennheiser Momentum 4", "offers": []}]}
    monkeypatch.setattr(ai, "is_configured", lambda: True)
    monkeypatch.setattr(ai, "research", research_fn2)
    client.post(f"/api/items/{item_id}/research", json={"feedback": "lighter please"})
    await research.run_research(item_id)
    assert seen == {"declined": [("Bose QC Ultra", "too bulky")], "feedback": "lighter please"}
    statuses = sorted(c["status"] for c in client.get(f"/api/items/{item_id}").json()["candidates"])
    assert statuses == ["approved", "declined", "pending"]

    # misc endpoints
    assert client.get("/api/status").json()["unread_alerts"] >= 2
    assert client.get("/api/settings").json()["ai_model"]["value"]
    assert client.put("/api/settings", json={"telegram_chat_id": "42"}).json()["changed"] == ["telegram_chat_id"]
    assert client.delete(f"/api/items/{item_id}").json()["ok"]


def test_extract_json():
    assert ai.extract_json('Sure!\n```json\n{"a": [1, 2]}\n```') == {"a": [1, 2]}
    assert ai.extract_json('blah {"a": "x}y", "b": {"c": 1}} trailing') == {"a": "x}y", "b": {"c": 1}}


def test_background_research_from_sync_endpoint(monkeypatch):
    """POST /api/items runs in a worker thread; spawn() must still schedule research."""
    import time

    fake_sources(monkeypatch)
    monkeypatch.setattr(ai, "is_configured", lambda: False)
    with TestClient(app) as client:
        item_id = client.post("/api/items", json={"name": "Sony WH-1000XM5", "research_now": True}).json()["id"]
        for _ in range(50):
            d = client.get(f"/api/items/{item_id}").json()
            if d["status"] == "review":
                break
            time.sleep(0.05)
        assert d["status"] == "review"
        assert d["candidates"][0]["title"] == "Sony WH-1000XM5"
        assert "No AI key" in d["last_error"]
