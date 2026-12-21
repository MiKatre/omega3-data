import json
from datetime import datetime, timedelta, timezone

from omega import build

COMP = {"epa": 400, "dha": 200, "total": 600, "unit": "capsule", "confidence": "high", "method": "table"}


def offer(source, **kw):
    return {"shop": f"Shop {source}", "source": source, "country": "ES", "url": f"https://{source}.test/p",
            "price": 10, "count": 60, "unit": "capsule", "available": True, "fetched_at": None, **kw}


def product(comp, offers, pid="g1"):
    return {"id": pid, "name": f"Brand Omega 3 {pid}" if pid != "g1" else "Brand Omega 3",
            "brand": "Brand", "kind": "fish", "form": None,
            "certs": [], "gtin": pid, "totox_claim": None, "ifos": None, "comp": comp, "offers": offers}


def _shop_products(source, count, fetched_at, prefix="p"):
    return [
        product(
            COMP,
            [offer(source, url=f"https://{source}.test/{prefix}{i}", eur_per_g=0.5, fetched_at=fetched_at)],
            pid=f"{source}-{i}",
        )
        for i in range(count)
    ]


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


def test_main_tallies_stats_after_carry_over_and_sets_site_products(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "runs").mkdir()
    raw_dir = tmp_path / ".cache" / "raw"
    raw_dir.mkdir(parents=True)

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


def test_offer_record_url_slug_and_brandless_identity():
    raw = {
        "source": "naturitas", "shop": "Naturitas", "country": "ES",
        "url": "https://www.naturitas.es/p/suplementos/aceite-de-krill/aceite-de-krill-20-capsulas-sanon",
        "product_name": "Aceite de Krill", "variant_name": None, "brand": None, "gtin": None,
        "price": 12.95, "available": True, "image": None, "fetched_at": None,
        "text": "También te puede interesar: 60 cápsulas, 60 cápsulas. Por cápsula: EPA 60 mg, DHA 30 mg.",
    }
    rec = build.offer_record(raw, [])
    assert rec["pack"]["count"] == 20 and rec["pack"]["unit"] == "capsule"
    assert build.brand_key({"brand": None, "name": "Aceite de Krill"}) == ""
    assert build.brand_key({"brand": "Natural Health", "name": "Omega 3"}) == "naturalhealth"
    b = dict(rec, url="https://www.naturitas.es/p/aceite-de-krill-20-capsulas-zentrum")
    assert build.product_key(rec) != build.product_key(b)


def test_export_site_recomputes_eur_per_g_dedupes_and_preserves_multipack(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    p1 = {
        "id": "g1", "name": "Arkopharma Arkogélules Huile de Foie de Morue",
        "brand": "Arkopharma", "kind": "cod_liver", "form": None, "certs": [], "gtin": "1",
        "totox_claim": None, "ifos": None,
        "comp": {"epa": 35, "dha": 35, "total": 70.0, "unit": "capsule", "confidence": "high", "method": "t"},
        "offers": [
            offer("a", url="https://shop.test/p/", price=14.0, count=200, eur_per_g=1.0),
            offer("a", url="https://shop.test/p", price=14.0, count=200, eur_per_g=1.9),
            # Distinct Shopify pack size on same URL with distinct price must be preserved!
            offer("c", url="https://shopify.test/products/cod", price=8.8, count=60, eur_per_g=2.0952),
            offer("c", url="https://shopify.test/products/cod", price=22.6, count=220, eur_per_g=1.4675),
        ],
    }
    p2 = {
        "id": "g2", "name": "Arkopharma Arkogélules Huile de Foie de Morue 60",
        "brand": "Arkopharma", "kind": "cod_liver", "form": None, "certs": [], "gtin": "2",
        "totox_claim": None, "ifos": None,
        "comp": {"epa": 36, "dha": 36, "total": 72.0, "unit": "capsule", "confidence": "medium", "method": "t"},
        "offers": [
            offer("b", url="https://shop2.test/p", price=8.4, count=60, eur_per_g=1.9444),
        ],
    }
    assert build.export_site(site_input([p1, p2])) == 1
    row = json.loads((tmp_path / "site" / "data.json").read_text())["products"][0]
    assert row["total"] == 70.0
    assert len(row["offers"]) == 4  # 1 deduped shop.test + 2 distinct shopify.test packs + 1 shop2.test
    shop2 = next(o for o in row["offers"] if o["url"] == "https://shop2.test/p")
    assert shop2["eur_per_g"] == 2.0


def test_dedup_offers_by_url_dedupes_same_pack_and_preserves_distinct_packs():
    same1 = {"url": "https://shop.test/p/", "available": True, "pack": {"count": 60, "unit": "capsule"},
             "price": 8.8, "comp": COMP}
    same2 = {"url": "https://shop.test/p", "available": False, "pack": {"count": 60, "unit": "capsule"},
             "price": 8.8, "comp": COMP}
    ghost = {"url": "https://shop.test/p", "available": True, "pack": None, "price": None, "comp": COMP}
    bigger = {"url": "https://shop.test/p", "available": True, "pack": {"count": 180, "unit": "capsule"},
              "price": 22.6, "comp": COMP}
    deduped = build.dedup_offers_by_url([ghost, same2, same1, bigger])
    assert len(deduped) == 2
    assert {(o["pack"]["count"], o["available"]) for o in deduped} == {(60, True), (180, True)}


def test_export_site_url_price_collision_prefers_slug_count_not_inflated_ghost(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    p = {
        "id": "g1", "name": "Arkopharma Oméga 3", "brand": "Arkopharma", "kind": "fish", "form": None,
        "certs": [], "gtin": "1", "totox_claim": None, "ifos": None, "comp": COMP,
        "offers": [
            offer("a", url="https://shop.test/boite-60-capsules", price=6.0, count=180, eur_per_g=0.0556,
                  fetched_at="2026-12-19T00:00:00+00:00"),
            offer("a", url="https://shop.test/boite-60-capsules", price=6.0, count=60, eur_per_g=0.1667,
                  fetched_at="2026-12-20T00:00:00+00:00"),
        ],
    }
    assert build.export_site(site_input([p])) == 1
    offers = json.loads((tmp_path / "site" / "data.json").read_text())["products"][0]["offers"]
    assert len(offers) == 1 and offers[0]["count"] == 60


def test_carry_over_on_partial_status_replaces_remnant_without_duplicates(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("bulevip", 37, now)}))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _shop_products("bulevip", 3, now, prefix="partial-")
    report = {"sources": [{"id": "bulevip", "status": "partial", "offers": 3}]}

    carried = build.carry_over(products, report)
    assert carried == {"bulevip": 37}
    bulevip_offers = [o for g in products for o in g["offers"] if o["source"] == "bulevip"]
    assert len(bulevip_offers) == 37
    assert all("partial-" not in o["url"] for o in bulevip_offers)
    assert build.export_site(site_input(products)) >= 1


def test_carry_over_on_offer_drop_over_40_percent_and_threshold_edges(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(build, "ROOT", tmp_path)

    # >40% drop (37 -> 20) carries over and marks source partial
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("bulevip", 37, now)}))
    products = _shop_products("bulevip", 20, now, prefix="drop-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 20}]}
    assert build.carry_over(products, report) == {"bulevip": 37}
    assert report["sources"][0]["status"] == "partial"
    assert "37->20" in report["sources"][0]["partial"]

    # Exact 40% drop (10 -> 6) does not trigger
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("bulevip", 10, now)}))
    products = _shop_products("bulevip", 6, now, prefix="fresh-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 6}]}
    assert build.carry_over(products, report) == {}
    assert report["sources"][0]["status"] == "ok"

    # Small shop below DROP_MIN_PREV (2 -> 1) does not falsely trigger partial
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("natesis", 2, now)}))
    products = _shop_products("natesis", 1, now, prefix="fresh-")
    report = {"sources": [{"id": "natesis", "status": "ok", "offers": 1}]}
    assert build.carry_over(products, report) == {}
    assert report["sources"][0]["status"] == "ok"


def test_carry_over_respects_catalog_allow_drop_override(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "catalog.json").write_text(
        json.dumps({"sources": [{"id": "bulevip", "allow_drop": True}]})
    )
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("bulevip", 37, now)}))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _shop_products("bulevip", 10, now, prefix="downsized-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 10}]}

    assert build.carry_over(products, report) == {}
    assert report["sources"][0]["status"] == "ok"
    assert sum(len(g["offers"]) for g in products) == 10


def test_carry_over_respects_max_age_days_ttl_without_false_partial(tmp_path, monkeypatch):
    expired = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(timespec="seconds")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("bulevip", 37, expired)}))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    products = _shop_products("bulevip", 10, now, prefix="fresh-")
    report = {"sources": [{"id": "bulevip", "status": "ok", "offers": 10}]}

    assert build.carry_over(products, report, max_age_days=7) == {}
    assert report["sources"][0]["status"] == "ok"
    assert sum(len(g["offers"]) for g in products) == 10


def test_carry_over_ignores_excluded_in_drop_count_and_keeps_per_product_kind(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    gummy_comp = {**COMP, "unit": "gummy"}
    prev = {
        "products": [
            *_shop_products("a", 5, now, prefix="ok-"),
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

    products = _shop_products("a", 5, now, prefix="ok-")
    report = {"sources": [{"id": "a", "status": "ok", "offers": 5}, {"id": "b", "status": "empty", "offers": 0}]}

    assert build.carry_over(products, report) == {"b": 2}
    assert report["sources"][0]["status"] == "ok"
    kinds = {p["id"]: p["kind"] for p in products}
    assert kinds["b_false_blend"] == "fish"
    assert kinds["b_krill"] == "krill"


def test_carry_over_does_not_freeze_routine_time_budget_jitter_but_catches_severe_budget_drop(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("greenweez", 28, now)}))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    # Same count or slight jitter (28 -> 27) on routine time-budget hit keeps fresh offers
    products = _shop_products("greenweez", 27, now, prefix="fresh-")
    report = {"sources": [{"id": "greenweez", "status": "partial", "partial": "time budget 480s reached", "offers": 27}]}
    assert build.carry_over(products, report) == {}
    assert all("fresh-" in o["url"] for g in products for o in g["offers"])

    # Severe budget drop (28 -> 10) carries over
    products = _shop_products("greenweez", 10, now, prefix="short-")
    report = {"sources": [{"id": "greenweez", "status": "partial", "partial": "time budget 480s reached", "offers": 10}]}
    assert build.carry_over(products, report) == {"greenweez": 28}


def test_carry_over_catches_midstream_error_with_partial_offers(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(json.dumps({"products": _shop_products("shopx", 10, now)}))
    monkeypatch.setattr(build, "ROOT", tmp_path)

    # Mid-stream error returning 7/10 offers (only 30% drop, but explicit error status) carries over
    products = _shop_products("shopx", 7, now, prefix="part-")
    report = {"sources": [{"id": "shopx", "status": "error: TimeoutError: page 2", "offers": 7}]}
    assert build.carry_over(products, report) == {"shopx": 10}


def test_rda_count_parses_adjectives_words_and_ranges():
    assert build.rda_count("Take 2 mini softgels daily with food") == (2.0, 2.0, "capsule")
    assert build.rda_count("Take two softgels twice daily with meals") == (2.0, 2.0, "capsule")
    assert build.rda_count("1-5 capsules daily") == (1.0, 5.0, "capsule")
    assert build.rda_count("Serving size: 1 to 4 softgels per day.") == (1.0, 4.0, "capsule")
    assert build.rda_count("Take 1-2 softgels per day with meals") == (1.0, 2.0, "capsule")
    assert build.rda_count("Take one (1) gummy bite daily") == (1.0, 1.0, "gummy")
    assert build.rda_count("Take 0-2 capsules daily") == (None, None, None)
    assert build.rda_count("Omega-3 capsules: take 2 capsules daily") == (2.0, 2.0, "capsule")
    assert build.rda_count("Take 1/2 teaspoon daily") == (None, None, None)
    assert build.rda_count("Take 1,5 ml daily") == (1.5, 1.5, "ml")
    assert build.rda_count("Take 5 ml (1 teaspoon) daily") == (5.0, 5.0, "ml")
    assert build.rda_count("For adults: 1 tsp (5 ml) daily") == (5.0, 5.0, "ml")
    assert build.rda_count("1-2 teaspoons daily") == (5.0, 10.0, "ml")
    assert build.rda_count("2") == (None, None, None)


def _ifos_group(name, brand, comp, kind="fish", shop=None):
    return {
        "id": "g1", "name": name, "brand": brand, "kind": kind, "comp": comp,
        "offers": [{"brand": brand, "base_name": name, "shop": shop or (brand or "Shop")}],
    }


def test_match_ifos_single_acid_range_rejection_and_program_flags():
    by_brand = {
        "PURO": [{
            "id": "PURO0006", "brand_id": "PURO", "brand": "Puro Omega", "name": "PURO EPA",
            "page": "https://example.test/PURO0006", "rda": "2 softgels a day.", "lots": 2,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"epa": {"label": 800.0, "measured": 837.0}, "totox": "8.25"},
        }],
        "NOWC": [{
            "id": "NOWC0002", "brand_id": "NOWC", "brand": "NOW", "name": "NOW Ultra EPA 1005 mg - 60 Softgels",
            "page": "https://example.test/NOWC0002", "rda": "Take 2 mini softgels daily with food", "lots": 1,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"epa": {"label": 1005.0, "measured": 1062.0}, "totox": "9.10"},
        }],
        "NUAB": [{
            "id": "NUAB0001", "brand_id": "NUAB", "brand": "Nua Biological Innovations, S.L.", "name": "NuaDHA 1000",
            "page": "https://example.test/NUAB0001", "rda": "1 pearl daily", "lots": 1,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"dha": {"label": 1000.0, "measured": 1040.0}, "totox": "6.5"},
        }],
        "ESIS": [{
            "id": "ESIS0001", "brand_id": "ESIS", "brand": "ESI srl", "name": "OMEGA 3 Extra Pure",
            "page": "https://example.test/ESIS0001", "rda": "1-5 capsules daily", "lots": 3,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"epa": {"label": 430.0, "measured": 430.0}, "dha": {"label": 215.0, "measured": 219.0}},
        }],
        "KRIL": [{
            "id": "KRIL0001", "brand_id": "KRIL", "brand": "KrillCo", "name": "Super Oil",
            "page": "https://example.test/KRIL0001", "rda": "2 softgels daily", "lots": 1,
            "ifos": False, "ikos": True, "iaos": False,
            "report": {"epa": {"label": 120.0, "measured": 125.0}, "dha": {"label": 60.0, "measured": 62.0}},
        }],
    }
    brand_names = {"PURO": "puro omega", "NOWC": "now", "NUAB": "nua biological innovations", "ESIS": "esi", "KRIL": "krillco"}

    res_puro = build.match_ifos(
        _ifos_group("Comprar Puro EPA: Omega 3 Alta Concentración", None,
                    {"epa": 800.0, "dha": 25.0, "total": 825.0, "unit": "capsule"}, shop="Puro Omega"),
        by_brand, brand_names,
    )
    assert res_puro["id"] == "PURO0006" and res_puro["label"] == [800.0, 0]

    res_now = build.match_ifos(
        _ifos_group("NOW Ultra EPA 1005 mg 60 Softgels", "NOW",
                    {"epa": 502.5, "dha": 0.0, "total": 502.5, "unit": "capsule"}),
        by_brand, brand_names,
    )
    assert res_now["id"] == "NOWC0002" and res_now["dose_units"] == 2.0

    # Mixed EPA+DHA must not match an EPA-only report
    assert build.match_ifos(
        _ifos_group("Puro Omega Puro EPA", "Puro Omega",
                    {"epa": 800.0, "dha": 250.0, "total": 1050.0, "unit": "capsule"}),
        by_brand, brand_names,
    ) is None

    res_dha = build.match_ifos(
        _ifos_group("NuaDHA 1000 30 Perlas", "Nua",
                    {"epa": None, "dha": 1000.0, "total": 1000.0, "unit": "capsule"}),
        by_brand, brand_names,
    )
    assert res_dha["id"] == "NUAB0001" and res_dha["label"] == [0, 1000.0]

    # Misparsed 5x row rejected; legitimate single-capsule row matched
    assert build.match_ifos(
        _ifos_group("Esi Omega 3 Extra Pure 120 Perlas", "ESI",
                    {"epa": 86.0, "dha": 40.0, "total": 126.0, "unit": "capsule"}),
        by_brand, brand_names,
    ) is None
    assert build.match_ifos(
        _ifos_group("ESI Omega 3 Extra 120 Perlas", "ESI",
                    {"epa": 430.0, "dha": 216.0, "total": 646.0, "unit": "capsule"}),
        by_brand, brand_names,
    )["dose_units"] == 1.0

    # IKOS-only brand matches krill and rejects fish
    assert build.match_ifos(
        _ifos_group("KrillCo Super Oil", "KrillCo",
                    {"epa": 60.0, "dha": 30.0, "total": 90.0, "unit": "capsule"}, kind="krill"),
        by_brand, brand_names,
    )["id"] == "KRIL0001"
    assert build.match_ifos(
        _ifos_group("KrillCo Super Oil", "KrillCo",
                    {"epa": 60.0, "dha": 30.0, "total": 90.0, "unit": "capsule"}, kind="fish"),
        by_brand, brand_names,
    ) is None

    # Multi-scale conflict pruning prefers higher composition confidence over low-confidence misparses
    p1 = {"id": "p1", "comp": {"confidence": "high"}, "ifos": {"id": "GEMA0001", "dose_units": 2.0}}
    p2 = {"id": "p2", "comp": {"confidence": "low"}, "ifos": {"id": "GEMA0001", "dose_units": 1.0}}
    p3 = {"id": "p3", "comp": {"confidence": "low"}, "ifos": {"id": "GEMA0001", "dose_units": 1.0}}
    assert build.prune_conflicting_ifos([p1, p2, p3]) == 2
    assert p1["ifos"] is not None and p2["ifos"] is None and p3["ifos"] is None
