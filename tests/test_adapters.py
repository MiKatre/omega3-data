import json
from types import SimpleNamespace

import pytest

from omega import adapters, collect
from omega.composition import pack_size
from omega.http import Blocked, Http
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


def test_http_respects_retry_after_on_429(monkeypatch):
    sleeps = []
    monkeypatch.setattr("omega.http.time.sleep", sleeps.append)

    class FakeSession:
        def __init__(self):
            self.calls = 0

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(status_code=429, content=b"", headers={"Retry-After": "17"}, encoding="utf-8")
            return SimpleNamespace(status_code=200, content=b'{"products":[]}', headers={}, encoding="utf-8")

    h = Http(delay=0)
    h.sessions["shop.test"] = FakeSession()
    import threading
    h.locks["shop.test"] = threading.Lock()
    h.stats["shop.test"] = {"ok": 0, "blocked": 0, "error": 0}

    assert h.get("https://shop.test/products.json") == '{"products":[]}'
    assert 17 in sleeps


def test_http_caps_retry_after_and_raises_blocked(monkeypatch):
    sleeps = []
    monkeypatch.setattr("omega.http.time.sleep", sleeps.append)

    class Always429:
        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            return SimpleNamespace(status_code=429, content=b"", headers={"Retry-After": "999"}, encoding="utf-8")

    h = Http(delay=0)
    h.sessions["shop.test"] = Always429()
    import threading
    h.locks["shop.test"] = threading.Lock()
    h.stats["shop.test"] = {"ok": 0, "blocked": 0, "error": 0}

    with pytest.raises(Blocked):
        h.get("https://shop.test/products.json", retries=1)
    assert sleeps == [60, 60]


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


def test_parse_product_fills_missing_variant_price_from_html_selectors():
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


def test_parse_product_extracts_multivariant_jsonld_size_hints():
    html = """
    <html><head>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Omega-3 Cápsulas Blandas",
          "offers": [
            {"@type": "Offer", "price": 9.99, "priceCurrency": "EUR", "size": "90 cápsulas"},
            {"@type": "Offer", "price": 24.99, "priceCurrency": "EUR",
             "additionalProperty": [{"@type": "PropertyValue", "name": "Pack", "value": "270 cápsulas"}]},
            {"@type": "Offer", "price": 39.99, "priceCurrency": "EUR", "description": "540 cápsulas"}
          ]
        }
      </script>
    </head><body></body></html>
    """
    offers = adapters.page_offers({"id": "bulk-es"}, "https://www.bulk.com/es/products/omega-3", html)
    assert len(offers) == 3
    counts = [pack_size(o["variant_name"], o["product_name"])["count"] for o in offers]
    assert counts == [90, 270, 540]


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

