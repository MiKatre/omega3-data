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


def test_product_parses_html_strips_scripts_styles_and_extracts_lots(monkeypatch):
    page = """<!doctype html><html><head>
    <style>body { display: block; } /* Blog Fake Product Summary Fake */</style>
    <script>const x = "Product Type: Fake Recommended Daily Allowance: 99 Website";</script>
    </head><body>
    <nav>Home Blog</nav>
    <h1>Omega &amp; Plus 1500</h1>
    <section>
      <h2>Product Summary</h2>
      <p>Concentrated fish oil &amp; vitamin E.</p>
      <p>Product Type: Softgel</p>
      <p>Recommended Daily Allowance: 2 softgels</p>
      <a href="#">Website</a>
      <select>
        <option value="">Select lot</option>
        <option value="IFOS Report 123.pdf">Lot #: L2026A - Batch (08/2028)</option>
      </select>
    </section>
    </body></html>"""

    class FakeHttp:
        def get(self, url, binary=False):
            if binary:
                return b"%PDF-fake"
            return page

    monkeypatch.setattr(ifos, "parse_report", lambda b: {"totox": "5.2", "stars": 5})
    rec = ifos.product(FakeHttp(), "TEST0001")
    assert rec["name"] == "Omega & Plus 1500"
    assert rec["summary"] == "Concentrated fish oil & vitamin E."
    assert rec["type"] == "Softgel"
    assert rec["rda"] == "2 softgels"
    assert rec["lots"] == 1
    assert rec["lot"] == "L2026A"
    assert rec["expiry"] == "08/2028"
    assert rec["report_url"] == f"{ifos.FILES}IFOS%20Report%20123.pdf"
    assert rec["report"] == {"totox": "5.2", "stars": 5}


def test_product_falls_back_to_h1_and_handles_unclosed_tags_in_linear_time():
    import time

    class H1Http:
        def get(self, url, binary=False):
            return "<html><body><script>ignore()</script><h1>Fallback &amp; Name</h1></body></html>"

    rec = ifos.product(H1Http(), "H1ONLY")
    assert rec["name"] == "Fallback & Name"
    assert rec["lots"] == 0

    evil_html = (
        "<body>"
        + "<script>" * 5000
        + "<style>" * 5000
        + "Blog " * 1000
        + " Product Summary " * 1000
        + "Product Type: " * 1000
        + " Recommended Daily Allowance: " * 1000
        + "</body>"
    )

    class EvilHttp:
        def get(self, url, binary=False):
            return evil_html

    t0 = time.perf_counter()
    evil_rec = ifos.product(EvilHttp(), "EVIL0001")
    elapsed = time.perf_counter() - t0
    assert evil_rec["id"] == "EVIL0001"
    assert evil_rec["lots"] == 0
    assert elapsed < 0.25, f"ifos.product() took too long on adversarial HTML: {elapsed:.3f}s"


def _product_page(name, pdf_file=None, lot_label="Lot #: L123 (Dec 31, 2028)"):
    opt = f'<select><option value="{pdf_file}">{lot_label}</option></select>' if pdf_file else ""
    return (
        f"<body>Blog {name} Product Summary Pure fish oil "
        f"Product Type: Softgels Recommended Daily Allowance: 2 softgels Website {opt}</body>"
    )


def test_product_reuses_cached_report_and_selectolax_parses_cleanly(monkeypatch):
    pdf_file = "Brand Lot 123 Report.pdf"
    report_url = ifos.FILES + "Brand%20Lot%20123%20Report.pdf"
    cached_report = {"epa": {"label": 500.0, "measured": 520.0}, "totox": "8.4"}
    previous = {"id": "P1", "report_url": report_url, "report": cached_report}

    class FakeHttp:
        def get(self, url, accept=None, binary=False):
            if "product?id=P1" in url:
                return (
                    "<style>Blog Fake Product Summary Fake</style>"
                    "<script>const s = 'Product Type: Fake Website';</script>"
                    + _product_page("Omega &amp; Gold", pdf_file=pdf_file)
                )
            raise AssertionError(f"Should not download PDF on cache hit: {url}")

    parse_calls = []
    monkeypatch.setattr(ifos, "parse_report", lambda data: parse_calls.append(data) or {})
    rec = ifos.product(FakeHttp(), "P1", previous=previous)
    assert parse_calls == []
    assert rec["name"] == "Omega & Gold"
    assert rec["report"] == cached_report
    assert rec["report"] is not cached_report
    assert rec["report"]["epa"] is not cached_report["epa"]

    # Retry when report_error was set or report_url changed
    pdf_requests = []

    class RetryHttp:
        def get(self, url, accept=None, binary=False):
            if "product?id=P1" in url:
                return _product_page("Omega Gold", pdf_file="new.pdf")
            if binary:
                pdf_requests.append(url)
                return b"%PDF-new"
            raise AssertionError(url)

    monkeypatch.setattr(ifos, "parse_report", lambda data: {"totox": "5.5"})
    rec2 = ifos.product(RetryHttp(), "P1", previous=previous)
    assert pdf_requests == [ifos.FILES + "new.pdf"]
    assert rec2["report"] == {"totox": "5.5"}


def test_all_brands_stops_early_and_product_linear_time_on_adversarial_html():
    import time

    pages = {1: [{"BrandId": f"B{i}", "Name": f"Brand {i}", "HasIfos": True} for i in range(42)]}
    seen = []

    class PartialHttp:
        def get(self, url, accept=None, binary=False):
            page = int(re.search(r"pageNumber=(\d+)", url).group(1))
            seen.append(page)
            if page not in pages:
                raise AssertionError(f"Should not request page {page}")
            return json.dumps({"list": pages[page]})

    assert len(ifos.all_brands(PartialHttp())) == 42
    assert seen == [1]

    evil = "<body>" + "<script>" * 5000 + "Blog " * 500 + "<h1>Fallback &amp; Name</h1></body>"
    t0 = time.perf_counter()
    rec = ifos.product(type("H", (), {"get": lambda self, u, **k: evil})(), "EVIL0001")
    assert time.perf_counter() - t0 < 0.25
    assert rec["lots"] == 0
