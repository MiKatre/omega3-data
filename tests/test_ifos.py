import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from omega import ifos

DOTTED_LEGAL_BRANDS = [
    ("ENRV", "Enervit S.p.A.", "enervit"),
    ("ERBA", "Erba Vita Group S.p.A.", "erba vita"),
    ("YAMA", "Yamamoto S.P.A.", "yamamoto"),
    ("NSPA", "Named S.r.l.", "named"),
    ("PHWI", "PharmaWin S.r.l.", "pharmawin"),
    ("PURP", "Pure Pharma S.R.L.", "pure pharma"),
    ("SFNR", "Sifar Nutra S.r.l.", "sifar nutra"),
    ("FSCS", "Food Studio Complements, S.L.", "food studio complements"),
    ("FGSS", "FullGas Sport, S.L.", "fullgas sport"),
    ("GEMA", "Gema Herrerias S.L.U", "gema herrerias"),
    ("CLVR", "HC Clover Productos y Servicios S.L.", "hc clover productos y servicios"),
    ("HSNS", "HSN - Harrison Sport Nutrition S.L.", "hsn harrison sport"),
    ("KUCL", "KUKA & CHIC S.L.", "kuka & chic"),
    ("LDCN", "Laboratorio de Complementos Nutricionales, S.L.", "laboratorio de complementos nutricionales"),
    ("NUAB", "Nua Biological Innovations, S.L.", "nua biological innovations"),
    ("ZZEN", "ZZEN LABS, S.L.", "zzen"),
    ("DSAU", "Dermofarm S.A.U", "dermofarm"),
    ("GLDO", "Golden Omega S.A.", "golden omega"),
    ("KDPH", "KD Pharma Group™ S.A.", "kd pharma"),
    ("KRES", "Kress Farmaceutica S.A.", "kress farmaceutica"),
    ("MNSA", "MARTÍNEZ NIETO, S.A.", "martinez nieto"),
    ("OSTV", "OstroVit sp. z o.o.", "ostrovit"),
]


def test_norm_strips_dotted_legal_suffixes():
    for _bid, raw, expected in DOTTED_LEGAL_BRANDS:
        got = ifos.norm(raw)
        assert got == expected, f"{raw!r} -> {got!r} != {expected!r}"
        assert not re.search(r"\b(?:s\s+[lrpa]|sp\s+z\s+o|a\s+s)\b", got)


def test_norm_cleans_all_registry_brands_in_data_ifos():
    data = json.loads((Path(__file__).resolve().parent.parent / "data" / "ifos.json").read_text())
    for b in data["brands"]:
        got = ifos.norm(b["name"])
        assert not re.search(r"\b(?:s\s+[lrpa](?:\s+[lu])?|sp\s+z\s+o\s+o|a\s+s)\b", got), (
            f"{b['id']} ({b['name']!r}) left legal remnant: {got!r}"
        )


def test_match_brands_european_brands_without_false_cross_hits():
    brands = [
        {"id": "MEIN", "name": "Mederi Integrative Nutrition", "norm": ifos.norm("Mederi Integrative Nutrition")},
        {"id": "NSPA", "name": "Named S.r.l.", "norm": ifos.norm("Named S.r.l.")},
        {"id": "NSPO", "name": "Namedsport srl", "norm": ifos.norm("Namedsport srl")},
        {"id": "OSTV", "name": "OstroVit sp. z o.o.", "norm": ifos.norm("OstroVit sp. z o.o.")},
        {"id": "NUAB", "name": "Nua Biological Innovations, S.L.", "norm": ifos.norm("Nua Biological Innovations, S.L.")},
        {"id": "ENRV", "name": "Enervit S.p.A.", "norm": ifos.norm("Enervit S.p.A.")},
        {"id": "GEMA", "name": "Gema Herrerias S.L.U", "norm": ifos.norm("Gema Herrerias S.L.U")},
        {"id": "GLDO", "name": "Golden Omega S.A.", "norm": ifos.norm("Golden Omega S.A.")},
        {"id": "NFCT", "name": "Natural Factors", "norm": ifos.norm("Natural Factors")},
        {"id": "ULBR", "name": "Ultra Bandz LLC.", "norm": ifos.norm("Ultra Bandz LLC.")},
        {"id": "PNZL", "name": "Pharma New Zealand PNZ Limited", "norm": ifos.norm("Pharma New Zealand PNZ Limited")},
    ]

    assert {b["id"] for b in ifos.match_brands(brands, ["Méderi"])} == {"MEIN"}
    assert {b["id"] for b in ifos.match_brands(brands, ["Named"])} == {"NSPA"}
    assert {b["id"] for b in ifos.match_brands(brands, ["Namedsport"])} == {"NSPO"}
    assert {b["id"] for b in ifos.match_brands(brands, ["Named", "Namedsport"])} == {"NSPA", "NSPO"}
    assert {b["id"] for b in ifos.match_brands(brands, ["OstroVit"])} == {"OSTV"}
    assert {b["id"] for b in ifos.match_brands(brands, ["Nua"])} == {"NUAB"}
    assert {b["id"] for b in ifos.match_brands(brands, ["EnerZona"])} == {"ENRV"}
    assert {b["id"] for b in ifos.match_brands(brands, ["GH"])} == {"GEMA"}

    # Short (<5 char) and generic tokens must not cause false cross-brand hits.
    assert ifos.match_brands(brands, ["Gold", "Golden", "Natural", "Ultra", "Pharma", "Mede", "Ostr"]) == []


def test_offer_brands_unions_raw_and_recent_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(ifos, "ROOT", tmp_path)
    raw_dir = tmp_path / ".cache" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "shop1.jsonl").write_text(
        json.dumps({"brand": "OstroVit", "shop": "Shop1", "product_name": "OstroVit Omega 3"}) + "\n"
    )
    now = datetime.now(timezone.utc)
    recent_ts = (now - timedelta(days=2)).isoformat(timespec="seconds")
    stale_ts = (now - timedelta(days=10)).isoformat(timespec="seconds")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(json.dumps({
        "products": [
            {
                "id": "g1",
                "name": "OMEGA 1500 EPA/DHA",
                "brand": "Gema Herrerías",
                "offers": [{"shop": "Gema Herrerías", "name": "OMEGA 1500", "fetched_at": recent_ts}],
            },
            {
                "id": "g2",
                "name": "Stale Brand Omega",
                "brand": "StaleBrand",
                "offers": [{"shop": "OldShop", "name": "Stale Brand Omega", "fetched_at": stale_ts}],
            },
        ]
    }))

    names = ifos.offer_brands()
    assert "OstroVit" in names
    assert "Gema Herrerías" in names
    assert "StaleBrand" not in names


def test_main_writes_program_flags_and_retains_carried_over_and_failed_brands(tmp_path, monkeypatch):
    monkeypatch.setattr(ifos, "ROOT", tmp_path)
    (tmp_path / ".cache" / "raw").mkdir(parents=True)
    (tmp_path / "data").mkdir()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # gemaherrerias is absent from .cache/raw/, but present in data/latest.json within 7 days.
    (tmp_path / "data" / "latest.json").write_text(json.dumps({
        "products": [
            {
                "id": "ngemaherrerias:omega-1500:60",
                "name": "OMEGA 1500 EPA/DHA",
                "brand": "Gema Herrerías",
                "offers": [{"shop": "Gema Herrerías", "name": "OMEGA 1500", "fetched_at": now}],
            },
            {
                "id": "nkrill:krill-60:60",
                "name": "KrillCo Super Krill",
                "brand": "KrillCo",
                "offers": [{"shop": "Shop", "name": "KrillCo Super Krill", "fetched_at": now}],
            },
        ]
    }))
    # Previous data/ifos.json holds a cached product for KRIL which will fail to fetch.
    (tmp_path / "data" / "ifos.json").write_text(json.dumps({
        "brands": [],
        "products": [
            {
                "id": "KRIL0001",
                "brand_id": "KRIL",
                "brand": "KrillCo",
                "name": "KrillCo Super Krill",
                "lots": 1,
                "report": {"epa": {"label": 120.0, "measured": 125.0}, "dha": {"label": 60.0, "measured": 62.0}},
            }
        ],
    }))

    class FakeHttp:
        def __init__(self, delay=0.8):
            pass

        def get(self, url, accept=None, binary=False):
            if "GetFilteredBrands?pageNumber=1" in url:
                return json.dumps({
                    "list": [
                        {"BrandId": "GEMA", "Name": "Gema Herrerias S.L.U", "HasIfos": True, "HasIkos": False, "HasIAOS": False},
                        {"BrandId": "KRIL", "Name": "KrillCo", "HasIfos": False, "HasIkos": True, "HasIAOS": False},
                        {"BrandId": "ALGA", "Name": "AlgaeCo", "HasIfos": False, "HasIkos": False, "HasIAOS": True},
                    ]
                })
            if "GetFilteredBrands?pageNumber=2" in url:
                return json.dumps({"list": []})
            if "brand?id=GEMA" in url:
                return '<a href="/certified-products/product?id=GEMA0001">Omega</a>'
            if "brand?id=KRIL" in url:
                raise RuntimeError("429 Too Many Requests")
            if "product?id=GEMA0001" in url:
                return (
                    "<body>Blog Gema Omega 1500 Product Summary Pure fish oil "
                    "Product Type: Capsule Recommended Daily Allowance: 2 softgels daily Website</body>"
                )
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(ifos, "Http", FakeHttp)
    assert ifos.main([]) == 0

    out = json.loads((tmp_path / "data" / "ifos.json").read_text())
    by_bid = {b["id"]: b for b in out["brands"]}
    assert by_bid["GEMA"] == {"id": "GEMA", "name": "Gema Herrerias S.L.U", "ifos": True, "ikos": False, "iaos": False}
    assert by_bid["KRIL"] == {"id": "KRIL", "name": "KrillCo", "ifos": False, "ikos": True, "iaos": False}
    assert by_bid["ALGA"] == {"id": "ALGA", "name": "AlgaeCo", "ifos": False, "ikos": False, "iaos": True}

    by_pid = {p["id"]: p for p in out["products"]}
    assert "GEMA0001" in by_pid
    assert by_pid["GEMA0001"]["ifos"] is True
    assert by_pid["GEMA0001"]["ikos"] is False
    assert by_pid["GEMA0001"]["iaos"] is False
    # Failed brand KRIL retains its previous product record with program flags attached.
    assert "KRIL0001" in by_pid
    assert by_pid["KRIL0001"]["ikos"] is True
    assert by_pid["KRIL0001"]["ifos"] is False
