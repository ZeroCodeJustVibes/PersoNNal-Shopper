import json

import pytest

from app.sources import ebay, geizhals, kleinanzeigen, ricardo, toppreise, tutti, willhaben
from app.sources.base import parse_price, relevance
from app.sources.generic import parse_product_page


@pytest.mark.parametrize("text,expected", [
    ("CHF 1'299.–", 1299.0), ("1.299,00 €", 1299.0), ("€1,299.99", 1299.99), ("349.-", 349.0),
    ("Fr. 89.95", 89.95), ("1’050.-", 1050.0), ("12,50 €", 12.5), ("1.250 € VB", 1250.0),
    ("Zu verschenken", 0.0), ("VB", None), ("", None), (499, 499.0), ("EUR 2 199,00", 2199.0),
])
def test_parse_price(text, expected):
    assert parse_price(text) == expected


def test_relevance_requires_model_number():
    assert relevance("Sony WH-1000XM5", "Sony WH-1000XM5 Kopfhörer schwarz") == 1.0
    assert relevance("Sony WH-1000XM5", "Sony WH-1000XM4 Kopfhörer") <= 0.4


def nd(data):
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


def test_generic_jsonld_product():
    html = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",
      "name":"Makita DDF485Z","image":["https://x/img.jpg"],
      "offers":{"@type":"Offer","price":"129.90","priceCurrency":"CHF","availability":"https://schema.org/InStock"}}</script>"""
    l = parse_product_page(html, "https://www.digitec.ch/de/s1/product/123")
    assert (l.title, l.price, l.currency, l.available, l.shop) == ("Makita DDF485Z", 129.9, "CHF", True, "digitec.ch")


def test_generic_aggregate_offer_and_graph():
    html = """<script type="application/ld+json">{"@graph":[{"@type":"WebPage"},{"@type":["Product"],"name":"X",
      "offers":{"@type":"AggregateOffer","lowPrice":"99,90","priceCurrency":"EUR","availability":"OutOfStock"}}]}</script>"""
    l = parse_product_page(html, "https://geizhals.de/x-a123.html")
    assert l.price == 99.9 and l.currency == "EUR" and l.available is False


def test_generic_meta_fallback():
    html = '<meta property="og:title" content="Thing"><meta property="product:price:amount" content="45.00"><meta property="product:price:currency" content="EUR">'
    l = parse_product_page(html, "https://shop.example/p")
    assert (l.title, l.price, l.currency) == ("Thing", 45.0, "EUR")


def test_generic_none():
    assert parse_product_page("<html><title>nothing</title></html>", "https://a.b") is None


def test_tutti_next_data():
    data = {"props": {"pageProps": {"x": {"listings": {"edges": [{"node": {
        "listingID": "555", "title": "Sony WH-1000XM5", "formattedPrice": "220.-", "body": "wie neu",
        "postcodeInformation": {"postcode": "8000", "locationName": "Zürich"},
        "seoInformation": {"deSlug": "sony-wh"}, "thumbnail": {"normalRendition": {"src": "https://c/i.jpg"}}}}]}}}}}
    [l] = tutti.parse_search(nd(data))
    assert l.price == 220.0 and l.url == "https://www.tutti.ch/de/vi/sony-wh/555" and l.condition == "used"
    assert l.location == "8000 Zürich" and l.image_url == "https://c/i.jpg"


def test_ricardo_next_data():
    data = {"props": {"initialState": {"srp": {"results": [
        {"id": 111, "title": "iPhone 15", "buyNowPrice": 650, "bidPrice": None, "conditionKey": "used"},
        {"id": 112, "title": "iPhone 15 Pro", "buyNowPrice": None, "bidPrice": 500, "conditionKey": "new"}]}}}}
    ls = ricardo.parse_search(nd(data))
    assert [(l.price, l.condition) for l in ls] == [(650.0, "used"), (500.0, "new")]
    assert ls[1].extra["auction"] is True and ls[0].url == "https://www.ricardo.ch/de/a/111"


def test_kleinanzeigen_cards():
    html = """<ul><li data-clickable="card"><article class="aditem" data-adid="123" data-href="/s-anzeige/sony/123-1-2">
      <div class="aditem-main--top--left">10115 Berlin</div>
      <h2 class="text-module-begin"><a href="/s-anzeige/sony/123-1-2">Sony WH-1000XM5 Kopfhörer</a></h2>
      <p class="aditem-main--middle--price-shipping--price text-title3">180 € VB</p></article></li></ul>"""
    [l] = kleinanzeigen.parse_search(html)
    assert l.title == "Sony WH-1000XM5 Kopfhörer" and l.price == 180.0 and l.extra["negotiable"]
    assert l.url == "https://www.kleinanzeigen.de/s-anzeige/sony/123-1-2" and l.location == "10115 Berlin"


def test_kleinanzeigen_url():
    assert kleinanzeigen.search_url("Sony WH 1000", 10, 200) == "https://www.kleinanzeigen.de/s-preis:10:200/sony-wh-1000/k0"


def test_geizhals_productlist():
    html = """<div class="productlist__product"><a class="productlist__link" href="sony-wh-1000xm5-a2774871.html"><span>Sony WH-1000XM5 schwarz</span></a>
      <div class="productlist__price"><span class="price">€ 249,00</span></div></div>"""
    [l] = geizhals.parse_search(html, "https://geizhals.de")
    assert l.price == 249.0 and l.currency == "EUR" and l.url == "https://geizhals.de/sony-wh-1000xm5-a2774871.html"


def test_toppreise_card_fallback():
    html = """<div class="x"><div class="item"><a href="/preisvergleich/Kopfhoerer/SONY-WH-1000XM5-p712345">Sony WH-1000XM5 Black</a>
      <span>ab CHF 239.00</span></div></div>"""
    [l] = toppreise.parse_search(html)
    assert l.price == 239.0 and l.currency == "CHF" and l.url.endswith("-p712345")


def test_ebay_items():
    html = """<ul><li class="s-item"><a class="s-item__link" href="https://www.ebay.de/itm/1234?hash=x">x</a>
      <div class="s-item__title">Neues Angebot Sony WH-1000XM5</div><span class="s-item__price">EUR 170,00</span></li></ul>"""
    [l] = ebay.parse_search(html)
    assert l.title == "Sony WH-1000XM5" and l.price == 170.0 and l.url == "https://www.ebay.de/itm/1234"


def test_willhaben():
    data = {"props": {"pageProps": {"searchResult": {"advertSummaryList": {"advertSummary": [{"id": "9", "attributes": {"attribute": [
        {"name": "HEADING", "values": ["Sony XM5"]}, {"name": "PRICE", "values": ["150"]},
        {"name": "SEO_URL", "values": ["kaufen-und-verkaufen/d/sony-xm5-9/"]}]}}]}}}}}
    [l] = willhaben.parse_search(nd(data))
    assert l.price == 150.0 and l.url == "https://www.willhaben.at/iad/kaufen-und-verkaufen/d/sony-xm5-9/"
