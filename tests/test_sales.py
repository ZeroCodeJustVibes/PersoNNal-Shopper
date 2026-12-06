import json

from fastapi.testclient import TestClient
from sqlmodel import select

import app.sales as sales
from app import ai
from app.db import init_db, session_scope
from app.main import app
from app.models import Alert, Candidate, Item, SaleDeal
from app.sources.sales import SaleItem, page_url, parse_sale_page

BASE = "https://www.shop.ch/de/sale/"


def by_title(items):
    return {i.title: i for i in items}


def test_html_tiles_with_classes():
    html = """<nav><a href="/de/sale/">Sale</a><a href="/de/cart">Warenkorb</a></nav>
    <div class="grid">
      <div class="product-box"><a href="/de/p/mammut-jacke-123"><img src="/img/1.jpg" alt="Mammut Nordwand Jacke"></a>
        <span class="product-brand">Mammut</span><a class="product-name" href="/de/p/mammut-jacke-123">Mammut Nordwand Jacke</a>
        <span class="list-price">CHF 499.90</span><span class="product-price">CHF 299.90</span></div>
      <div class="product-box"><a class="product-name" href="/de/p/socke-9">Merino Socke</a>
        <span class="product-price">CHF 24.90</span></div>
      <div class="product-box"><a class="product-name" href="/de/p/rucksack-7">Deuter Rucksack 30L</a>
        <span class="badge">-40%</span><del>CHF 150.–</del><ins>CHF 90.–</ins></div>
    </div>"""
    items = by_title(parse_sale_page(html, BASE))
    assert set(items) == {"Mammut Nordwand Jacke", "Deuter Rucksack 30L"}  # non-discounted sock ignored
    j = items["Mammut Nordwand Jacke"]
    assert (j.price, j.old_price, j.discount, j.currency, j.brand) == (299.9, 499.9, 40.0, "CHF", "Mammut")
    assert j.url == "https://www.shop.ch/de/p/mammut-jacke-123" and j.image_url == "https://www.shop.ch/img/1.jpg"
    r = items["Deuter Rucksack 30L"]
    assert (r.price, r.old_price, r.discount) == (90.0, 150.0, 40.0)


def test_html_two_prices_without_classes():
    html = """<ul><li><a href="/p/a">Black Diamond Helm Vector</a><div><span>Fr. 89.95</span> <span>Fr. 129.95</span></div></li></ul>"""
    [i] = parse_sale_page(html, BASE)
    assert (i.price, i.old_price) == (89.95, 129.95) and round(i.discount) == 31


def test_next_data_nested_price():
    data = {"props": {"pageProps": {"products": [
        {"name": "La Sportiva TX4", "url": "/p/tx4", "brand": {"name": "La Sportiva"}, "image": "https://cdn/x.jpg",
         "price": {"current": 129.0, "original": 199.0}, "currency": "CHF"},
        {"name": "Full price shoe", "url": "/p/full", "price": 150.0},
    ]}}}
    html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    [i] = parse_sale_page(html, BASE)
    assert (i.title, i.price, i.old_price, i.brand, i.currency) == ("La Sportiva TX4", 129.0, 199.0, "La Sportiva", "CHF")
    assert i.url == "https://www.shop.ch/p/tx4" and round(i.discount) == 35


def test_jsonld_strikethrough():
    ld = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": {
        "@type": "Product", "name": "Petzl Actik Core", "url": "https://www.shop.ch/p/actik",
        "offers": {"@type": "Offer", "price": "59.90", "priceCurrency": "CHF", "priceSpecification": [
            {"@type": "UnitPriceSpecification", "priceType": "https://schema.org/StrikethroughPrice", "price": "99.90"}]}}}]}
    html = f'<script type="application/ld+json">{json.dumps(ld)}</script>'
    [i] = parse_sale_page(html, BASE)
    assert (i.price, i.old_price, round(i.discount)) == (59.9, 99.9, 40)


def test_data_attribute_json_and_cents():
    payload = json.dumps({"productName": "Ortovox Merino Shirt", "link": "/p/ortovox", "salePrice": {"centAmount": 4990},
                          "regularPrice": {"centAmount": 7990}}).replace('"', "&quot;")
    html = f'<div data-product-json="{payload}"></div>'
    [i] = parse_sale_page(html, BASE)
    assert (i.price, i.old_price) == (49.9, 79.9)


def test_page_url():
    assert page_url(BASE, 1, "page") == BASE
    assert page_url(BASE + "?sort=new&page=1", 3, "page") == BASE + "?sort=new&page=3"
    assert page_url(BASE, 2, "") == BASE


async def test_sale_flow(monkeypatch):
    init_db()
    with session_scope() as s:
        s.add(Item(name="Hiking boots", purpose="alpine tours", price_max=300, status="tracking"))
        s.commit()
    pages = {"n": 0}

    async def fake_scan(url, **kw):
        pages["n"] += 1
        items = [SaleItem("Lowa Renegade GTX hiking boots", BASE + "lowa", 180.0, 300.0, currency="CHF"),
                 SaleItem("Merino socks hiking", BASE + "socks", 15.0, 30.0, currency="CHF"),
                 SaleItem("Yoga mat", BASE + "yoga", 10.0, 40.0, currency="CHF"),
                 SaleItem("Down jacket", BASE + "jacket", 180.0, 200.0, currency="CHF")]   # only 10% off
        if pages["n"] > 2:
            items = items[1:]  # boots sold out
        return [i.finalize() for i in items]

    rated = []

    async def fake_score(items, interests, deals):
        rated.extend(d.title for d in deals)
        boots = next(it.id for it in items if it.name == "Hiking boots")
        table = {"Lowa": (95, boots, "on your list"), "Merino": (70, None, "fits hiking"), "Yoga": (5, None, "unrelated")}
        return [{"i": i, **dict(zip(("score", "item_id", "reason"), next(v for k, v in table.items() if k in d.title)))}
                for i, d in enumerate(deals)]

    monkeypatch.setattr(sales, "scan", fake_scan)
    monkeypatch.setattr(ai, "is_configured", lambda: True)
    monkeypatch.setattr(ai, "score_deals", fake_score)
    client = TestClient(app)
    monkeypatch.setattr("app.main.spawn", lambda coro: coro.close())

    wid = client.post("/api/sales/watches", json={"name": "Shop", "url": BASE, "min_discount": 30}).json()["id"]
    res = await sales.check_watch(wid)
    assert res["found"] == 4 and res["alerts"] == 2
    assert sorted(rated) == ["Lowa Renegade GTX hiking boots", "Merino socks hiking", "Yoga mat"]  # jacket below bar
    with session_scope() as s:
        titles = sorted(a.title for a in s.exec(select(Alert).where(Alert.kind == "sale")).all())
    assert len(titles) == 2 and "Lowa" in titles[0] and "Merino" in titles[1]

    relevant = client.get("/api/sales/deals").json()
    assert [d["title"] for d in relevant] == ["Lowa Renegade GTX hiking boots", "Merino socks hiking"]
    assert relevant[0]["item_name"] == "Hiking boots"
    assert len(client.get("/api/sales/deals?show=all").json()) == 3

    # second scan: nothing new rated, no duplicate alerts
    rated.clear()
    res = await sales.check_watch(wid)
    assert res["alerts"] == 0 and rated == []

    # third scan: boots gone -> inactive
    await sales.check_watch(wid)
    with session_scope() as s:
        boots = s.exec(select(SaleDeal).where(SaleDeal.url == BASE + "lowa")).first()
        assert boots.active is False

    # track socks as a new item; dismiss yoga
    socks = next(d for d in client.get("/api/sales/deals?show=all").json() if "socks" in d["title"])
    r = client.post(f"/api/sales/deals/{socks['id']}/track", json={}).json()
    with session_scope() as s:
        c = s.get(Candidate, r["candidate_id"])
        assert c.status == "approved" and c.target_price == 15.0 and s.get(Item, r["item_id"]).status == "tracking"
    yoga = next(d for d in client.get("/api/sales/deals?show=all").json() if "Yoga" in d["title"])
    client.post(f"/api/sales/deals/{yoga['id']}/dismiss", json={})
    assert [d["title"] for d in client.get("/api/sales/deals?show=dismissed").json()] == ["Yoga mat"]


def test_keyword_fallback():
    it = Item(id=1, name="Hiking boots")
    d = SaleDeal(watch_id=1, url="x", title="Lowa hiking boots GTX")
    score, item_id, _ = sales.keyword_score([it], d)
    assert score >= 60 and item_id == 1
    assert sales.keyword_score([it], SaleDeal(watch_id=1, url="y", title="Yoga mat"))[0] == 0


def test_tile_with_swatches_and_brand_links():
    html = """<div class="list">
      <article><a href="/p/jacket?color=red"><img alt="Patagonia Torrentshell 3L Jacket" src="/i.jpg"></a>
        <a href="/marken/patagonia">Patagonia</a> <a href="/p/jacket?color=blue"></a><a href="/p/jacket?color=green"></a>
        <h3><a href="/p/jacket?color=red">Patagonia Torrentshell 3L Jacket</a></h3>
        <span class="price price--old">CHF 229.00</span> <span class="price price--sale">CHF 159.00</span></article>
      <article><h3><a href="/p/pants">Patagonia Quandary Pants Men</a></h3><span class="price">CHF 99.00</span></article>
    </div>"""
    [i] = parse_sale_page(html, BASE)
    assert i.title == "Patagonia Torrentshell 3L Jacket" and (i.price, i.old_price) == (159.0, 229.0)
