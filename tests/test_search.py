"""Search backend: merging, product-page filter, verification, research + tracker integration (no network)."""
from datetime import timedelta

import sqlalchemy as sa
from sqlmodel import select

import app.research as research
import app.search as search
import app.tracker as tracker
from app.db import init_db, session_scope
from app.models import Candidate, CandidateStatus, Item, Offer, utcnow
from app.search import SearchResult, looks_like_product_page
from app.sources import FetchError
from app.sources.base import Listing

from .test_flow import fake_ai, fake_sources


def fake_providers(monkeypatch, results: dict, fail: tuple = ()):
    def make(name):
        async def fn(c, q, region, n):
            if name in fail:
                raise RuntimeError("HTTP 503")
            return results.get(name, [])
        return fn

    provs = {name: make(name) for name in set(results) | set(fail)}
    monkeypatch.setattr(search, "PROVIDERS", provs)
    monkeypatch.setattr(search, "providers", lambda: sorted(provs))


def fake_pages(monkeypatch, pages: dict):
    async def fetch_product(url):
        v = pages.get(url)
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(search, "fetch_product", fetch_product)


XM5 = "Sony WH-1000XM5"


async def test_merge_dedup_and_errors(monkeypatch):
    fake_providers(monkeypatch, {
        "searxng": [SearchResult("A", "https://a.ch/p/1#top"), SearchResult("B", "https://b.ch/p/2")],
        "brave": [SearchResult("A again", "https://a.ch/p/1/"), SearchResult("C", "https://c.ch/p/3")],
    }, fail=("serpapi",))
    res, errors = await search.search("x", "CH", n=10)
    assert len(res) == 3  # a.ch/p/1 with #fragment and trailing slash counted once
    assert {r.url.split("#")[0].rstrip("/") for r in res} == {"https://a.ch/p/1", "https://b.ch/p/2", "https://c.ch/p/3"}
    assert errors == ["serpapi: HTTP 503"]


def test_product_page_filter():
    ok = SearchResult("Sony WH-1000XM5 Kopfhörer schwarz", "https://www.digitec.ch/de/s1/product/sony-wh-1000xm5-123")
    assert looks_like_product_page(ok, XM5, XM5)
    bad = [
        SearchResult("Sony WH-1000XM5 review", "https://www.youtube.com/watch?v=1"),
        SearchResult("Sony WH-1000XM5", "https://www.ebay.ch/itm/1"),               # used markets handled elsewhere
        SearchResult("Sony WH-1000XM5", "https://www.shop.ch/search?q=sony+xm5"),   # search page
        SearchResult("Sony WH-1000XM5 Test", "https://www.shop.ch/ratgeber/sony-wh-1000xm5"),
        SearchResult("Bose QC Ultra", "https://www.shop.ch/p/bose-qc-ultra"),       # other product
        SearchResult("Sony WH-1000XM5", "https://www.shop.ch/"),
    ]
    assert not any(looks_like_product_page(r, XM5, XM5) for r in bad)
    # host matching is per label, not substring
    assert looks_like_product_page(SearchResult("Sony WH-1000XM5", "https://apex.com/p/sony-wh-1000xm5"), XM5, XM5)


async def test_discover_offers_verifies_pages(monkeypatch):
    fake_providers(monkeypatch, {
        "searxng": [
            SearchResult("Sony WH-1000XM5 schwarz", "https://real.ch/p/sony-wh-1000xm5"),
            SearchResult("Sony WH-1000XM5 silber", "https://real.ch/p/sony-wh-1000xm5-silver"),  # same shop
            SearchResult("Sony WH-1000XM5", "https://gone.ch/p/sony-wh-1000xm5"),
            SearchResult("Sony WH-1000XM5", "https://blocked.ch/p/sony-wh-1000xm5"),
            SearchResult("Sony WH-1000XM5", "https://wrong.ch/p/sony-wh-1000xm5"),
            SearchResult("Sony WH-1000XM5", "https://known.ch/p/sony-wh-1000xm5"),
        ],
        "serpapi": [SearchResult("Sony WH-1000XM5", "https://merchant.de/xm5", provider="serpapi", price=279.0,
                                 currency="EUR", shop="Merchant", is_offer=True)],
    })
    fake_pages(monkeypatch, {
        "https://real.ch/p/sony-wh-1000xm5": Listing("generic", "Sony WH-1000XM5 Black", "https://real.ch/p/sony-wh-1000xm5", 299.0, "CHF"),
        "https://gone.ch/p/sony-wh-1000xm5": FetchError("HTTP 404", status=404),
        "https://blocked.ch/p/sony-wh-1000xm5": FetchError("bot protection", status=403, blocked=True),
        "https://wrong.ch/p/sony-wh-1000xm5": Listing("generic", "USB-C Ladekabel", "https://wrong.ch/p/sony-wh-1000xm5", 9.0, "CHF"),
        "https://merchant.de/xm5": None,  # no structured data -> shopping price
    })
    got, errors = await search.discover_offers(XM5, XM5, "CH", "CHF", exclude={"https://known.ch/p/sony-wh-1000xm5/"})
    by_url = {l.url: l for l in got}
    assert errors == []
    assert set(by_url) == {"https://real.ch/p/sony-wh-1000xm5", "https://merchant.de/xm5", "https://blocked.ch/p/sony-wh-1000xm5"}
    assert by_url["https://real.ch/p/sony-wh-1000xm5"].price == 299.0 and by_url["https://real.ch/p/sony-wh-1000xm5"].source == "search"
    assert by_url["https://merchant.de/xm5"].price == 279.0 and "Google Shopping" in by_url["https://merchant.de/xm5"].extra["error"]
    assert by_url["https://blocked.ch/p/sony-wh-1000xm5"].price is None
    assert got[-1].url == "https://blocked.ch/p/sony-wh-1000xm5"  # unverified ones last


async def test_research_uses_search_backend(monkeypatch):
    init_db()
    fake_ai(monkeypatch)
    fake_sources(monkeypatch)
    hints = []
    from app import ai
    orig = ai.research

    async def research_fn(item, declined, approved, extra_hint="", **kw):
        hints.append(extra_hint)
        return await orig(item, declined, approved)
    monkeypatch.setattr(ai, "research", research_fn)
    monkeypatch.setattr(search, "providers", lambda: ["searxng"])

    async def context(item, n=12):
        return "Web search results: ..."

    async def discover(title, query, region, currency, *, limit=6, exclude=None):
        slug = query.lower().replace(" ", "-")
        return [Listing("search", title, f"https://newshop.ch/p/{slug}", 277.0, "CHF", shop="newshop.ch",
                        extra={"error": "price from Google Shopping (page has no structured price)"})], ["brave: HTTP 429"]
    monkeypatch.setattr(search, "research_context", context)
    monkeypatch.setattr(search, "discover_offers", discover)

    with session_scope() as s:
        item = Item(name="Headphones search", region="CH", currency="CHF")
        s.add(item)
        s.commit()
        item_id = item.id
    await research.run_research(item_id)

    assert hints == ["Web search results: ..."]
    with session_scope() as s:
        cands = s.exec(select(Candidate).where(Candidate.item_id == item_id)).all()
        assert all(c.last_discovery is not None for c in cands)
        offers = s.exec(select(Offer).where(Offer.url.contains("newshop.ch"))).all()
        offers = [o for o in offers if o.candidate_id in {c.id for c in cands}]
        assert len(offers) == 2 and all(o.price == 277.0 and "Google Shopping" in o.error for o in offers)
        assert "brave: HTTP 429" in s.get(Item, item_id).last_error


async def test_tracker_discovery_is_throttled(monkeypatch):
    init_db()
    fake_ai(monkeypatch)
    fake_sources(monkeypatch)
    monkeypatch.setattr(search, "providers", lambda: ["brave"])
    calls = []

    async def discover(title, query, region, currency, *, limit=6, exclude=None):
        calls.append(set(exclude or ()))
        return [Listing("search", title, "https://found.ch/p/xm5-tracker", 250.0, "CHF", shop="found.ch")], []
    monkeypatch.setattr(search, "discover_offers", discover)

    with session_scope() as s:
        item = Item(name="Tracker headphones", region="CH", currency="CHF", allow_used=False)
        s.add(item)
        s.commit()
        cand = Candidate(item_id=item.id, title=XM5, search_query=XM5, status=CandidateStatus.APPROVED)
        s.add(cand)
        s.commit()
        s.add(Offer(candidate_id=cand.id, source="shop", shop="known", url="https://known.ch/xm5", price=300.0, currency="CHF"))
        s.commit()
        cid = cand.id

    await tracker.check_candidate(cid)
    assert len(calls) == 1 and "https://known.ch/xm5" in calls[0]
    await tracker.check_candidate(cid)
    assert len(calls) == 1  # not due yet

    with session_scope() as s:  # pretend the last discovery was two days ago
        c = s.get(Candidate, cid)
        c.last_discovery = utcnow() - timedelta(hours=48)
        s.add(c)
        s.commit()
    await tracker.check_candidate(cid)
    assert len(calls) == 2
    with session_scope() as s:
        found = s.exec(select(Offer).where(Offer.candidate_id == cid, Offer.url == "https://found.ch/p/xm5-tracker")).all()
        assert len(found) == 1 and found[0].price == 250.0


def test_migration_adds_missing_column(tmp_path, monkeypatch):
    import app.db as db
    eng = sa.create_engine(f"sqlite:///{tmp_path}/old.db")
    with eng.begin() as conn:  # an old DB without candidate.last_discovery
        conn.exec_driver_sql("CREATE TABLE candidate (id INTEGER PRIMARY KEY, item_id INTEGER, title VARCHAR)")
    monkeypatch.setattr(db, "engine", eng)
    db._add_missing_columns()
    cols = {c["name"] for c in sa.inspect(eng).get_columns("candidate")}
    assert "last_discovery" in cols and "search_query" in cols


async def test_provider_response_parsing(monkeypatch):
    import httpx
    monkeypatch.setattr(search, "get_setting", lambda k: {"searxng_url": "http://sx:8080", "brave_api_key": "k",
                                                          "serpapi_key": "k"}.get(k, ""))
    seen = {}

    def handler(req: httpx.Request):
        seen[req.url.host] = req
        if req.url.host == "sx":
            return httpx.Response(200, json={"results": [
                {"title": "XM5", "url": "https://s.ch/p/xm5", "content": "snip"}, {"title": "no url"}]})
        if req.url.host == "api.search.brave.com":
            return httpx.Response(200, json={"web": {"results": [
                {"title": "XM5", "url": "https://b.ch/p/xm5", "description": "d",
                 "product": {"offers": [{"price": "CHF 279.90", "priceCurrency": "CHF"}]}}]}})
        return httpx.Response(200, json={"shopping_results": [
            {"title": "XM5", "link": "https://m.ch/xm5", "source": "Merchant", "extracted_price": 289.0},
            {"title": "XM5", "link": "https://www.google.ch/shopping/product/1", "extracted_price": 1.0}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        sx = await search._searxng(c, "xm5", "CH", 10)
        br = await search._brave(c, "xm5", "CH", 10)
        sp = await search._serpapi_shopping(c, "xm5", "CH", 10)
    assert [(r.url, r.snippet) for r in sx] == [("https://s.ch/p/xm5", "snip")]
    assert seen["sx"].url.params["format"] == "json"
    assert br[0].price == 279.9 and br[0].currency == "CHF"
    assert seen["api.search.brave.com"].headers["X-Subscription-Token"] == "k"
    assert [(r.url, r.price, r.shop, r.is_offer) for r in sp] == [("https://m.ch/xm5", 289.0, "Merchant", True)]


async def test_free_web_provider(monkeypatch):
    calls = []

    def fake_text(q, region, n):
        calls.append((q, search.REGION[region]["ddgs"], n))
        return [{"title": "Sony WH-1000XM5", "href": "https://w.ch/p/xm5", "body": "ab CHF 279"}, {"title": "x"}]
    monkeypatch.setattr(search, "_ddgs_text", fake_text)
    monkeypatch.setattr(search, "get_setting", lambda k: {"free_search": True, "search_max_results": 20}.get(k, ""))
    assert search.providers() == ["web"]
    res, errors = await search.search("Sony WH-1000XM5 kaufen", "DE")
    assert errors == [] and calls == [("Sony WH-1000XM5 kaufen", "de-de", 20)]
    assert [(r.url, r.snippet, r.provider) for r in res] == [("https://w.ch/p/xm5", "ab CHF 279", "web")]
