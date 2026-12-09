from fastapi.testclient import TestClient

import app.research as research
from app import ai
from app.db import init_db
from app.links import primary_link, search_link
from app.main import app
from app.models import Offer
from app.sources import FetchError, SourceResult
from app.sources.base import Listing


def off(**kw):
    base = dict(candidate_id=1, source="shop", url="https://s/x", active=True, error="", condition="new", currency="CHF")
    return Offer(**{**base, **kw})


def test_ranking():
    offers = [
        off(id=1, url="https://a/p", shop="a", price=300.0),
        off(id=2, url="https://b/p", shop="b", price=280.0),
        off(id=3, url="https://tutti/p", source="tutti", condition="used", price=150.0),
        off(id=4, url="https://dead/p", price=100.0, error="page gone (HTTP 404)", active=False),
        off(id=5, url="https://tp/p", source="toppreise", price=None, error="blocked"),
    ]
    link = primary_link(offers, query="x", region="CH", currency="CHF")
    assert link["kind"] == "verified" and link["url"] == "https://b/p" and "280.00 CHF" in link["label"]  # cheapest new

    link = primary_link(offers[2:], query="x", region="CH", currency="CHF")
    assert link["kind"] == "verified" and link["offer_id"] == 3  # only used left with a checked price

    link = primary_link([offers[4], off(id=6, url="https://c/p", error="HTTP 403")], query="x", region="CH", currency="CHF")
    assert link["kind"] == "comparison" and link["url"] == "https://tp/p"

    link = primary_link([off(id=6, url="https://c/p", error="refused (HTTP 403)")], query="x", region="CH", currency="CHF")
    assert link["kind"] == "unverified"

    link = primary_link([offers[3]], query="Sony WH-1000XM5", region="DE", currency="EUR")
    assert link == {"url": "https://geizhals.de/?fs=Sony+WH-1000XM5", "kind": "search",
                    "label": "Search on Geizhals", "offer_id": None}
    assert search_link("a b", "CH")[0] == "https://www.toppreise.ch/produktsuche?q=a+b"


def _setup(monkeypatch, find_links_result):
    calls = {"find_links": 0}

    async def research_fn(item, declined, approved, extra_hint="", **kw):
        return {"candidates": [{"title": "Lowa Renegade GTX", "search_query": "Lowa Renegade GTX",
                                "offers": [{"shop": "made-up", "url": "https://shop.example/does-not-exist"}]}]}

    async def find_links(title, query, region, currency):
        calls["find_links"] += 1
        return find_links_result

    async def refresh(url):
        if "does-not-exist" in url:
            raise FetchError("shop.example: HTTP 404", status=404)
        if "real" in url:
            return Listing("shop", "Lowa Renegade GTX", url, 229.0, "CHF")
        return None

    async def search_many(kind, query, region):
        return [SourceResult("toppreise", [], error="blocked", blocked=True)]

    monkeypatch.setattr(ai, "is_configured", lambda cheap=False: True)
    monkeypatch.setattr(ai, "research", research_fn)
    monkeypatch.setattr(ai, "find_links", find_links)
    monkeypatch.setattr(research, "refresh_offer", refresh)
    monkeypatch.setattr(research, "search_many", search_many)
    return calls


async def test_dead_ai_link_triggers_link_search(monkeypatch):
    init_db()
    calls = _setup(monkeypatch, [{"url": "https://www.real-shop.ch/lowa-renegade", "shop": "Real Shop", "price": 240}])
    client = TestClient(app)
    item_id = client.post("/api/items", json={"name": "Boots", "region": "CH", "research_now": False}).json()["id"]
    await research.run_research(item_id)
    d = client.get(f"/api/items/{item_id}").json()
    [c] = d["candidates"]
    assert calls["find_links"] == 1
    assert [o["url"] for o in c["offers"]] == ["https://www.real-shop.ch/lowa-renegade"]  # dead link not saved
    assert c["link"]["kind"] == "verified" and c["link"]["url"] == "https://www.real-shop.ch/lowa-renegade"
    assert "Dropped dead link" in d["last_error"]


async def test_search_link_as_last_resort(monkeypatch):
    init_db()
    _setup(monkeypatch, [])
    client = TestClient(app)
    item_id = client.post("/api/items", json={"name": "Boots", "region": "CH", "research_now": False}).json()["id"]
    await research.run_research(item_id)
    [c] = client.get(f"/api/items/{item_id}").json()["candidates"]
    assert c["offers"] == []
    assert c["link"] == {"url": "https://www.toppreise.ch/produktsuche?q=Lowa+Renegade+GTX", "kind": "search",
                         "label": "Search on Toppreise", "offer_id": None}
