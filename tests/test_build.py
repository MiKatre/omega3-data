import json
from datetime import datetime, timedelta, timezone

from omega import build

COMP = {"epa": 400, "dha": 200, "total": 600, "unit": "capsule", "confidence": "high", "method": "table"}


def offer(source, **kw):
    return {"shop": f"Shop {source}", "source": source, "country": "ES", "url": f"https://{source}.test/p",
            "price": 10, "count": 60, "unit": "capsule", "available": True, "fetched_at": None, **kw}


def product(comp, offers, pid="g1"):
    return {"id": pid, "name": f"Brand Omega 3 {pid}", "brand": "Brand", "kind": "fish", "form": None,
            "certs": [], "gtin": pid, "totox_claim": None, "ifos": None, "comp": comp, "offers": offers}


def site_input(products):
    return {"generated_at": "now", "stats": {}, "products": products}


def _bulevip_products(count, fetched_at, prefix="b"):
    return [
        product(
            COMP,
            [offer("bulevip", url=f"https://bulevip.test/{prefix}{i}", eur_per_g=0.5, fetched_at=fetched_at)],
            pid=f"bv-{i}",
        )
        for i in range(count)
    ]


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


def test_carry_over_on_partial_status_replaces_remnant_without_duplicates(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    prev = {"products": _bulevip_products(37, now)}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _bulevip_products(3, now, prefix="partial-")
    report = {"sources": [{"id": "bulevip", "status": "partial", "offers": 3}]}

    carried = build.carry_over(products, report)
    assert carried == {"bulevip": 37}
    bulevip_offers = [o for g in products for o in g["offers"] if o["source"] == "bulevip"]
    assert len(bulevip_offers) == 37
    assert all("partial-" not in o["url"] for o in bulevip_offers)
    assert build.export_site(site_input(products)) >= 1


def test_carry_over_on_offer_drop_over_40_percent(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    prev = {"products": _bulevip_products(37, now)}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _bulevip_products(20, now, prefix="drop-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 20}]}

    carried = build.carry_over(products, report)
    assert carried == {"bulevip": 37}
    assert report["sources"][0]["status"] == "partial"
    assert sum(len(g["offers"]) for g in products) == 37


def test_carry_over_does_not_trigger_at_exact_40_percent_drop(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    prev = {"products": _bulevip_products(10, now)}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _bulevip_products(6, now, prefix="fresh-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 6}]}

    assert build.carry_over(products, report) == {}
    assert report["sources"][0]["status"] == "ok"
    assert sum(len(g["offers"]) for g in products) == 6


def test_carry_over_respects_catalog_allow_drop_override(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "catalog.json").write_text(
        json.dumps({"sources": [{"id": "bulevip", "allow_drop": True}]})
    )
    prev = {"products": _bulevip_products(37, now)}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _bulevip_products(10, now, prefix="downsized-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 10}]}

    assert build.carry_over(products, report) == {}
    assert report["sources"][0]["status"] == "ok"
    assert sum(len(g["offers"]) for g in products) == 10


def test_carry_over_respects_max_age_days_ttl(tmp_path, monkeypatch):
    expired = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(timespec="seconds")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    prev = {"products": _bulevip_products(37, expired)}
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _bulevip_products(3, now, prefix="fresh-")
    report = {"sources": [{"id": "bulevip", "status": "partial", "offers": 3}]}

    assert build.carry_over(products, report, max_age_days=7) == {}
    assert sum(len(g["offers"]) for g in products) == 3


def test_export_site_skips_priced_product_without_composition(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    assert build.export_site(site_input([product(None, [offer("a", eur_per_g=0.5)])])) == 0
    assert "g1" in capsys.readouterr().err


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


def test_carry_over_ignores_excluded_in_drop_count_and_keeps_per_product_kind(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    gummy_comp = {**COMP, "unit": "gummy"}
    prev = {
        "products": [
            product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)], pid="a1"),
            product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)], pid="a2"),
            {**product(gummy_comp, [offer("a", eur_per_g=0.8, unit="gummy", fetched_at=now)], pid="a_g1"),
             "name": "Omega-3 Gummies 1"},
            {**product(gummy_comp, [offer("a", eur_per_g=0.8, unit="gummy", fetched_at=now)], pid="a_g2"),
             "name": "Omega-3 Gummies 2"},
            {**product(COMP, [offer("a", eur_per_g=0.6, fetched_at=now)], pid="a_b1"),
             "name": "Solgar Omega 3-6-9", "kind": "blend"},
            {**product(COMP, [offer("b", eur_per_g=0.5, name="Humble+ Omega 3 60 capsules", fetched_at=now)],
                       pid="b_false_blend"),
             "name": "Humble+ Omega-3", "kind": "blend"},
            {**product(COMP, [offer("b", eur_per_g=0.9, name="Krill Oil 60 caps", fetched_at=now)], pid="b_krill"),
             "name": "Krill Oil", "kind": "krill"},
        ]
    }
    (tmp_path / "data" / "latest.json").write_text(json.dumps(prev))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = [
        product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)], pid="a1"),
        product(COMP, [offer("a", eur_per_g=0.5, fetched_at=now)], pid="a2"),
    ]
    report = {"sources": [{"id": "a", "status": "ok", "offers": 2}, {"id": "b", "status": "empty", "offers": 0}]}

    assert build.carry_over(products, report) == {"b": 2}
    assert report["sources"][0]["status"] == "ok"
    kinds = {p["id"]: p["kind"] for p in products}
    assert kinds["b_false_blend"] == "fish"
    assert kinds["b_krill"] == "krill"
