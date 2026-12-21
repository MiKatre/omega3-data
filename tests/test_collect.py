import json

from omega import collect
from omega.http import Blocked


class _DummyCache:
    def get(self, url):
        return None

    def put(self, url, html):
        pass


def _bulevip_src(**extra):
    return {
        "id": "bulevip",
        "name": "Bulevip",
        "country": "ES",
        "kind": "urls",
        "urls": [f"https://bulevip.test/p{i}" for i in range(15)],
        **extra,
    }


def _fake_urls_adapter(src, http, log, fetch_page):
    for url in src["urls"]:
        html = fetch_page(url)
        if html:
            yield {"url": url, "product_name": f"Omega 3 {url}", "price": 19.99}


def test_error_streak_writes_partial_status_in_report(tmp_path, monkeypatch):
    (tmp_path / "catalog.json").write_text(json.dumps({"sources": [_bulevip_src()]}))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "CACHE", tmp_path / ".cache")
    monkeypatch.setattr(collect, "RAW", tmp_path / ".cache" / "raw")
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")
    monkeypatch.setattr(collect.adapters, "urls", _fake_urls_adapter)

    class _FlakyHttp:
        def __init__(self, delay=0, log=None):
            self.calls = 0
            self.stats = {}

        def get(self, url):
            self.calls += 1
            if self.calls <= 3:
                return f"<html>ok {self.calls}</html>"
            raise RuntimeError("connection reset")

    monkeypatch.setattr(collect, "Http", _FlakyHttp)

    rc = collect.main(["--no-browser", "--only", "bulevip", "--workers", "1"])
    assert rc == 0
    report = json.loads((tmp_path / "runs" / "report.json").read_text())
    st = report["sources"][0]
    assert st["id"] == "bulevip"
    assert st["status"] == "partial"
    assert st["offers"] == 3
    assert st["errors"] == 8
    assert "error streak" in st["partial"]


def test_block_streak_sets_partial_status(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "RAW", tmp_path / ".cache" / "raw")
    monkeypatch.setattr(collect.adapters, "urls", _fake_urls_adapter)

    class _BlockedHttp:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            if self.calls <= 2:
                return f"<html>ok {self.calls}</html>"
            raise Blocked("HTTP 429")

    st = collect.run_source(_bulevip_src(), _BlockedHttp(), _DummyCache())
    assert st["status"] == "partial"
    assert st["offers"] == 2
    assert st["blocked"] == 4
    assert "blocked streak" in st["partial"]


def test_time_budget_sets_partial_status(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "RAW", tmp_path / ".cache" / "raw")
    monkeypatch.setattr(collect.adapters, "urls", _fake_urls_adapter)

    times = iter([1000.0, 1001.0, 1002.0, 1500.0, 1501.0, 1502.0, 1503.0])
    monkeypatch.setattr(collect.time, "time", lambda: next(times, 1600.0))

    class _SlowHttp:
        def get(self, url):
            return "<html>ok</html>"

    st = collect.run_source(_bulevip_src(budget_s=480), _SlowHttp(), _DummyCache())
    assert st["status"] == "partial"
    assert st["offers"] == 2
    assert "time budget 480s" in st["partial"]


def test_browser_retry_does_not_clobber_larger_http_raw_file_while_http_updates_raw(tmp_path, monkeypatch):
    raw_dir = tmp_path / ".cache" / "raw"
    raw_dir.mkdir(parents=True)
    raw_path = raw_dir / "bulevip.jsonl"
    prior_lines = [json.dumps({"url": f"https://bulevip.test/http-{i}"}) for i in range(20)]
    raw_path.write_text("\n".join(prior_lines) + "\n")

    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect.adapters, "urls", _fake_urls_adapter)

    class _FlakyBrowser:
        def __init__(self):
            self.calls = 0

        def get(self, url, selector=None):
            self.calls += 1
            if self.calls <= 3:
                return f"<html>ok {self.calls}</html>"
            raise Blocked("HTTP 403")

    # Browser retry with fewer offers must preserve the larger same-run HTTP raw file.
    st = collect.run_source(_bulevip_src(), None, _DummyCache(), browser=_FlakyBrowser())
    assert st["status"] == "partial"
    assert st["offers"] == 3
    kept_lines = [line for line in raw_path.read_text().splitlines() if line.strip()]
    assert len(kept_lines) == 20
    assert "http-0" in kept_lines[0]

    # A fresh HTTP partial run writes its own 3 offers so build.carry_over enforces max_age_days TTL cleanly.
    class _FlakyHttp:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            if self.calls <= 3:
                return f"<html>ok {self.calls}</html>"
            raise Blocked("HTTP 403")

    st_http = collect.run_source(_bulevip_src(), _FlakyHttp(), _DummyCache())
    assert st_http["status"] == "partial"
    assert st_http["offers"] == 3
    new_lines = [line for line in raw_path.read_text().splitlines() if line.strip()]
    assert len(new_lines) == 3


def test_enrichment_block_streak_does_not_mark_complete_shopify_feed_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "RAW", tmp_path / ".cache" / "raw")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")

    def _fake_shopify(src, http, log, fetch_json=None):
        for i in range(6):
            yield {"url": f"https://shop.test/p{i}", "product_name": f"Omega 3 {i}", "price": 19.99}

    monkeypatch.setattr(collect.adapters, "shopify", _fake_shopify)
    monkeypatch.setattr(collect.adapters, "page_offers", lambda src, url, html: [{"text": "EPA 500"}])

    class _PartialEnrichHttp:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            if self.calls == 1:
                return "<html>ok</html>"
            raise Blocked("HTTP 403")

    src = {"id": "shopx", "name": "Shop X", "country": "ES", "kind": "shopify", "url": "https://shop.test"}
    st = collect.run_source(src, _PartialEnrichHttp(), _DummyCache())
    assert st["status"] == "ok"
    assert st["offers"] == 6
    assert "partial" not in st


def test_check_health_full_run_thresholds():
    healthy, _ = collect.check_health(
        [{"id": "a", "offers": 10}, {"id": "b", "offers": 5}, {"id": "c", "offers": 0}],
        min_ratio=0.5,
    )
    assert healthy is True

    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 10}, {"id": "b", "offers": 0}, {"id": "c", "offers": 0}],
        min_ratio=0.5,
    )
    assert healthy is False and "ok ratio" in msg

    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 10}, {"id": "b", "offers": 5}],
        min_sources=3,
    )
    assert healthy is False and "ok sources" in msg

    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 2}, {"id": "b", "offers": 3}],
        min_offers=20,
    )
    assert healthy is False and "offers 5 < min 20" in msg


def test_check_health_partial_and_browser_only_runs():
    healthy, _ = collect.check_health(
        [{"id": "a", "offers": 1}, {"id": "b", "offers": 0}, {"id": "c", "offers": 0}],
        partial=True,
    )
    assert healthy is True

    healthy, _ = collect.check_health([], partial=True)
    assert healthy is True

    # Explicit threshold still applies even on partial runs
    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 1}, {"id": "b", "offers": 0}, {"id": "c", "offers": 0}],
        partial=True,
        min_ratio=0.5,
    )
    assert healthy is False and "ok ratio" in msg

    healthy, _ = collect.check_health(
        [{"id": "a", "offers": 2}, {"id": "b", "offers": 0}, {"id": "c", "offers": 0}],
        browser_only=True,
    )
    assert healthy is True


def test_main_exits_nonzero_when_below_threshold_and_zero_on_partial(tmp_path, monkeypatch):
    catalog = {
        "sources": [
            {"id": "s1", "name": "S1", "country": "ES", "kind": "urls"},
            {"id": "s2", "name": "S2", "country": "ES", "kind": "urls"},
            {"id": "s3", "name": "S3", "country": "FR", "kind": "urls"},
        ]
    }
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")

    def fake_run_source(src, http, cache, browser=None):
        offers = 5 if src["id"] == "s1" else 0
        return {"id": src["id"], "offers": offers, "blocked": 0 if offers else 1, "status": "ok" if offers else "blocked"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)

    assert collect.main(["--no-browser"]) == 1
    assert collect.main(["--no-browser", "--min-ok-ratio", "0.3"]) == 0
    assert collect.main(["--no-browser", "--only", "s1", "s2", "s3"]) == 0
    assert collect.check_health([{"id": "a", "offers": 0}], partial=True, min_offers=0)[0] is True

    import pytest

    with pytest.raises(SystemExit):
        collect.main(["--no-browser", "--min-ok-ratio", "nan"])


def test_page_text_cache_first_skips_html_fetches_for_feed_sources(tmp_path, monkeypatch):
    import pytest

    raw_dir = tmp_path / ".cache" / "raw"
    page_text_dir = tmp_path / "page_text"
    page_text_dir.mkdir(parents=True)
    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect, "PAGE_TEXT", page_text_dir)

    urls = ["https://shop.test/p1", "https://shop.test/p2"]
    cached = {
        urls[0]: {"brand": "BrandA", "gtin": "1111111111111", "text": "EPA 500 mg DHA 250 mg",
                  "fetched_at": "2026-12-20T00:00:00+00:00"},
        urls[1]: {"brand": "BrandB", "gtin": "2222222222222", "text": "EPA 400 mg DHA 300 mg",
                  "fetched_at": "2026-12-20T00:00:00+00:00"},
    }

    def _feed_offers():
        return [
            {"url": urls[0], "product_name": "Omega 3 A", "price": 19.99, "text": "feed A"},
            {"url": urls[0], "product_name": "Omega 3 A 120", "price": 34.99, "text": "feed A2"},
            {"url": urls[1], "product_name": "Omega 3 B", "price": 24.99, "text": "feed B"},
        ]

    monkeypatch.setattr(collect.adapters, "algolia", lambda src, http, log: iter(_feed_offers()))
    monkeypatch.setattr(collect.adapters, "woo", lambda src, http, log: iter(_feed_offers()))
    monkeypatch.setattr(collect.adapters, "shopify", lambda src, http, log, fetch_json=None: iter(_feed_offers()))

    for kind, extra in (
        ("algolia", {"algolia": {"pages": True}}),
        ("woo", {}),
        ("shopify", {}),
    ):
        src_id = f"src-{kind}"
        cache_path = page_text_dir / f"{src_id}.json"
        original_json = json.dumps(cached, ensure_ascii=False, indent=0, sort_keys=True)
        cache_path.write_text(original_json)
        before_mtime_ns = cache_path.stat().st_mtime_ns

        class _NoHtmlHttp:
            def __init__(self):
                self.calls = []

            def get(self, url):
                self.calls.append(url)
                pytest.fail(f"unexpected HTML fetch for cached URL: {url}")

        http = _NoHtmlHttp()
        src = {"id": src_id, "name": src_id, "country": "FR", "kind": kind, "base": "https://shop.test", **extra}
        st = collect.run_source(src, http, _DummyCache())
        assert http.calls == []
        assert st["status"] == "ok"
        assert st["blocked"] == 0
        assert st["pages"] == 0
        assert st["page_text_hits"] == 2
        assert st["offers"] == 3

        rows = [json.loads(line) for line in (raw_dir / f"{src_id}.jsonl").read_text().splitlines()]
        assert rows[0]["gtin"] == "1111111111111"
        assert rows[0]["brand"] == "BrandA"
        assert rows[0]["text"] == "feed A \n EPA 500 mg DHA 250 mg"
        assert rows[1]["gtin"] == "1111111111111"
        assert rows[1]["brand"] == "BrandA"
        assert rows[1]["text"] == "feed A2 \n EPA 500 mg DHA 250 mg"
        assert rows[2]["gtin"] == "2222222222222"
        assert rows[2]["brand"] == "BrandB"
        assert rows[2]["text"] == "feed B \n EPA 400 mg DHA 300 mg"
        # File must not be rewritten when unchanged.
        assert cache_path.read_text() == original_json
        assert cache_path.stat().st_mtime_ns == before_mtime_ns


def test_page_text_persisted_for_woo_and_shopify_and_reused_on_second_run(tmp_path, monkeypatch):
    from datetime import datetime

    raw_dir = tmp_path / ".cache" / "raw"
    page_text_dir = tmp_path / "page_text"
    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect, "PAGE_TEXT", page_text_dir)

    u1, u2 = "https://shop.test/omega-a", "https://shop.test/omega-b"

    def _feed_offers():
        return [
            {"url": u1, "product_name": "Omega A 60", "price": 15.0, "text": "short A"},
            {"url": u1, "product_name": "Omega A 120", "price": 25.0, "text": "short A2"},
            {"url": u2, "product_name": "Omega B", "price": 30.0, "text": "short B"},
        ]

    monkeypatch.setattr(collect.adapters, "woo", lambda src, http, log: iter(_feed_offers()))
    monkeypatch.setattr(collect.adapters, "shopify", lambda src, http, log, fetch_json=None: iter(_feed_offers()))
    monkeypatch.setattr(
        collect.adapters,
        "page_offers",
        lambda src, url, html: [{"gtin": f"gtin-{url[-1]}", "brand": f"Brand-{url[-1]}", "text": f"full {url[-1]}"}],
    )

    for kind in ("woo", "shopify"):
        src_id = f"cold-{kind}"
        src = {"id": src_id, "name": src_id, "country": "ES", "kind": kind, "base": "https://shop.test"}

        class _CountingHttp:
            def __init__(self):
                self.calls = []

            def get(self, url):
                self.calls.append(url)
                return f"<html>{url}</html>"

        http1 = _CountingHttp()
        st1 = collect.run_source(src, http1, _DummyCache())
        assert http1.calls == [u1, u2]
        assert st1["pages"] == 2
        assert st1["page_text_hits"] == 0
        assert st1["status"] == "ok"

        cache_path = page_text_dir / f"{src_id}.json"
        assert cache_path.exists()
        raw_text = cache_path.read_text()
        saved = json.loads(raw_text)
        assert raw_text == json.dumps(saved, ensure_ascii=False, indent=0, sort_keys=True)
        assert set(saved) == {u1, u2}
        for url in (u1, u2):
            assert saved[url]["gtin"] == f"gtin-{url[-1]}"
            assert saved[url]["brand"] == f"Brand-{url[-1]}"
            assert saved[url]["text"] == f"full {url[-1]}"
            dt = datetime.fromisoformat(saved[url]["fetched_at"])
            assert dt.tzinfo is not None

        first_rows = [json.loads(line) for line in (raw_dir / f"{src_id}.jsonl").read_text().splitlines()]

        # Steady-state second run: 0 HTML fetches and identical enriched fields.
        http2 = _CountingHttp()
        st2 = collect.run_source(src, http2, _DummyCache())
        assert http2.calls == []
        assert st2["pages"] == 0
        assert st2["page_text_hits"] == 2
        assert st2["status"] == "ok"
        second_rows = [json.loads(line) for line in (raw_dir / f"{src_id}.jsonl").read_text().splitlines()]
        for r1, r2 in zip(first_rows, second_rows):
            for field in ("gtin", "brand", "text"):
                assert r1[field] == r2[field]


def test_onatera_legacy_cache_hits_avoid_block_streak(tmp_path, monkeypatch):
    raw_dir = tmp_path / ".cache" / "raw"
    page_text_dir = tmp_path / "page_text"
    page_text_dir.mkdir(parents=True)
    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect, "PAGE_TEXT", page_text_dir)

    urls = [f"https://www.onatera.com/FR/fr/produit-omega-{i}" for i in range(6)]
    # Legacy entries without fetched_at, matching data/page_text/onatera.json.
    legacy = {
        u: {"brand": "Onatera", "gtin": f"370000000000{i}", "text": f"EPA 500 DHA 250 #{i}"}
        for i, u in enumerate(urls)
    }
    cache_path = page_text_dir / "onatera.json"
    cache_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=0, sort_keys=True))

    monkeypatch.setattr(
        collect.adapters,
        "algolia",
        lambda src, http, log: iter(
            {"url": u, "product_name": f"Omega {i}", "price": 21.9, "text": "short"}
            for i, u in enumerate(urls)
        ),
    )

    class _AlwaysBlockedHttp:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            raise Blocked("HTTP 403")

    src = {
        "id": "onatera",
        "name": "Onatera",
        "country": "FR",
        "kind": "algolia",
        "base": "https://www.onatera.com",
        "algolia": {"pages": True},
    }
    for ttl in (0, 3600):
        http = _AlwaysBlockedHttp()
        st = collect.run_source(src, http, _DummyCache(), page_text_ttl=ttl)
        assert http.calls == 0
        assert st["status"] == "ok"
        assert st["blocked"] == 0
        assert st["pages"] == 0
        assert st["page_text_hits"] == 6
        assert "partial" not in st


def test_page_text_ttl_and_refresh_fallback_on_blocked(tmp_path, monkeypatch):
    raw_dir = tmp_path / ".cache" / "raw"
    page_text_dir = tmp_path / "page_text"
    page_text_dir.mkdir(parents=True)
    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect, "PAGE_TEXT", page_text_dir)

    u_stale = "https://woo.test/stale"
    u_fresh = "https://woo.test/fresh"
    initial = {
        u_stale: {
            "brand": "OldBrand",
            "gtin": "1000000000001",
            "text": "Old EPA 300",
            "fetched_at": "2020-01-01T00:00:00+00:00",
        },
        u_fresh: {
            "brand": "FreshBrand",
            "gtin": "2000000000002",
            "text": "Fresh EPA 600",
            "fetched_at": collect.now(),
        },
    }
    cache_path = page_text_dir / "wooshop.json"
    cache_path.write_text(json.dumps(initial, ensure_ascii=False, indent=0, sort_keys=True))

    def _feed():
        return [
            {"url": u_stale, "product_name": "Stale Omega", "price": 20.0, "text": "feed1"},
            {"url": u_fresh, "product_name": "Fresh Omega", "price": 25.0, "text": "feed2"},
        ]

    monkeypatch.setattr(collect.adapters, "woo", lambda src, http, log: iter(_feed()))
    monkeypatch.setattr(
        collect.adapters,
        "page_offers",
        lambda src, url, html: [{"gtin": "9999999999999", "brand": "NewBrand", "text": "Updated EPA 800"}],
    )
    src = {"id": "wooshop", "name": "WooShop", "country": "ES", "kind": "woo", "base": "https://woo.test"}

    # 1. Expired TTL + Blocked -> attempts fetch only for stale URL, retains prior cached entry.
    class _BlockedHttp:
        def __init__(self):
            self.calls = []

        def get(self, url):
            self.calls.append(url)
            raise Blocked("HTTP 403")

    http_blocked = _BlockedHttp()
    st = collect.run_source(src, http_blocked, _DummyCache(), page_text_ttl=86400)
    assert http_blocked.calls == [u_stale]
    assert st["page_text_hits"] == 1
    assert st["blocked"] == 1
    assert st["status"] == "ok"
    rows = [json.loads(line) for line in (raw_dir / "wooshop.jsonl").read_text().splitlines()]
    assert rows[0]["brand"] == "OldBrand"
    assert rows[0]["gtin"] == "1000000000001"
    assert "Old EPA 300" in rows[0]["text"]
    assert json.loads(cache_path.read_text())[u_stale]["text"] == "Old EPA 300"

    # 2. Forced refresh + Blocked -> attempts fetch for both URLs, keeps both cached entries.
    http_blocked2 = _BlockedHttp()
    st_ref_blocked = collect.run_source(src, http_blocked2, _DummyCache(), refresh_page_text=True)
    assert http_blocked2.calls == [u_stale, u_fresh]
    assert st_ref_blocked["page_text_hits"] == 0
    assert st_ref_blocked["blocked"] == 2
    assert st_ref_blocked["status"] == "blocked: product pages"
    rows_ref = [json.loads(line) for line in (raw_dir / "wooshop.jsonl").read_text().splitlines()]
    assert rows_ref[0]["brand"] == "OldBrand"
    assert rows_ref[1]["brand"] == "FreshBrand"
    assert json.loads(cache_path.read_text())[u_stale]["text"] == "Old EPA 300"

    # 3. Expired TTL + successful fetch -> refreshes stale entry and persists new fetched_at.
    class _OkHttp:
        def __init__(self):
            self.calls = []

        def get(self, url):
            self.calls.append(url)
            return "<html>fresh</html>"

    http_ok = _OkHttp()
    st_ok = collect.run_source(src, http_ok, _DummyCache(), page_text_ttl=86400)
    assert http_ok.calls == [u_stale]
    assert st_ok["pages"] == 1
    assert st_ok["page_text_hits"] == 1
    saved_after = json.loads(cache_path.read_text())
    assert saved_after[u_stale]["text"] == "Updated EPA 800"
    assert saved_after[u_stale]["brand"] == "NewBrand"
    assert saved_after[u_stale]["fetched_at"] != "2020-01-01T00:00:00+00:00"
    assert saved_after[u_fresh]["text"] == "Fresh EPA 600"


def test_main_page_text_cli_and_env_options(tmp_path, monkeypatch):
    import pytest

    catalog = {"sources": [{"id": "s1", "name": "S1", "country": "ES", "kind": "woo"}]}
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")

    seen = []

    def fake_run_source(src, http, cache, browser=None, **kw):
        seen.append(kw)
        return {"id": src["id"], "offers": 1, "blocked": 0, "status": "ok"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)
    monkeypatch.delenv("OMEGA_PAGE_TEXT_TTL", raising=False)

    assert collect.main(["--no-browser", "--page-text-ttl", "3600", "--refresh-page-text"]) == 0
    assert seen[-1] == {"page_text_ttl": 3600, "refresh_page_text": True}

    monkeypatch.setenv("OMEGA_PAGE_TEXT_TTL", "7200")
    assert collect.main(["--no-browser"]) == 0
    assert seen[-1] == {"page_text_ttl": 7200}

    with pytest.raises(SystemExit):
        collect.main(["--no-browser", "--page-text-ttl", "-10"])

