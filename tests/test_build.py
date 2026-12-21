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


def test_rda_count_parses_adjectives_words_and_ranges():
    assert build.rda_count("Take 2 mini softgels daily with food") == (2.0, 2.0, "capsule")
    assert build.rda_count("Take two softgels twice daily with meals") == (2.0, 2.0, "capsule")
    assert build.rda_count("1-5 capsules daily") == (1.0, 5.0, "capsule")
    assert build.rda_count("Serving size: 1 to 4 softgels per day.") == (1.0, 4.0, "capsule")
    assert build.rda_count("Take 1-2 softgels per day with meals") == (1.0, 2.0, "capsule")
    assert build.rda_count("Take one (1) gummy bite daily") == (1.0, 1.0, "capsule")
    assert build.rda_count("Take 5 ml (1 teaspoon) daily") == (5.0, 5.0, "ml")
    assert build.rda_count("For adults: 1 tsp (5 ml) daily") == (5.0, 5.0, "ml")
    assert build.rda_count("1-2 teaspoons daily") == (5.0, 10.0, "ml")
    assert build.rda_count("2") == (None, None, None)


def _group(name, brand, comp, kind="fish", shop=None):
    return {
        "id": "g1",
        "name": name,
        "brand": brand,
        "kind": kind,
        "comp": comp,
        "offers": [{"brand": brand, "base_name": name, "shop": shop or (brand or "Shop")}],
    }


def test_match_ifos_matches_epa_only_puro0006_and_nowc0002():
    by_brand = {
        "PURO": [{
            "id": "PURO0006",
            "brand_id": "PURO",
            "brand": "Puro Omega",
            "name": "PURO EPA",
            "page": "https://example.test/PURO0006",
            "rda": "2 softgels a day.",
            "lots": 2,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"epa": {"label": 800.0, "measured": 837.0}, "totox": "8.25"},
        }],
        "NOWC": [{
            "id": "NOWC0002",
            "brand_id": "NOWC",
            "brand": "NOW",
            "name": "NOW Ultra EPA 1005 mg - 60 Softgels",
            "page": "https://example.test/NOWC0002",
            "rda": "Take 2 mini softgels daily with food",
            "lots": 1,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"epa": {"label": 1005.0, "measured": 1062.0}, "totox": "9.10"},
        }],
    }
    brand_names = {"PURO": "puro omega", "NOWC": "now"}

    # PURO0006 with negligible DHA (25 mg vs 800 mg EPA)
    puro_group = _group(
        "Comprar Puro EPA: Omega 3 Alta Concentración",
        None,
        {"epa": 800.0, "dha": 25.0, "total": 825.0, "unit": "capsule"},
        shop="Puro Omega",
    )
    res_puro = build.match_ifos(puro_group, by_brand, brand_names)
    assert res_puro is not None
    assert res_puro["id"] == "PURO0006"
    assert res_puro["dose_units"] == 1.0
    assert res_puro["label"] == [800.0, 0]
    assert res_puro["measured"] == [837.0, 0]

    # NOWC0002 with 2 mini softgels RDA (502.5 mg EPA per capsule, 0 DHA)
    now_group = _group(
        "NOW Ultra EPA 1005 mg 60 Softgels",
        "NOW",
        {"epa": 502.5, "dha": 0.0, "total": 502.5, "unit": "capsule"},
    )
    res_now = build.match_ifos(now_group, by_brand, brand_names)
    assert res_now is not None
    assert res_now["id"] == "NOWC0002"
    assert res_now["dose_units"] == 2.0
    assert res_now["label"] == [1005.0, 0]
    assert res_now["measured"] == [1062.0, 0]

    # Non-negligible DHA product must NOT match an EPA-only report.
    mixed_group = _group(
        "Puro Omega Puro EPA",
        "Puro Omega",
        {"epa": 800.0, "dha": 250.0, "total": 1050.0, "unit": "capsule"},
    )
    assert build.match_ifos(mixed_group, by_brand, brand_names) is None


def test_match_ifos_matches_dha_only_report():
    by_brand = {
        "NUAB": [{
            "id": "NUAB0001",
            "brand_id": "NUAB",
            "brand": "Nua Biological Innovations, S.L.",
            "name": "NuaDHA 1000",
            "page": "https://example.test/NUAB0001",
            "rda": "1 pearl daily",
            "lots": 1,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {"dha": {"label": 1000.0, "measured": 1040.0}, "totox": "6.5"},
        }],
    }
    brand_names = {"NUAB": "nua biological innovations"}
    dha_group = _group(
        "NuaDHA 1000 30 Perlas",
        "Nua",
        {"epa": None, "dha": 1000.0, "total": 1000.0, "unit": "capsule"},
    )
    res = build.match_ifos(dha_group, by_brand, brand_names)
    assert res is not None
    assert res["id"] == "NUAB0001"
    assert res["label"] == [0, 1000.0]
    assert res["measured"] == [0, 1040.0]


def test_match_ifos_rejects_esis0001_5x_false_match():
    by_brand = {
        "ESIS": [{
            "id": "ESIS0001",
            "brand_id": "ESIS",
            "brand": "ESI srl",
            "name": "OMEGA 3 Extra Pure",
            "page": "https://example.test/ESIS0001",
            "rda": "1-5 capsules daily",
            "lots": 3,
            "ifos": True, "ikos": False, "iaos": False,
            "report": {
                "epa": {"label": 430.0, "measured": 430.0},
                "dha": {"label": 215.0, "measured": 219.0},
                "totox": "7.5",
            },
        }]
    }
    brand_names = {"ESIS": "esi"}

    # Misparsed 5x row (86/40 mg) must be rejected.
    bad_group = _group(
        "Esi Omega 3 Extra Pure 120 Perlas",
        "ESI",
        {"epa": 86.0, "dha": 40.0, "total": 126.0, "unit": "capsule"},
    )
    assert build.match_ifos(bad_group, by_brand, brand_names) is None

    # Legitimate single-capsule row (430/216 mg) still matches at dose_units=1.0.
    good_group = _group(
        "ESI Omega 3 Extra 120 Perlas",
        "ESI",
        {"epa": 430.0, "dha": 216.0, "total": 646.0, "unit": "capsule"},
    )
    res = build.match_ifos(good_group, by_brand, brand_names)
    assert res is not None
    assert res["id"] == "ESIS0001"
    assert res["dose_units"] == 1.0


def test_match_ifos_respects_program_flags_and_prunes_multiscale():
    by_brand = {
        "KRIL": [{
            "id": "KRIL0001",
            "brand_id": "KRIL",
            "brand": "KrillCo",
            "name": "Super Oil",
            "page": "https://example.test/KRIL0001",
            "rda": "2 softgels daily",
            "lots": 1,
            "ifos": False, "ikos": True, "iaos": False,
            "report": {
                "epa": {"label": 120.0, "measured": 125.0},
                "dha": {"label": 60.0, "measured": 62.0},
            },
        }]
    }
    brand_names = {"KRIL": "krillco"}

    # IKOS-only brand matches krill product even without 'krill' in product name, and rejects fish oil.
    krill_g = _group("KrillCo Super Oil", "KrillCo", {"epa": 60.0, "dha": 30.0, "total": 90.0, "unit": "capsule"}, kind="krill")
    fish_g = _group("KrillCo Super Oil", "KrillCo", {"epa": 60.0, "dha": 30.0, "total": 90.0, "unit": "capsule"}, kind="fish")
    assert build.match_ifos(krill_g, by_brand, brand_names)["id"] == "KRIL0001"
    assert build.match_ifos(fish_g, by_brand, brand_names) is None

    # Multi-scale conflict pruning keeps the dominant / single-unit scale and drops outliers.
    p1 = {"id": "p1", "ifos": {"id": "ESIS0001", "dose_units": 1.0}}
    p2 = {"id": "p2", "ifos": {"id": "ESIS0001", "dose_units": 1.0}}
    p3 = {"id": "p3", "ifos": {"id": "ESIS0001", "dose_units": 5.0}}
    assert build.prune_conflicting_ifos([p1, p2, p3]) == 1
    assert p1["ifos"] is not None and p2["ifos"] is not None
    assert p3["ifos"] is None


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
