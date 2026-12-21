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
        {"id": "NANU", "name": "Natural Nutrition", "norm": ifos.norm("Natural Nutrition")},
        {"id": "ESSN", "name": "Essential Nutrition", "norm": ifos.norm("Essential Nutrition")},
        {"id": "DRCH", "name": "Doctor's Choice", "norm": ifos.norm("Doctor's Choice")},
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

    assert ifos.match_brands(
        brands, ["Gold", "Golden", "Natural", "Natural Health", "Essential", "Doctor's", "Ultra", "Pharma", "Mede", "Ostr"]
    ) == []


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
    assert by_pid["GEMA0001"]["ifos"] is True and by_pid["GEMA0001"]["ikos"] is False
    assert by_pid["KRIL0001"]["ikos"] is True and by_pid["KRIL0001"]["ifos"] is False


def _product_page(name, pdf_file=None, lot_label="Lot #: L123 (Dec 31, 2028)"):
    opt = f'<select><option value="{pdf_file}">{lot_label}</option></select>' if pdf_file else ""
    return (
        f"<body>Blog {name} Product Summary Pure fish oil "
        f"Product Type: Softgels Recommended Daily Allowance: 2 softgels Website {opt}</body>"
    )


def test_product_reuses_cached_report_when_url_unchanged(monkeypatch):
    pdf_file = "Brand Lot 123 Report.pdf"
    report_url = ifos.FILES + "Brand%20Lot%20123%20Report.pdf"
    cached_report = {"epa": {"label": 500.0, "measured": 520.0}, "totox": "8.4"}
    previous = {"id": "P1", "report_url": report_url, "report": cached_report}

    requests = []

    class FakeHttp:
        def get(self, url, accept=None, binary=False):
            requests.append((url, binary))
            if "product?id=P1" in url:
                return _product_page("Omega Gold", pdf_file=pdf_file)
            raise AssertionError(f"Should not download PDF on cache hit: {url}")

    parse_calls = []
    monkeypatch.setattr(ifos, "parse_report", lambda data: parse_calls.append(data) or {})

    rec = ifos.product(FakeHttp(), "P1", previous=previous)

    assert len(requests) == 1
    assert not any(binary for _, binary in requests)
    assert parse_calls == []
    assert rec["report_url"] == report_url
    assert rec["report"] == cached_report
    assert rec["report"] is not cached_report
    assert rec["report"]["epa"] is not cached_report["epa"]
    assert "report_error" not in rec


def test_product_redownloads_when_report_url_changes(monkeypatch):
    old_url = ifos.FILES + "old.pdf"
    new_file = "new.pdf"
    new_url = ifos.FILES + "new.pdf"
    previous = {"id": "P1", "report_url": old_url, "report": {"totox": "9.1"}}

    pdf_requests = []

    class FakeHttp:
        def get(self, url, accept=None, binary=False):
            if "product?id=P1" in url:
                return _product_page("Omega Gold", pdf_file=new_file)
            if url == new_url and binary:
                pdf_requests.append(url)
                return b"%PDF-new"
            raise AssertionError(f"Unexpected URL: {url}")

    parse_calls = []
    monkeypatch.setattr(
        ifos,
        "parse_report",
        lambda data: parse_calls.append(data) or {"totox": "5.5", "stars": 5},
    )

    rec = ifos.product(FakeHttp(), "P1", previous=previous)

    assert pdf_requests == [new_url]
    assert parse_calls == [b"%PDF-new"]
    assert rec["report_url"] == new_url
    assert rec["report"] == {"totox": "5.5", "stars": 5}


def test_product_retries_when_previous_had_report_error_or_empty_report(monkeypatch):
    pdf_file = "lot1.pdf"
    report_url = ifos.FILES + pdf_file

    for previous in (
        {"id": "P1", "report_url": report_url, "report": {"totox": "8.0"}, "report_error": "timeout"},
        {"id": "P1", "report_url": report_url, "report_error": "timeout"},
        {"id": "P1", "report_url": report_url, "report": {}},
        {"id": "P1", "report_url": report_url},
    ):
        pdf_requests = []
        parse_calls = []

        class FakeHttp:
            def get(self, url, accept=None, binary=False):
                if "product?id=P1" in url:
                    return _product_page("Omega Gold", pdf_file=pdf_file)
                if url == report_url and binary:
                    pdf_requests.append(url)
                    return b"%PDF-retry"
                raise AssertionError(f"Unexpected URL: {url}")

        monkeypatch.setattr(
            ifos,
            "parse_report",
            lambda data, calls=parse_calls: calls.append(data) or {"totox": "6.2"},
        )

        rec = ifos.product(FakeHttp(), "P1", previous=previous)

        assert pdf_requests == [report_url]
        assert parse_calls == [b"%PDF-retry"]
        assert rec["report"] == {"totox": "6.2"}
        assert "report_error" not in rec


def test_product_skips_report_when_no_lots(monkeypatch):
    previous = {"id": "P1", "report_url": ifos.FILES + "old.pdf", "report": {"totox": "8.0"}}

    class FakeHttp:
        def get(self, url, accept=None, binary=False):
            if "product?id=P1" in url:
                return _product_page("Omega Zero", pdf_file=None)
            raise AssertionError(f"Unexpected URL: {url}")

    parse_calls = []
    monkeypatch.setattr(ifos, "parse_report", lambda data: parse_calls.append(data) or {})

    rec = ifos.product(FakeHttp(), "P1", previous=previous)

    assert rec["lots"] == 0
    assert "report_url" not in rec
    assert "report" not in rec
    assert parse_calls == []


def test_all_brands_stops_early_on_partial_page():
    def make_brand(idx):
        return {
            "BrandId": f"B{idx:03d}",
            "Name": f"Brand {idx}",
            "HasIfos": True,
            "HasIkos": False,
            "HasIAOS": False,
        }

    # Partial final page (100 items on page 1, 35 items on page 2) -> stops after page 2.
    pages_partial = {
        1: [make_brand(i) for i in range(100)],
        2: [make_brand(i) for i in range(100, 135)],
    }
    requested_partial = []

    class FakeHttpPartial:
        def get(self, url, accept=None, binary=False):
            page = int(re.search(r"pageNumber=(\d+)", url).group(1))
            requested_partial.append(page)
            if page not in pages_partial:
                raise AssertionError(f"Should not request page {page}")
            return json.dumps({"list": pages_partial[page]})

    brands = ifos.all_brands(FakeHttpPartial())
    assert len(brands) == 135
    assert requested_partial == [1, 2]

    # Exact multiple of 100 (100 items on page 1, empty page 2) -> stops cleanly on empty list.
    pages_exact = {
        1: [make_brand(i) for i in range(100)],
        2: [],
    }
    requested_exact = []

    class FakeHttpExact:
        def get(self, url, accept=None, binary=False):
            page = int(re.search(r"pageNumber=(\d+)", url).group(1))
            requested_exact.append(page)
            return json.dumps({"list": pages_exact[page]})

    brands_exact = ifos.all_brands(FakeHttpExact())
    assert len(brands_exact) == 100
    assert requested_exact == [1, 2]


def test_main_reuses_cached_reports_and_supports_refresh_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(ifos, "ROOT", tmp_path)
    (tmp_path / ".cache" / "raw").mkdir(parents=True)
    (tmp_path / "data").mkdir()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / "data" / "latest.json").write_text(json.dumps({
        "products": [
            {
                "id": "ngemaherrerias:omega-1500:60",
                "name": "OMEGA 1500 EPA/DHA",
                "brand": "Gema Herrerías",
                "offers": [{"shop": "Gema Herrerías", "name": "OMEGA 1500", "fetched_at": now}],
            },
        ]
    }))

    pdf_file = "gema_lot1.pdf"
    pdf_url = ifos.FILES + pdf_file
    pdf_requests = []
    brand_pages = []
    parse_calls = []

    class FakeHttp:
        def __init__(self, delay=0.8):
            pass

        def get(self, url, accept=None, binary=False):
            if "GetFilteredBrands" in url:
                page = int(re.search(r"pageNumber=(\d+)", url).group(1))
                brand_pages.append(page)
                if page == 1:
                    return json.dumps({
                        "list": [
                            {"BrandId": "GEMA", "Name": "Gema Herrerias S.L.U", "HasIfos": True, "HasIkos": False, "HasIAOS": False},
                        ]
                    })
                raise AssertionError(f"Should stop pagination after partial page 1, got page {page}")
            if "brand?id=GEMA" in url:
                return '<a href="/certified-products/product?id=GEMA0001">Omega</a>'
            if "product?id=GEMA0001" in url:
                return _product_page("Gema Omega 1500", pdf_file=pdf_file)
            if url == pdf_url and binary:
                pdf_requests.append(url)
                return b"%PDF-gema"
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(ifos, "Http", FakeHttp)
    monkeypatch.setattr(
        ifos,
        "parse_report",
        lambda data: parse_calls.append(data) or {"epa": {"label": 500.0, "measured": 510.0}, "totox": "7.5"},
    )

    # 1. Cold run: no data/ifos.json -> downloads and parses the PDF once.
    assert ifos.main([]) == 0
    assert brand_pages == [1]
    assert pdf_requests == [pdf_url]
    assert parse_calls == [b"%PDF-gema"]
    cold_out = json.loads((tmp_path / "data" / "ifos.json").read_text())

    # 2. Warm run: unchanged report_url -> 0 PDF downloads, 0 parse_report() calls, identical products.
    pdf_requests.clear()
    brand_pages.clear()
    parse_calls.clear()
    assert ifos.main([]) == 0
    assert brand_pages == [1]
    assert pdf_requests == []
    assert parse_calls == []
    warm_out = json.loads((tmp_path / "data" / "ifos.json").read_text())
    assert warm_out["products"] == cold_out["products"]
    assert warm_out["brands"] == cold_out["brands"]

    # 3. Warm run with --refresh-reports -> forces re-download and re-parse.
    pdf_requests.clear()
    brand_pages.clear()
    parse_calls.clear()
    assert ifos.main(["--refresh-reports"]) == 0
    assert brand_pages == [1]
    assert pdf_requests == [pdf_url]
    assert parse_calls == [b"%PDF-gema"]
    refreshed_out = json.loads((tmp_path / "data" / "ifos.json").read_text())
    assert refreshed_out["products"] == cold_out["products"]

