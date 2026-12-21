import json
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

from omega import adapters, collect
from omega.browser import Browser
from omega.composition import pack_size
from omega.http import Blocked, FetchError, Http
from omega.page import parse_product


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


def test_catalog_includes_pan_eu_and_cross_pipeline_shops():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    catalog = json.loads((root / "catalog.json").read_text())["sources"]
    by_id = {s["id"]: s for s in catalog}

    expected = {
        "226ers": ("ES", "shopify"),
        "bodyandfit": ("EU", "shopify"),
        "crown": ("ES", "shopify"),
        "eiyolab": ("FR", "shopify"),
        "esn": ("EU", "shopify"),
        "fitadium": ("FR", "listing"),
        "fitnessboutique": ("FR", "shopify"),
        "inshape": ("FR", "shopify"),
        "myprotein-fr": ("FR", "sitemap"),
        "nutri9": ("ES", "shopify"),
        "nutrimea": ("FR", "shopify"),
        "quamtrax": ("ES", "shopify"),
        "toutelanutrition": ("FR", "shopify"),
    }
    for sid, (country, kind) in expected.items():
        assert sid in by_id, f"missing {sid} in catalog.json"
        assert by_id[sid]["country"] == country
        assert by_id[sid]["kind"] == kind
        assert by_id[sid]["base"].startswith("https://")


def test_site_index_supports_eu_market_button_and_label():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html = (root / "site" / "index.html").read_text()
    assert 'data-v="EU"' in html
    assert 'c === "EU" ? "EU"' in html
    assert 'o.country === "ES" ? "Spain" : "France"' not in html
    assert 'r.best.country === "ES" ? "Spain" : "France"' not in html


@pytest.mark.parametrize(
    "name, url, excluded",
    [
        # Gummies and chewables (title or URL path)
        ("Omega-3 Alga jelly gummies", "https://www.naturitas.es/p/omega-3-alga-jelly-gummies-45-gominolas-norsan", True),
        ("Omega 3 kids (+3 años)", "https://www.naturitas.es/p/omega-3-kids-3-anos-60-gominolas-nordic-naturals", True),
        ("Children's DHA fresa", "https://www.naturitas.es/p/childrens-dha-fresa-360-comprimidos-masticables-nordic-naturals", True),
        ("Möllers Omega-3 P'tits Poissons", "https://www.easypara.fr/omega-3-36-p-tits-poissons-gelifies-sans-sucres-moller-s.html", True),
        ("Norsan Omega-3 Kids", "https://norsan.es/producto/omega-3-kids-jelly/", True),
        ("Omega 3 Gommes fruitées", "https://shop.test/omega-3-gommes", True),
        # Pet paths
        ("Pelaje radiante omega 3", "https://www.naturitas.es/p/hogar/mascotas/pelaje-radiante-omega-3-60-perlas", True),
        # Mixed-omega blends
        ("HSN Omega 3-6-9 1000mg", "https://www.dosfarma.com/hsn-omega-3-6-9-1000mg-120-perlas.html", True),
        ("Lamberts Omega-3,6,9+ Vitamine D3", "https://www.docmorris.fr/fr/lamberts-omega-3-6-9-vitamine-d3-120-capsules/p-66142", True),
        ("Solaray Super Omega 3-7-9", "https://www.atida.com/es-es/solaray-super-omega-3-7-9-20-perlas", True),
        ("Pharma Nord ActiveComplex Omega 3&6", "https://www.atida.fr/pharma-nord-activecomplex-omega-3-6-boite-de-60-capsules.html", True),
        ("Estado Puro Omega 3 TG Omega 6", "https://www.atida.com/es-es/estado-puro-omega-3-tg-omega-6-100-perlas", True),
        ("Omega 369 Terra Verda", "https://www.herbolarionavarro.es/omega-369-60-perlas-terra-verda", True),
        ("Vitae Equazen Omega-3 y 6", "https://www.dosfarma.com/vitae-equazen-omega-3-y-6-2x180-capsulas.html", True),
        # Co-active formulas
        ("Inovance Q10 Omega 3", "https://www.promofarma.com/es/inovance-q10-omega-3-60-perlas/p-131878", True),
        ("Zenement FertiZen Hombre Ubiquinol DHA", "https://www.atida.com/es-es/zenement-fertizen-hombre-ubiquinol-dha", True),
        ("Solaray Levure de Riz Rouge Plus CoQ-10 et Oméga 3", "https://www.atida.fr/solaray-levure-de-riz-rouge-coq-10.html", True),
        ("Levadura de arroz rojo + Omega 3", "https://shop.test/levadura-arroz-rojo-omega-3", True),
        ("Marnys Omega 3, 6, 7, 9", "https://shop.test/marnys-omega", True),
        ("Kal Ultra Oméga 3.6.9", "https://shop.test/kal-ultra-omega", True),
        ("Omega", "https://www.dosfarma.com/vitae-equazen-omega-3-y-6-capsulas.html", True),
        ("Eglé Docovision DHA + Astaxantina", "https://www.promofarma.com/es/egle-docovision-dha-astaxantina-60caps/p-303021", True),
        # Positive controls (must NOT be excluded)
        ("Norsan Omega-3 Total 120 capsules", "https://norsan.es/producto/omega-3-total-capsulas/", False),
        ("Arkopharma Arkogélules Oméga 3 60caps", "https://www.docmorris.fr/fr/arkopharma-arkogelules-omega-3-60caps/p-185871", False),
        ("Omega 3 Pack", "https://shop.test/omega-3-6-unidades", False),
        ("Mednat Omega 3 TG", "https://www.promofarma.com/es/mednat-omega-3-tg/p-770369", False),
        ("Jellybell Dha Vital", "https://www.docmorris.fr/fr/jellybell-dha-vital-60-perles/p-491809", False),
        ("Antarkrill con astaxantina", "https://www.naturitas.es/p/antarkrill-60-capsulas-bioserum", False),
        ("Aceite de súper krill", "https://www.naturitas.es/p/aceite-de-krill-antartico-con-astaxantina-30-perlas", False),
    ],
)
def test_is_excluded_title_and_url(name, url, excluded):
    assert adapters.is_excluded(name, url) is excluded


def test_woo_price_rejects_non_positive_and_falls_back():
    assert adapters._woo_price({"price": "0", "regular_price": "0", "currency_minor_unit": 2}) == (None, "EUR")
    assert adapters._woo_price({"price": "0", "regular_price": "1950", "currency_minor_unit": 2}) == (19.5, "EUR")
    assert adapters._woo_price(
        {"price": "", "price_range": {"min_amount": "1500", "max_amount": "2500"}, "currency_minor_unit": 2}
    ) == (15.0, "EUR")


def test_woo_appends_attributes_and_normalizes_zero_price():
    base = "https://shop.test"
    http = FakeHttp({
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=1": [
            {
                "id": 1,
                "name": "Equazen Omega 3",
                "slug": "equazen-omega-3",
                "permalink": f"{base}/producto/equazen/",
                "short_description": "<p>Omega 3 EPA y DHA</p>",
                "description": "",
                "categories": [],
                "attributes": [{"name": "Formato", "terms": [{"name": "60 cápsulas"}]}],
                "prices": {"price": "0", "regular_price": "0", "currency_minor_unit": 2, "currency_code": "EUR"},
                "is_in_stock": True,
                "images": [],
                "variations": [],
            }
        ],
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=2": [],
    })
    offers = list(adapters.woo({"id": "vitae", "base": base}, http, lambda *a: None))
    assert len(offers) == 1
    assert offers[0]["price"] is None
    assert "Formato: 60 cápsulas" in offers[0]["text"]


def test_parse_product_fallback_price_and_multivariant_safety():
    # Single unpriced variant falls back to WooCommerce sale price
    html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "Product", "name": "Omega 3 60 cápsulas", "offers": {"@type": "Offer", "price": "0", "priceCurrency": "EUR"}}
      </script>
    </head><body>
      <div class="summary"><p class="price"><del><span class="woocommerce-Price-amount">25,00€</span></del>
      <ins><span class="woocommerce-Price-amount">19,90€</span></ins></p></div>
    </body></html>
    """
    rec = parse_product(html, "https://shop.test/p")
    assert len(rec["variants"]) == 1
    assert rec["variants"][0]["price"] == 19.9

    # Multi-variant with one priced and one unpriced must NOT stamp page price onto unpriced variant
    multi_html = """
    <html><head>
      <meta property="product:price:amount" content="15.00">
      <script type="application/ld+json">
        {"@type": "Product", "name": "Omega 3", "offers": [
          {"@type": "Offer", "name": "60 caps", "price": "15.00", "priceCurrency": "EUR"},
          {"@type": "Offer", "name": "180 caps", "price": "0", "priceCurrency": "EUR"}
        ]}
      </script>
    </head><body></body></html>
    """
    mrec = parse_product(multi_html, "https://shop.test/p2")
    assert [v["price"] for v in mrec["variants"]] == [15.0, None]


    # Multi-variant with all unpriced must NOT stamp single page price onto every variant
    all_zero_html = """
    <html><head>
      <meta property="product:price:amount" content="15.00">
      <script type="application/ld+json">
        {"@type": "Product", "name": "Omega 3", "offers": [
          {"@type": "Offer", "name": "60 caps", "price": "0", "priceCurrency": "EUR"},
          {"@type": "Offer", "name": "180 caps", "price": "0", "priceCurrency": "EUR"}
        ]}
      </script>
    </head><body></body></html>
    """
    zrec = parse_product(all_zero_html, "https://shop.test/p3")
    assert [v["price"] for v in zrec["variants"]] == [None, None]


def test_parse_product_extracts_multivariant_size_hints_and_ignores_non_size_props():
    long_desc = "Aceite de pescado ultrapurificado " * 10
    html = f"""
    <html><head>
      <script type="application/ld+json">
        {{
          "@type": "Product",
          "name": "Omega-3 Cápsulas Blandas",
          "additionalProperty": [
            {{"@type": "PropertyValue", "name": "ingredients", "value": "Aceite de linaza y vitamina E"}}
          ],
          "offers": [
            {{"@type": "Offer", "price": 9.99, "priceCurrency": "EUR", "size": "90 cápsulas", "description": "{long_desc}"}},
            {{"@type": "Offer", "price": 24.99, "priceCurrency": "EUR",
             "additionalProperty": [{{"@type": "PropertyValue", "name": "Pack", "value": "270 cápsulas"}}]}},
            {{"@type": "Offer", "price": 39.99, "priceCurrency": "EUR", "description": "540 cápsulas"}}
          ]
        }}
      </script>
    </head><body></body></html>
    """
    offers = adapters.page_offers({"id": "bulk-es"}, "https://www.bulk.com/es/products/omega-3", html)
    assert [pack_size(o["variant_name"], o["product_name"])["count"] for o in offers] == [90, 270, 540]
    assert all("linaza" not in (o["variant_name"] or "") for o in offers)
    assert "ultrapurificado" not in (offers[0]["variant_name"] or "")


def test_collect_falls_back_to_page_price_when_feed_price_is_none(tmp_path, monkeypatch):
    base = "https://shop.test"
    p_url = f"{base}/producto/omega-3/"
    http = FakeHttp({
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=1": [
            {
                "id": 1,
                "name": "Omega 3 60 cápsulas",
                "slug": "omega-3",
                "permalink": p_url,
                "short_description": "<p>Omega 3</p>",
                "description": "",
                "categories": [],
                "prices": {"price": "0", "currency_minor_unit": 2, "currency_code": "EUR"},
                "is_in_stock": True,
                "images": [],
                "variations": [],
            }
        ],
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=2": [],
        p_url: '<html><head><meta property="product:price:amount" content="18.50"></head><body>Omega 3</body></html>',
    })
    monkeypatch.setattr(collect, "RAW", tmp_path / "raw")
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")
    src = {"id": "testshop", "name": "TestShop", "country": "ES", "kind": "woo", "base": base}
    collect.run_source(src, http, collect.PageCache(0))
    rows = [json.loads(line) for line in (tmp_path / "raw" / "testshop.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["price"] == 18.5


def test_sitemap_deduplicates_product_group_siblings_preferring_canonical_page():
    def pg_html(h1, variants):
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
        return f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><h1>{h1}</h1></body></html>'

    u60 = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Boite-60-capsules/p/4/502/10273/"
    u180 = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Boite-180-capsules/p/4/502/10164/"
    ulot = "https://www.parapharmacie-et-medicament.com/ARKOPHARMA-Omega-3-Lot-180-et-60/p/4/502/108632/"
    variants = [
        {"name": "Boîte 60 capsules", "gtin": "3578835503975", "url": u60, "price": "6.15"},
        {"name": "Boîte 180 capsules", "gtin": "3578835503976", "url": u180, "price": "16.17"},
        {"name": "Lot de 2", "gtin": "3578835503977", "url": ulot, "price": "16.17"},
    ]
    pages = {
        u60: pg_html("Arkogélules Oméga 3 Boîte de 60 capsules", variants),
        u180: pg_html("Arkogélules Oméga 3 Boîte de 180 capsules", variants),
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


def test_crawl_pages_preserves_multiple_variants_on_non_canonical_url():
    u_apex = "https://shop.test/products/omega-3"
    u_www = "https://www.shop.test/products/omega-3"
    ld = {
        "@context": "https://schema.org",
        "@type": "ProductGroup",
        "name": "Shop Omega 3",
        "offers": {"@type": "Offer", "url": u_www},  # unpriced ghost parent
        "hasVariant": [
            {"@type": "Product", "name": "60 capsules", "offers": {"@type": "Offer", "url": u_www, "price": "10.00", "priceCurrency": "EUR"}},
            {"@type": "Product", "name": "180 capsules", "offers": {"@type": "Offer", "url": u_www, "price": "25.00", "priceCurrency": "EUR"}},
        ],
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><h1>Shop Omega 3</h1></body></html>'
    offers = list(adapters.urls({"id": "shop", "urls": [u_apex]}, None, lambda *a: None, fetch_page=lambda u: html))
    assert len(offers) == 2
    assert {o["price"] for o in offers} == {10.0, 25.0}


def test_parse_product_survives_deeply_nested_jsonld_and_preserves_meta_fallback():
    from omega import page

    input_loads_depth = "[" * 1200 + "]" * 1200
    html_loads = (
        f'<html><head>'
        f'<meta property="og:title" content="Fallback Omega 3">'
        f'<meta property="product:price:currency" content="EUR">'
        f'<script type="application/ld+json">{input_loads_depth}</script>'
        f'</head><body><span itemprop="price" content="14.90">14,90€</span></body></html>'
    )
    rec = parse_product(html_loads, "https://shop.test/deep-array")
    assert isinstance(rec, dict)
    assert rec["name"] == "Fallback Omega 3"
    assert len(rec["variants"]) == 1
    assert rec["variants"][0]["price"] == 14.9

    input_walk_depth = ('{"@graph":' * 995) + "{}" + ("}" * 995)
    html_walk = f'<html><head><script type="application/ld+json">{input_walk_depth}</script></head><body><h1>Graph</h1></body></html>'
    rec_walk = parse_product(html_walk, "https://shop.test/deep-graph")
    assert isinstance(rec_walk, dict)
    assert rec_walk["name"] == "Graph"

    input_offers_depth = '{"@type": "Product", "name": "Nested Offers", "offers": ' + ('{"offers": ' * 995) + "{}" + ("}" * 995) + "}"
    html_offers = f'<html><head><script type="application/ld+json">{input_offers_depth}</script></head><body></body></html>'
    rec_offers = parse_product(html_offers, "https://shop.test/deep-offers")
    assert isinstance(rec_offers, dict)

    # Also exercise _walk and _offers directly with in-memory depth-995 dicts.
    deep_graph = {}
    cur = deep_graph
    for _ in range(995):
        nxt = {}
        cur["@graph"] = nxt
        cur = nxt
    assert len(list(page._walk(deep_graph))) == page.MAX_JSONLD_DEPTH + 1

    deep_offers = {}
    cur = deep_offers
    for _ in range(995):
        nxt = {}
        cur["offers"] = nxt
        cur = nxt
    assert page._offers(deep_offers) == []


def test_parse_product_guards_malformed_types_price_spec_and_empty_image():
    input_bad_type = '{"@type": 123, "name": "Omega 3"}'
    html_bad_type = f'<html><head><script type="application/ld+json">{input_bad_type}</script></head><body><h1>Omega 3</h1></body></html>'
    rec = parse_product(html_bad_type, "https://shop.test/bad-type")
    assert isinstance(rec, dict)
    assert rec["name"] == "Omega 3"

    malformed_product = {
        "@type": ["Product", 123, {"unexpected": True}, None],
        "name": "Omega 3 Pure",
        "image": [],
        "offers": {
            "@type": "Offer",
            "priceCurrency": "EUR",
            "priceSpecification": [None, "invalid", 42, {"price": "19.90"}],
        },
    }
    html_malformed = f'<html><head><script type="application/ld+json">{json.dumps(malformed_product)}</script></head><body></body></html>'
    rec2 = parse_product(html_malformed, "https://shop.test/malformed-fields")
    assert isinstance(rec2, dict)
    assert rec2["name"] == "Omega 3 Pure"
    assert rec2["image"] is None
    assert len(rec2["variants"]) == 1
    assert rec2["variants"][0]["price"] == 19.9


def test_collect_run_source_survives_malformed_page_and_uses_saved_fallback(tmp_path, monkeypatch):
    import concurrent.futures as cf

    base = "https://shop.test"
    p_url = f"{base}/products/omega-3"
    deep_html = (
        '<html><head><script type="application/ld+json">'
        + ("[" * 1200 + "]" * 1200)
        + "</script></head><body>Omega 3</body></html>"
    )
    payload = {
        "products": [
            {
                "title": "Omega 3 Epax",
                "handle": "omega-3",
                "vendor": "TestBrand",
                "product_type": "Supplement",
                "tags": ["omega-3"],
                "body_html": "<p>EPA 400mg DHA 300mg</p>",
                "variants": [{"title": "90 capsules", "price": "24.90", "available": True}],
                "images": [],
            }
        ]
    }
    http = FakeHttp({
        f"{base}/products.json?limit=250&page=1": payload,
        f"{base}/products.json?limit=250&page=2": {"products": []},
        p_url: deep_html,
    })

    raw_dir = tmp_path / "raw"
    page_text_dir = tmp_path / "page_text"
    page_text_dir.mkdir(parents=True)
    (page_text_dir / "shop1.json").write_text(
        json.dumps({p_url: {"gtin": "1234567890123", "brand": "CachedBrand", "text": "EPA 500mg DHA 250mg"}})
    )
    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    monkeypatch.setattr(collect, "PAGE_TEXT", page_text_dir)

    src = {"id": "shop1", "name": "Shop 1", "country": "ES", "kind": "shopify", "base": base}
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(lambda s: collect.run_source(s, http, collect.PageCache(0)), [src]))
    assert results[0]["offers"] == 1
    assert results[0]["status"] == "ok"

    # Also verify unexpected exceptions inside adapters.page_offers are isolated and fall back to saved page_text.
    def boom_page_offers(src, url, html):
        raise RuntimeError("unexpected parser crash")

    monkeypatch.setattr(adapters, "page_offers", boom_page_offers)
    st = collect.run_source(src, http, collect.PageCache(0))
    assert st["offers"] == 1
    assert st["errors"] == 1
    assert st["status"] == "ok"
    rows = [json.loads(line) for line in (raw_dir / "shop1.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["gtin"] == "1234567890123"
    assert "EPA 500mg DHA 250mg" in rows[0]["text"]


def test_collect_main_isolates_unexpected_run_source_exception(tmp_path, monkeypatch):
    catalog = {
        "sources": [
            {"id": "bad-src", "name": "Bad", "country": "ES", "kind": "urls"},
            {"id": "good-src", "name": "Good", "country": "ES", "kind": "urls"},
        ]
    }
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")

    def fake_run_source(src, http, cache, browser=None):
        if src["id"] == "bad-src":
            raise RuntimeError("boom in worker")
        return {"id": src["id"], "pages": 1, "blocked": 0, "errors": 0, "offers": 3, "status": "ok", "via": "http"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)
    rc = collect.main(["--no-browser", "--workers", "2"])
    assert rc == 0
    report = json.loads((tmp_path / "runs" / "report.json").read_text())
    by_id = {s["id"]: s for s in report["sources"]}
    assert by_id["good-src"]["offers"] == 3
    assert by_id["bad-src"]["offers"] == 0
    assert by_id["bad-src"]["errors"] == 1
    assert "RuntimeError" in by_id["bad-src"]["status"]

