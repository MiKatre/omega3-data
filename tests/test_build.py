import json
from datetime import datetime, timezone

from omega import build

COMP = {"epa": 400, "dha": 200, "total": 600, "unit": "capsule", "confidence": "high", "method": "table"}


def offer(source, **kw):
    return {"shop": f"Shop {source}", "source": source, "country": "ES", "url": f"https://{source}.test/p",
            "price": 10, "count": 60, "unit": "capsule", "available": True, "fetched_at": None, **kw}


def product(comp, offers):
    return {"id": "g1", "name": "Brand Omega 3", "brand": "Brand", "kind": "fish", "form": None,
            "certs": [], "gtin": "1", "totox_claim": None, "ifos": None, "comp": comp, "offers": offers}


def site_input(products):
    return {"generated_at": "now", "stats": {}, "products": products}


def test_carry_over_keeps_composition_for_priced_offers(tmp_path, monkeypatch):
    # The failed source's page held the composition; this run only a comp-less listing remains.
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    prev = {"products": [product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)])]}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)
    products = [product(None, [offer("b")])]
    report = {"sources": [{"id": "a", "offers": 0}, {"id": "b", "offers": 1}]}

    assert build.carry_over(products, report) == {"a": 1}
    assert products[0]["comp"] == COMP
    assert products[0]["best_eur_per_g"] == 0.5
    assert build.export_site(site_input(products)) == 1


def test_export_site_skips_priced_product_without_composition(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    assert build.export_site(site_input([product(None, [offer("a", eur_per_g=0.5)])])) == 0
    assert "g1" in capsys.readouterr().err


def test_offer_record_parses_url_slug_before_pack_from_text():
    raw = {
        "source": "naturitas",
        "shop": "Naturitas",
        "country": "ES",
        "url": "https://www.naturitas.es/p/suplementos/aceite-de-krill/aceite-de-krill-20-capsulas-sanon",
        "product_name": "Aceite de Krill",
        "variant_name": None,
        "brand": None,
        "gtin": None,
        "price": 12.95,
        "available": True,
        "image": None,
        "fetched_at": None,
        "text": "También te puede interesar: 60 cápsulas, 60 cápsulas, 60 cápsulas. Por cápsula: EPA 60 mg, DHA 30 mg.",
    }
    rec = build.offer_record(raw, [])
    assert rec["pack"]["count"] == 20
    assert rec["pack"]["unit"] == "capsule"


def test_offer_record_preserves_explicit_title_pack_over_url_slug():
    raw = {
        "source": "atida",
        "shop": "Atida",
        "country": "ES",
        "url": "https://www.atida.com/es-es/enerzona-omega-3-rx-240-capsulas-60-capsulas-de-regalo",
        "product_name": "Enerzona Omega 3 Rx 210 Cápsulas + 60 Cápsulas de REGALO",
        "variant_name": None,
        "brand": "Enerzona",
        "gtin": "8007640983986",
        "price": 78.99,
        "available": True,
        "image": None,
        "fetched_at": None,
        "text": "Por cápsula: EPA 400 mg, DHA 200 mg.",
    }
    rec = build.offer_record(raw, [])
    assert rec["pack"]["count"] == 270


def test_brandless_generic_skus_stay_separate_in_brand_family_and_product_key():
    a = {
        "id": "nnaturitas:aceite-de-krill-20-capsulas-sanon:20",
        "name": "Aceite de Krill",
        "base_name": "Aceite de Krill",
        "brand": None,
        "gtin": None,
        "source": "naturitas",
        "url": "https://www.naturitas.es/p/aceite-de-krill-20-capsulas-sanon",
        "kind": "krill",
        "pack": {"count": 20, "unit": "capsule"},
        "comp": {"epa": 60, "dha": 30, "total": 90, "unit": "capsule", "confidence": "high", "method": "t"},
    }
    b = {
        "id": "nnaturitas:aceite-de-krill-20-capsulas-zentrum:20",
        "name": "Aceite de Krill",
        "base_name": "Aceite de Krill",
        "brand": None,
        "gtin": None,
        "source": "naturitas",
        "url": "https://www.naturitas.es/p/aceite-de-krill-20-capsulas-zentrum",
        "kind": "krill",
        "pack": {"count": 20, "unit": "capsule"},
        "comp": {"epa": 60, "dha": 30, "total": 90, "unit": "capsule", "confidence": "high", "method": "t"},
    }
    assert build.brand_key(a) == ""
    assert build.brand_key({"brand": None, "name": "Krill Aid"}) == ""
    assert build.brand_key({"brand": "Natural Health", "name": "Omega 3"}) == "naturalhealth"
    assert build.family_key(a) != build.family_key(b)
    assert build.product_key(a) != build.product_key(b)


def test_export_site_recomputes_eur_per_g_and_deduplicates_urls(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    p1 = {
        "id": "g1", "name": "Arkopharma Arkogélules Huile de Foie de Morue",
        "brand": "Arkopharma", "kind": "cod_liver", "form": None, "certs": [], "gtin": "1",
        "totox_claim": None, "ifos": None,
        "comp": {"epa": 35, "dha": 35, "total": 70.0, "unit": "capsule", "confidence": "high", "method": "t"},
        "offers": [
            offer("a", url="https://shop.test/p/", price=14.0, count=200, eur_per_g=1.0),
            # Duplicate canonical URL (no trailing slash) with worse/stale price.
            offer("a", url="https://shop.test/p", price=14.0, count=200, eur_per_g=1.9),
        ],
    }
    p2 = {
        "id": "g2", "name": "Arkopharma Arkogélules Huile de Foie de Morue 60",
        "brand": "Arkopharma", "kind": "cod_liver", "form": None, "certs": [], "gtin": "2",
        "totox_claim": None, "ifos": None,
        # Slightly different total in the same rounding bucket (70 vs 72) and lower confidence.
        "comp": {"epa": 36, "dha": 36, "total": 72.0, "unit": "capsule", "confidence": "medium", "method": "t"},
        "offers": [
            offer("b", url="https://shop2.test/p", price=8.4, count=60, eur_per_g=1.9444),
        ],
    }
    assert build.export_site(site_input([p1, p2])) == 1
    data = json.loads((tmp_path / "site" / "data.json").read_text())
    row = data["products"][0]
    assert row["total"] == 70.0
    assert len(row["offers"]) == 2
    by_url = {o["url"]: o for o in row["offers"]}
    assert by_url["https://shop.test/p/"]["eur_per_g"] == 1.0
    # Recomputed from canonical total=70.0: 8.4 / (60 * 70 / 1000) = 2.0
    assert by_url["https://shop2.test/p"]["eur_per_g"] == 2.0


def test_dedup_offers_by_url_keeps_best_offer():
    o1 = {"url": "https://shop.test/p/", "available": True, "pack": {"count": 60, "unit": "capsule"},
          "price": 8.8, "comp": COMP}
    o2 = {"url": "https://shop.test/p", "available": True, "pack": {"count": 180, "unit": "capsule"},
          "price": 22.6, "comp": COMP}
    deduped = build.dedup_offers_by_url([o1, o2])
    assert len(deduped) == 1
    assert deduped[0]["pack"]["count"] == 180


def test_export_site_drops_excluded_and_repairs_stale_false_blends(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    gummy_comp = {**COMP, "unit": "gummy"}
    items = [
        product(COMP, [offer("a", price=14.4, eur_per_g=0.4)]),
        {**product(COMP, [offer("a", price=18.0, eur_per_g=0.5, name="Humble+ Omega 3 60 capsules")]),
         "id": "g_false_blend", "name": "Humble+ Omega-3", "kind": "blend"},
        {**product(COMP, [offer("a", price=19.8, eur_per_g=0.55, name="Vegan Microalgae Omega 3 60 caps")]),
         "id": "g_false_blend_algae", "name": "BrandX Omega-3", "kind": "blend"},
        {**product(COMP, [
            offer("a", price=7.2, eur_per_g=0.2, url="https://shop.test/omega-3-60-gominolas"),
            offer("b", price=21.6, eur_per_g=0.6, url="https://shop.test/omega-3-60-caps"),
        ]), "id": "g_partial", "name": "Mixed Format Omega 3"},
        {**product(gummy_comp, [offer("a", eur_per_g=0.8, unit="gummy")]), "id": "g_gummy", "name": "Omega-3 Kids"},
        {**product(COMP, [offer("a", eur_per_g=0.6)]), "id": "g_blend", "name": "Omega 3-6-9", "kind": "blend"},
        {**product(COMP, [offer("a", eur_per_g=0.7, url="https://shop.test/hogar/mascotas/omega-3")]),
         "id": "g_pet", "name": "Pelaje radiante omega 3"},
        {**product(COMP, [offer("a", eur_per_g=0.9)]), "id": "g_q10", "name": "Inovance Q10 Omega 3"},
    ]
    assert build.export_site(site_input(items)) == 4
    out = json.loads((tmp_path / "site" / "data.json").read_text())
    assert [(p["id"], p["kind"]) for p in out["products"]] == [
        ("g1", "fish"),
        ("g_false_blend", "fish"),
        ("g_false_blend_algae", "algae"),
        ("g_partial", "fish"),
    ]
    partial = next(p for p in out["products"] if p["id"] == "g_partial")
    assert len(partial["offers"]) == 1 and partial["offers"][0]["eur_per_g"] == 0.6


def test_carry_over_drops_excluded_products_and_offers(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    gummy_comp = {**COMP, "unit": "gummy"}
    prev = {
        "products": [
            product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)]),
            {**product(gummy_comp, [offer("a", eur_per_g=0.8, unit="gummy", fetched_at=now)]),
             "id": "g_gummy", "name": "Omega-3 P'tits Poissons"},
            {**product(COMP, [offer("a", eur_per_g=0.6, fetched_at=now)]),
             "id": "g_blend", "name": "Solgar Omega 3-6-9", "kind": "blend"},
            {**product(COMP, [offer("a", eur_per_g=0.7, fetched_at=now,
                                    url="https://www.naturitas.es/p/mascotas/omega-3")]),
             "id": "g_pet", "name": "Omega-3 Support"},
        ]
    }
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)
    products = []
    report = {"sources": [{"id": "a", "offers": 0}]}

    assert build.carry_over(products, report) == {"a": 1}
    assert [p["id"] for p in products] == ["g1"]
