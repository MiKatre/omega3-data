import json
from types import SimpleNamespace

import pytest

from omega import adapters
from omega.http import Blocked, Http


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


@pytest.mark.parametrize(
    "name, url, excluded",
    [
        # Gummies and chewables (title or URL slug)
        ("Omega-3 Alga jelly gummies", "https://www.naturitas.es/p/omega-3-alga-jelly-gummies-45-gominolas-norsan", True),
        ("Omega 3 kids (+3 años)", "https://www.naturitas.es/p/omega-3-kids-3-anos-60-gominolas-nordic-naturals", True),
        ("Children's DHA fresa", "https://www.naturitas.es/p/childrens-dha-fresa-360-comprimidos-masticables-nordic-naturals", True),
        ("Möllers Omega-3 P'tits Poissons", "https://www.pharma-gdd.com/fr/moller-s-omega-3-gummies", True),
        ("Norsan Omega-3 Kids", "https://norsan.es/producto/omega-3-kids-jelly/", True),
        ("Omega 3 Gommes fruitées", "https://shop.test/omega-3-gommes", True),
        # Pet paths
        ("Pelaje radiante omega 3", "https://www.naturitas.es/p/hogar/mascotas/suplementos-para-mascotas/pelaje-radiante-omega-3-60-perlas-wild-balance", True),
        ("Omega-3 Support", "https://www.naturitas.es/p/hogar/mascotas/suplementos-para-mascotas/omega-3-support-180-perlas-now-pets", True),
        # Mixed-omega blends
        ("HSN Omega 3-6-9 1000mg", "https://www.dosfarma.com/hsn-omega-3-6-9-1000mg-120-perlas.html", True),
        ("Lamberts Omega-3,6,9+ Vitamine D3", "https://www.docmorris.fr/fr/lamberts-omega-3-6-9-vitamine-d3-120-capsules/p-66142", True),
        ("Solaray Super Omega 3-7-9", "https://www.atida.com/es-es/solaray-super-omega-3-7-9-20-perlas", True),
        ("Pharma Nord ActiveComplex Omega 3&6", "https://www.atida.fr/pharma-nord-activecomplex-omega-3-6-boite-de-60-capsules.html", True),
        ("Estado Puro Omega 3 TG Omega 6", "https://www.atida.com/es-es/estado-puro-omega-3-tg-omega-6-100-perlas", True),
        ("Omega 369 Terra Verda", "https://www.herbolarionavarro.es/omega-369-60-perlas-terra-verda", True),
        ("Pinisan Nutranature Omega 3-6-9", "https://www.farmaciasdirect.com/products/pinisan-omega-3-6-y-9-60-perlas", True),
        ("Vitae Equazen Omega-3 y 6", "https://www.dosfarma.com/vitae-equazen-omega-3-y-6-apoyo-al-desarrollo-cognitivo-2x180-capsulas.html", True),
        # Co-active formulas
        ("Inovance Q10 Omega 3", "https://www.promofarma.com/es/inovance-q10-omega-3-60-perlas/p-131878", True),
        ("Farma Dorsch Sambhala 250 mg de DHA y Q10", "https://www.atida.com/es-es/farma-dorsch-sambhala-250-mg-de-dha-y-q10-30-capsulas", True),
        ("Solaray Levure de Riz Rouge Plus CoQ-10 et Oméga 3", "https://www.atida.fr/solaray-levure-de-riz-rouge-plus-coq-10-et-omega-3-lot-de-2-60-gelules.html", True),
        ("Eglé Docovision DHA + Astaxantina", "https://www.promofarma.com/es/egle-docovision-dha-astaxantina-60caps/p-303021", True),
        # Positive controls (must NOT be excluded)
        ("Norsan Omega-3 Total 120 capsules", "https://norsan.es/producto/omega-3-total-capsulas/", False),
        ("Möller's Aceite de Hígado de Bacalao 250ml", "https://shop.test/mollers-aceite-higado-bacalao-250ml", False),
        ("Arkopharma Arkogélules Oméga 3 60caps", "https://www.docmorris.fr/fr/arkopharma-arkogelules-omega-3-60caps/p-185871", False),
        ("Jellybell Dha Vital", "https://www.docmorris.fr/fr/jellybell-dha-vital-60-perles/p-491809", False),
        ("Ceto3 omega 11 y omega 3", "https://www.naturitas.es/p/suplementos/acidos-grasos-y-omegas/aceite-de-pescado/ceto3-omega-11-y-omega-3-120-perlas-bioserum", False),
        ("Norsan Omega-3 Vegano Aceite", "https://norsan.es/producto/omega-3-vegano-aceite/", False),
    ],
)
def test_is_excluded_title_and_url(name, url, excluded):
    assert adapters.is_excluded(name, url) is excluded
