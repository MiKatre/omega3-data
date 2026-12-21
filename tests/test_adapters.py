import json
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

from omega import adapters, collect
from omega.browser import Browser
from omega.http import Blocked, FetchError, Http


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url, *, accept=None, retries=2, binary=False, allow_404=False):
        if url not in self.responses:
            if allow_404:
                return None
            raise AssertionError(f"unexpected url: {url}")
        val = self.responses[url]
        return json.dumps(val) if not isinstance(val, str) else val


def test_woo_matches_short_description_and_expands_variations():
    base = "https://www.nutergia.es"
    http = FakeHttp({
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=1": [
            {
                "id": 14056,
                "name": "ERGY 3",
                "slug": "ergy-3",
                "permalink": f"{base}/producto/ergy-3/",
                "short_description": "<p>Aceite de pescado salvaje. Omega 3</p>",
                "description": "<p>Aporta omega-3, EPA y DHA</p>",
                "categories": [{"name": "Circulación"}],
                "prices": {"price": "1900", "currency_minor_unit": 2, "currency_code": "EUR"},
                "is_in_stock": True,
                "images": [{"src": f"{base}/img/ergy3.jpg"}],
                "variations": [{"id": 19880}, {"id": 19879}],
            },
            {
                "id": 999,
                "name": "Huile vierge de Cameline",
                "slug": "huile-cameline",
                "permalink": f"{base}/producto/cameline/",
                "short_description": "<p>Riche en oméga-3 ALA</p>",
                "description": "",
                "categories": [],
                "prices": {"price": "1500", "currency_minor_unit": 2, "currency_code": "EUR"},
                "is_in_stock": True,
                "variations": [],
            },
        ],
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=2": [],
        f"{base}/wp-json/wc/store/v1/products/19880": {
            "id": 19880,
            "variation": "presentacion: Bote de 60 perlas",
            "permalink": f"{base}/producto/ergy-3/?attribute_pa_presentacion=bote-de-60-perlas",
            "sku": "ERGY-3 60",
            "prices": {"price": "1900", "currency_minor_unit": 2, "currency_code": "EUR"},
            "is_in_stock": True,
            "images": [],
        },
        f"{base}/wp-json/wc/store/v1/products/19879": {
            "id": 19879,
            "variation": "presentacion: Bote de 180 perlas",
            "permalink": f"{base}/producto/ergy-3/?attribute_pa_presentacion=bote-de-180-perlas",
            "sku": "ERGY-3 180",
            "prices": {"price": "4150", "currency_minor_unit": 2, "currency_code": "EUR"},
            "is_in_stock": True,
            "images": [],
        },
    })

    offers = list(adapters.woo({"id": "nutergia-es", "base": base}, http, lambda *a: None))
    assert len(offers) == 2
    assert [(o["product_name"], o["variant_name"], o["price"]) for o in offers] == [
        ("ERGY 3", "Bote de 60 perlas", 19.0),
        ("ERGY 3", "Bote de 180 perlas", 41.5),
    ]
    assert offers[0]["image"] == f"{base}/img/ergy3.jpg"


def _make_http(session):
    h = Http(delay=0)
    h.sessions["shop.test"] = session
    h.locks["shop.test"] = threading.Lock()
    h.stats["shop.test"] = {"ok": 0, "blocked": 0, "error": 0}
    return h


@pytest.mark.parametrize("status", [403, 429])
def test_http_fails_fast_on_403_and_429(monkeypatch, status):
    sleeps = []
    monkeypatch.setattr("omega.http.time.sleep", sleeps.append)

    class RefusingSession:
        def __init__(self):
            self.calls = 0

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            self.calls += 1
            return SimpleNamespace(status_code=status, content=b"", headers={"Retry-After": "17"}, encoding="utf-8")

    session = RefusingSession()
    h = _make_http(session)

    with pytest.raises(Blocked):
        h.get("https://shop.test/products.json", retries=2)
    assert session.calls == 1
    assert sleeps == []
    assert h.stats["shop.test"]["blocked"] == 1


def test_http_no_trailing_sleep_on_503_and_500(monkeypatch):
    sleeps = []
    monkeypatch.setattr("omega.http.time.sleep", sleeps.append)

    class AlwaysStatus:
        def __init__(self, status, headers=None):
            self.status = status
            self.headers = headers or {}
            self.calls = 0

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            self.calls += 1
            return SimpleNamespace(status_code=self.status, content=b"", headers=self.headers, encoding="utf-8")

    s503 = AlwaysStatus(503, {"Retry-After": "999"})
    h503 = _make_http(s503)
    with pytest.raises(Blocked):
        h503.get("https://shop.test/products.json", retries=1)
    assert s503.calls == 2
    assert sleeps == [60]

    sleeps.clear()
    s500 = AlwaysStatus(500)
    h500 = _make_http(s500)
    with pytest.raises(FetchError):
        h500.get("https://shop.test/products.json", retries=1)
    assert s500.calls == 2
    assert sleeps == [3]


def test_shopify_uses_fetch_json_callback():
    base = "https://shop.test"
    payload = {
        "products": [
            {
                "title": "Omega 3 Epax",
                "handle": "omega-3-epax",
                "vendor": "TestBrand",
                "product_type": "Complément",
                "tags": ["omega-3"],
                "body_html": "<p>EPA 400mg DHA 300mg</p>",
                "variants": [{"title": "90 capsules", "price": "24.90", "available": True}],
                "images": [{"src": f"{base}/img/epax.jpg"}],
            }
        ]
    }
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return json.dumps(payload if url.endswith("page=1") else {"products": []})

    offers = list(adapters.shopify({"id": "shop", "base": base}, FakeHttp({}), lambda *a: None, fetch_json=fake_fetch))
    assert calls == [f"{base}/products.json?limit=250&page=1", f"{base}/products.json?limit=250&page=2"]
    assert len(offers) == 1
    assert offers[0]["product_name"] == "Omega 3 Epax"
    assert offers[0]["variant_name"] == "90 capsules"
    assert offers[0]["price"] == 24.9


def test_browser_get_raw_warms_origin_rewrites_www_and_detects_blocks():
    br = Browser(raw_delay=0)
    warmed = []
    fetches = []

    class FakePage:
        def __init__(self):
            self.origin = "about:blank"
            self.next_response = [200, '{"products":[]}']

        def evaluate(self, js, arg=None):
            if js == "location.origin":
                return self.origin
            fetches.append(arg)
            return self.next_response

    fake_page = FakePage()
    br.page = fake_page

    def fake_get(url, **kw):
        warmed.append(url)
        fake_page.origin = "https://www.shop.test"
        return "<html></html>"

    br.get = fake_get

    assert br.get_raw("https://shop.test/products.json?limit=250&page=1") == '{"products":[]}'
    assert br.get_raw("https://shop.test/products.json?limit=250&page=2") == '{"products":[]}'
    assert warmed == ["https://shop.test/"]
    assert fetches == [
        "https://www.shop.test/products.json?limit=250&page=1",
        "https://www.shop.test/products.json?limit=250&page=2",
    ]

    for status in (401, 403, 429):
        fake_page.next_response = [status, "blocked"]
        with pytest.raises(Blocked):
            br.get_raw("https://shop.test/products.json?limit=250&page=3")

    fake_page.next_response = [202, "  "]
    with pytest.raises(Blocked):
        br.get_raw("https://shop.test/products.json?limit=250&page=4")

    fake_page.next_response = [200, "<html><title>Just a moment...</title><body>cf-chl-opt</body></html>"]
    with pytest.raises(Blocked):
        br.get_raw("https://shop.test/products.json?limit=250&page=5")

    fake_page.next_response = [404, "not found"]
    with pytest.raises(FetchError):
        br.get_raw("https://shop.test/products.json?limit=250&page=6")


def test_browser_get_raw_uses_direct_goto_on_cross_tld_geo_redirect():
    br = Browser(raw_delay=0)
    warmed = []
    direct_gotos = []

    class FakeResp:
        def __init__(self, status, body):
            self.status = status
            self._body = body

        def text(self):
            return self._body

    class FakePage:
        def __init__(self):
            self.origin = "about:blank"

        def evaluate(self, js, arg=None):
            if js == "location.origin":
                return self.origin
            raise AssertionError("in-page fetch must not be used after cross-TLD geo-redirect")

        def goto(self, url, wait_until="domcontentloaded", timeout=45000):
            direct_gotos.append(url)
            return FakeResp(200, '{"products":[{"id":1}]}')

    fake_page = FakePage()
    br.page = fake_page

    def fake_get(url, **kw):
        warmed.append(url)
        fake_page.origin = "https://www.farmaciasdirect.es"
        return "<html></html>"

    br.get = fake_get

    u1 = "https://www.farmaciasdirect.com/products.json?limit=250&page=1"
    u2 = "https://www.farmaciasdirect.com/products.json?limit=250&page=2"
    assert br.get_raw(u1) == '{"products":[{"id":1}]}'
    assert br.get_raw(u2) == '{"products":[{"id":1}]}'
    assert warmed == ["https://www.farmaciasdirect.com/"]
    assert direct_gotos == [u1, u2]


def test_run_source_passes_browser_get_raw_for_shopify(monkeypatch, tmp_path):
    monkeypatch.setattr(collect, "RAW", tmp_path / "raw")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")

    seen = {}

    def fake_shopify(src, http, log, fetch_json=None):
        seen["fetch_json"] = fetch_json
        return iter([])

    monkeypatch.setattr(adapters, "shopify", fake_shopify)

    class FakeCache:
        def get(self, url):
            return None

        def put(self, url, html):
            pass

    class FakeBrowser:
        def get_raw(self, url):
            return '{"products":[]}'

    br = FakeBrowser()
    src = {"id": "shop", "name": "Shop", "country": "FR", "kind": "shopify", "base": "https://shop.test"}
    collect.run_source(src, FakeHttp({}), FakeCache(), browser=br)
    assert seen["fetch_json"] == br.get_raw

    collect.run_source(src, FakeHttp({}), FakeCache(), browser=None)
    assert seen["fetch_json"] is None


def test_browser_only_filter_includes_onatera_and_caps_budget(monkeypatch, tmp_path):
    (tmp_path / "runs").mkdir()
    catalog = {
        "sources": [
            {"id": "onatera", "name": "Onatera", "country": "FR", "kind": "algolia", "base": "https://onatera.test"},
            {"id": "easypara", "name": "Easypara", "country": "FR", "kind": "sitemap", "base": "https://easypara.test"},
            {"id": "zero-blocked", "name": "Zero", "country": "FR", "kind": "shopify", "base": "https://zero.test", "budget_s": 900},
            {"id": "empty-shop", "name": "Empty", "country": "FR", "kind": "shopify", "base": "https://empty.test"},
        ]
    }
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    prev_report = {
        "sources": [
            {"id": "onatera", "offers": 20, "pages": 0, "blocked": 4, "status": "blocked: product pages"},
            {"id": "easypara", "offers": 12, "pages": 12, "blocked": 1, "status": "ok"},
            {"id": "zero-blocked", "offers": 0, "pages": 0, "blocked": 3, "status": "blocked"},
            {"id": "empty-shop", "offers": 0, "pages": 1, "blocked": 0, "status": "empty"},
        ]
    }
    (tmp_path / "runs" / "report.json").write_text(json.dumps(prev_report))

    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")

    class DummyBrowser:
        def __init__(self, log=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    fake_mod = ModuleType("omega.browser")
    fake_mod.Browser = DummyBrowser
    monkeypatch.setitem(sys.modules, "omega.browser", fake_mod)

    ran = []

    def fake_run_source(src, http, cache, browser=None):
        ran.append((src["id"], src.get("budget_s"), browser is not None))
        return {"id": src["id"], "offers": 1, "blocked": 0, "status": "ok", "via": "browser"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)
    rc = collect.main(["--browser-only"])
    assert rc == 0
    assert ran == [("onatera", 300, True), ("zero-blocked", 300, True)]


def _product_group_html(h1, variants):
    ld = {
        "@context": "https://schema.org",
        "@type": "ProductGroup",
        "name": "ARKOPHARMA Arkogélules Oméga 3",
        "brand": {"@type": "Brand", "name": "Arkopharma"},
        "hasVariant": [
            {
                "@type": "Product",
                "name": v["name"],
                "gtin13": v["gtin"],
                "offers": {
                    "@type": "Offer",
                    "url": v["url"],
                    "price": v["price"],
                    "priceCurrency": "EUR",
                    "availability": "https://schema.org/InStock",
                },
            }
            for v in variants
        ],
    }
    return f"""<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head>
    <body><h1>{h1}</h1><p>Pour 4 capsules : EPA 400 mg, DHA 250 mg.</p></body></html>"""


def test_sitemap_deduplicates_product_group_siblings_preferring_canonical_page():
    u60 = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Boite-60-capsules/p/4/502/10273/"
    u180 = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Boite-180-capsules/p/4/502/10164/"
    ulot = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Lot-180-et-60/p/4/502/108632/"
    variants = [
        {"name": "Boîte 60 capsules", "gtin": "3578835503975", "url": u60, "price": "6.15"},
        {"name": "Boîte 180 capsules", "gtin": "3578835503976", "url": u180, "price": "16.17"},
        {"name": "Lot de 2", "gtin": "3578835503977", "url": ulot, "price": "16.17"},
    ]
    pages = {
        u60: _product_group_html("Arkogélules Oméga 3 Boîte de 60 capsules", variants),
        u180: _product_group_html("Arkogélules Oméga 3 Boîte de 180 capsules", variants),
        # ulot is NOT in the sitemap: should still be emitted once as fallback without wrong h1.
    }
    sitemap_xml = f"<urlset><url><loc>{u60}</loc></url><url><loc>{u180}</loc></url></urlset>"
    src = {
        "id": "parapharmacie-et-medicament",
        "base": "https://www.parapharmacie-et-medicament.com",
        "sitemaps": ["https://www.parapharmacie-et-medicament.com/sitemap.xml"],
    }

    offers = list(adapters.sitemap(
        src, None, lambda *a: None,
        fetch_page=lambda u: pages.get(u),
        fetch_xml=lambda u: sitemap_xml,
    ))
    by_url = {o["url"]: o for o in offers}
    assert len(offers) == 3
    assert set(by_url) == {u60, u180, ulot}
    assert by_url[u60]["h1"] == "Arkogélules Oméga 3 Boîte de 60 capsules"
    assert by_url[u180]["h1"] == "Arkogélules Oméga 3 Boîte de 180 capsules"
    assert by_url[ulot]["h1"] is None
