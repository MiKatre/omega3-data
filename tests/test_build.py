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
