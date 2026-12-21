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


def test_shopify_sources_run_concurrently_up_to_semaphore_limit(tmp_path, monkeypatch):
    import threading

    limit = 3
    sources = [
        {"id": f"shop-{i}", "name": f"Shop {i}", "country": "FR", "kind": "shopify", "base": f"https://s{i}.test"}
        for i in range(7)
    ]
    (tmp_path / "catalog.json").write_text(json.dumps({"sources": sources}))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")
    monkeypatch.setattr(collect, "SHOPIFY_CONCURRENCY", limit)
    monkeypatch.setenv("OMEGA_DELAY", "0")

    lock = threading.Lock()
    active = 0
    max_active = 0
    barrier = threading.Barrier(limit, timeout=2.0)
    barrier_reached = False

    def fake_run_source(src, http, cache, browser=None):
        nonlocal active, max_active, barrier_reached
        with lock:
            active += 1
            if active > max_active:
                max_active = active
            should_wait = not barrier_reached
        if should_wait:
            try:
                barrier.wait()
                with lock:
                    barrier_reached = True
            except threading.BrokenBarrierError:
                pass
        with lock:
            active -= 1
        return {"id": src["id"], "offers": 1, "blocked": 0, "status": "ok", "via": "http"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)
    rc = collect.main(["--no-browser", "--workers", "7"])
    assert rc == 0
    assert barrier_reached is True
    assert max_active == limit


def test_shopify_start_pacing_does_not_hold_lock_across_sleep(tmp_path, monkeypatch):
    import threading

    sources = [
        {"id": f"shop-{i}", "name": f"Shop {i}", "country": "FR", "kind": "shopify", "base": f"https://s{i}.test"}
        for i in range(3)
    ]
    (tmp_path / "catalog.json").write_text(json.dumps({"sources": sources}))
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")
    monkeypatch.setattr(collect, "SHOPIFY_CONCURRENCY", 3)
    monkeypatch.setenv("OMEGA_DELAY", "1.0")

    # Fixed monotonic clock forces threads 2 and 3 to sleep (1.0s and 2.0s) concurrently.
    monkeypatch.setattr(collect.time, "monotonic", lambda: 100.0)
    sleeps = []
    sleeps_lock = threading.Lock()
    both_sleeping = threading.Barrier(2, timeout=2.0)

    def fake_sleep(seconds):
        with sleeps_lock:
            sleeps.append(seconds)
        # If the pacing lock were held during sleep, the second sleeping thread could never reach this barrier.
        both_sleeping.wait()

    monkeypatch.setattr(collect.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        collect,
        "run_source",
        lambda src, http, cache, browser=None: {"id": src["id"], "offers": 1, "blocked": 0, "status": "ok"},
    )

    rc = collect.main(["--no-browser", "--workers", "3"])
    assert rc == 0
    assert sorted(sleeps) == [1.0, 2.0]


def test_browser_only_skips_http_only_zero_offer_feeds(tmp_path, monkeypatch):
    import sys
    from types import ModuleType

    (tmp_path / "runs").mkdir()
    catalog = {
        "sources": [
            {"id": "woo-feed-blocked", "name": "Woo0", "country": "ES", "kind": "woo", "base": "https://w0.test"},
            {"id": "algolia-feed-blocked", "name": "Alg0", "country": "FR", "kind": "algolia", "base": "https://a0.test"},
            {"id": "woo-pages-blocked", "name": "WooP", "country": "ES", "kind": "woo", "base": "https://wp.test"},
            {"id": "sitemap-blocked", "name": "Site", "country": "FR", "kind": "sitemap", "base": "https://sm.test"},
            {"id": "shopify-blocked", "name": "Shop", "country": "FR", "kind": "shopify", "base": "https://sh.test"},
        ]
    }
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    prev_report = {
        "sources": [
            {"id": "woo-feed-blocked", "offers": 0, "pages": 0, "blocked": 1, "status": "blocked: HTTP 403"},
            {"id": "algolia-feed-blocked", "offers": 0, "pages": 0, "blocked": 1, "status": "blocked: HTTP 403"},
            {"id": "woo-pages-blocked", "offers": 5, "pages": 0, "blocked": 4, "status": "blocked: product pages"},
            {"id": "sitemap-blocked", "offers": 0, "pages": 0, "blocked": 1, "status": "blocked: HTTP 403"},
            {"id": "shopify-blocked", "offers": 0, "pages": 0, "blocked": 1, "status": "blocked: HTTP 429"},
        ]
    }
    (tmp_path / "runs" / "report.json").write_text(json.dumps(prev_report))

    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "HTML", tmp_path / ".cache" / "html")

    class DummyBrowser:
        def __init__(self, log=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    fake_mod = ModuleType("omega.browser")
    fake_mod.Browser = DummyBrowser
    monkeypatch.setitem(sys.modules, "omega.browser", fake_mod)

    ran = []

    def fake_run_source(src, http, cache, browser=None):
        ran.append(src["id"])
        return {"id": src["id"], "offers": 1, "blocked": 0, "status": "ok", "via": "browser"}

    monkeypatch.setattr(collect, "run_source", fake_run_source)
    rc = collect.main(["--browser-only"])
    assert rc == 0
    assert ran == ["woo-pages-blocked", "sitemap-blocked", "shopify-blocked"]
