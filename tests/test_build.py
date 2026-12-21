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


def test_main_tallies_stats_after_carry_over_and_sets_site_products(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "runs").mkdir()
    raw_dir = tmp_path / ".cache" / "raw"
    raw_dir.mkdir(parents=True)

    # Previous run had a carried-over product from source "a" (with comp + ifos + comparable offer).
    prev_prod = product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)])
    prev_prod["id"] = "g_carried"
    prev_prod["ifos"] = {"id": "ifos-1"}
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": [prev_prod]}))
    (tmp_path / "runs" / "report.json").write_text(json.dumps({
        "sources": [
            {"id": "a", "status": "blocked", "offers": 0},
            {"id": "b", "status": "ok", "offers": 1},
        ]
    }))
    # Current run has 1 new offer from source "b" (different product).
    raw_offer = {
        "source": "b",
        "shop": "Shop b",
        "country": "ES",
        "url": "https://b.test/p",
        "product_name": "Other Omega 3 60 cápsulas",
        "variant_name": None,
        "brand": "Other",
        "gtin": "8400000000001",
        "price": 15.0,
        "available": True,
        "image": None,
        "fetched_at": now,
        "text": "Por 1 cápsula: 500 mg EPA y 250 mg DHA.",
    }
    (raw_dir / "b.jsonl").write_text(json.dumps(raw_offer) + "\n")

    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build, "RAW", raw_dir)

    assert build.main() == 0

    latest = json.loads((tmp_path / "data" / "latest.json").read_text())
    site = json.loads((tmp_path / "site" / "data.json").read_text())

    assert latest["stats"] == site["stats"]
    assert latest["stats"]["products"] == 2
    assert latest["stats"]["with_comp"] == 2
    assert latest["stats"]["comparable"] == 2
    assert latest["stats"]["ifos"] == 1
    assert latest["stats"]["offers"] == 2
    assert latest["stats"]["site_products"] == 2
    assert len(site["products"]) == 2


def test_export_site_drops_excluded_and_repairs_stale_false_blends(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    gummy_comp = {**COMP, "unit": "gummy"}
    items = [
        product(COMP, [offer("a", eur_per_g=0.4)]),
        {**product(COMP, [offer("a", eur_per_g=0.5, name="Humble+ Omega 3 60 capsules")]),
         "id": "g_false_blend", "name": "Humble+ Omega-3", "kind": "blend"},
        {**product(COMP, [offer("a", eur_per_g=0.55, name="Vegan Microalgae Omega 3 60 caps")]),
         "id": "g_false_blend_algae", "name": "BrandX Omega-3", "kind": "blend"},
        {**product(COMP, [
            offer("a", eur_per_g=0.2, url="https://shop.test/omega-3-60-gominolas"),
            offer("b", eur_per_g=0.6, url="https://shop.test/omega-3-60-caps"),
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
