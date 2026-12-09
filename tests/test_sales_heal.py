"""Sale radar self-healing: moved sale pages, zero-based paging, real-browser fallback."""
import app.sales as sales
from app.db import init_db, session_scope
from app.models import SaleWatch
from app.sources import FetchError
from app.sources.sales import SaleItem, find_sale_link, page_url

HOME = """<html><body><nav>
<a href="/de/c/damen/">Damen</a>
<a href="/de/c/sale/">Sale %</a>
<a href="/de/c/sale/shoes/men/">Sale Herrenschuhe</a>
<a href="/de/c/sale/?sort=price">Sale günstig</a>
<a href="https://other.ch/sale/">Partner-Sale</a>
<a href="/de/magazin/">Magazin</a></nav></body></html>"""

ITEM = SaleItem("Jacke", "https://shop.ch/p/jacke", 99.0, 199.0).finalize()


def test_find_sale_link_prefers_overview():
    assert find_sale_link(HOME, "https://www.transa.ch/de/") == "https://www.transa.ch/de/c/sale/"
    assert find_sale_link("<a href='/outlet'>Outlet</a><a href='/de/kontakt'>Kontakt</a>", "https://x.ch/") == "https://x.ch/outlet"
    assert find_sale_link("<a href='/de/kontakt'>Kontakt</a>", "https://x.ch/") is None


def test_zero_based_paging():
    base = "https://www.baechli-bergsport.ch/de/outlet/filter?Page=0"
    assert page_url(base, 1, "Page:0") == base
    assert page_url(base, 2, "Page:0").endswith("filter?Page=1")
    assert page_url(base, 3, "Page:0").endswith("filter?Page=2")
    assert page_url("https://x.ch/sale", 2, "page") == "https://x.ch/sale?page=2"


async def test_moved_page_found_on_homepage(monkeypatch):
    calls = []

    async def scan(url, **kw):
        calls.append((url, kw["render_js"]))
        if url == "https://www.transa.ch/de/sale/":
            raise FetchError("www.transa.ch: HTTP 404", status=404)
        return [ITEM]

    async def fetch_html(url, render_js=False):
        assert url == "https://www.transa.ch/de/"
        return HOME
    monkeypatch.setattr(sales, "scan", scan)
    monkeypatch.setattr(sales, "fetch_html", fetch_html)
    found, error, changes = await sales.scan_watch("https://www.transa.ch/de/sale/", "page", 3, False)
    assert found == [ITEM] and error == ""
    assert changes["url"] == "https://www.transa.ch/de/c/sale/" and "moved" in changes["note"]


async def test_moved_page_not_found(monkeypatch):
    async def scan(url, **kw):
        raise FetchError("x.ch: HTTP 404", status=404)

    async def fetch_html(url, render_js=False):
        return "<a href='/kontakt'>Kontakt</a>"
    monkeypatch.setattr(sales, "scan", scan)
    monkeypatch.setattr(sales, "fetch_html", fetch_html)
    found, error, changes = await sales.scan_watch("https://x.ch/sale", "page", 3, False)
    assert found == [] and "Edit the URL" in error and "url" not in changes


async def test_blocked_retries_with_browser(monkeypatch):
    async def scan(url, **kw):
        if not kw["render_js"]:
            raise FetchError("www.bergfreunde.ch refused the request (HTTP 403)", blocked=True, status=403)
        return [ITEM]
    monkeypatch.setattr(sales, "scan", scan)
    monkeypatch.setattr(sales, "browser_available", lambda: True)
    found, error, changes = await sales.scan_watch("https://www.bergfreunde.ch/sale/", "page", 3, False)
    assert found == [ITEM] and error == "" and changes["render_js"] is True and "real browser" in changes["note"]

    # without Playwright: say how to install it
    monkeypatch.setattr(sales, "browser_available", lambda: False)
    found, error, changes = await sales.scan_watch("https://www.bergfreunde.ch/sale/", "page", 3, False)
    assert found == [] and "403" in error and "uv sync --extra js" in error and not changes


async def test_empty_page_retries_with_browser(monkeypatch):
    async def scan(url, **kw):
        return [ITEM] if kw["render_js"] else []
    monkeypatch.setattr(sales, "scan", scan)
    monkeypatch.setattr(sales, "browser_available", lambda: True)
    found, error, changes = await sales.scan_watch("https://www.bergzeit.ch/sale/", "page", 3, False)
    assert found == [ITEM] and changes["render_js"] is True


async def test_old_preset_urls_are_migrated(monkeypatch):
    init_db()
    with session_scope() as s:
        w = SaleWatch(name="Bächli", url="https://www.baechli-bergsport.ch/de/sale", page_param="page")
        s.add(w)
        s.commit()
        wid = w.id
    seen = {}

    async def scan_watch(url, page_param, max_pages, render_js):
        seen.update(url=url, page_param=page_param)
        return [], "", {}
    monkeypatch.setattr(sales, "scan_watch", scan_watch)

    async def nothing(*a, **k):
        return 0
    monkeypatch.setattr(sales, "rate", nothing)
    monkeypatch.setattr(sales, "_alert", nothing)
    await sales.check_watch(wid)
    assert seen == {"url": "https://www.baechli-bergsport.ch/de/outlet/filter?Page=0", "page_param": "Page:0"}
    with session_scope() as s:
        assert s.get(SaleWatch, wid).url.endswith("/outlet/filter?Page=0")
