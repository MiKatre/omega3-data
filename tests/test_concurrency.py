import asyncio
import concurrent.futures as cf
import json
import threading
import time
from types import SimpleNamespace

import pytest

from omega import adapters, collect
from omega.browser import DEFAULT_READY_SELECTOR, Browser
from omega.http import Blocked, Http
from omega.netsec import UnsafeURLError


@pytest.fixture(autouse=True)
def _mock_public_dns(monkeypatch):
    monkeypatch.setattr(
        "omega.netsec.socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))],
    )


def test_http_releases_host_lock_across_io_and_bounds_concurrency():
    max_conc = 3
    active = 0
    peak = 0
    in_use_sessions = set()
    session_overlap = False
    dispatch_times = []
    mu = threading.Lock()
    barrier = threading.Barrier(max_conc, timeout=3.0)

    class ConcurrentSession:
        def __init__(self, idx):
            self.idx = idx
            self.cookies = {}

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            nonlocal active, peak, session_overlap
            with mu:
                if self.idx in in_use_sessions:
                    session_overlap = True
                in_use_sessions.add(self.idx)
                active += 1
                peak = max(peak, active)
                dispatch_times.append(time.monotonic())
            try:
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                time.sleep(0.08)
                return SimpleNamespace(status_code=200, content=b"<html>ok</html>", headers={}, encoding="utf-8")
            finally:
                with mu:
                    active -= 1
                    in_use_sessions.discard(self.idx)

    created = 0

    def factory():
        nonlocal created
        created += 1
        return ConcurrentSession(created)

    h = Http(delay=0.03, max_concurrency=max_conc)
    h._new_session = factory

    urls = [f"https://shop.test/p{i}" for i in range(6)]
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(h.get, urls))

    assert results == ["<html>ok</html>"] * 6
    assert peak == max_conc
    assert created == max_conc
    assert session_overlap is False
    assert h.stats["shop.test"]["ok"] == 6
    dispatch_times.sort()
    assert dispatch_times[2] - dispatch_times[0] >= 0.045


def test_http_retry_after_throttles_subsequent_requests(monkeypatch):
    sleeps = []
    monkeypatch.setattr("omega.http.time.sleep", sleeps.append)

    class FlakySession:
        def __init__(self):
            self.calls = 0

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(status_code=429, content=b"", headers={"Retry-After": "12"}, encoding="utf-8")
            return SimpleNamespace(status_code=200, content=b"ok", headers={}, encoding="utf-8")

    h = Http(delay=0.2, max_concurrency=2)
    h.sessions["rate.test"] = FlakySession()

    with pytest.raises(Blocked):
        h.get("https://rate.test/a", retries=2)
    assert sleeps == []
    assert h._host_delays["rate.test"] >= 0.4

    assert h.get("https://rate.test/b") == "ok"
    assert len(sleeps) == 1
    assert 10.0 <= sleeps[0] <= 12.5


def test_http_seeds_cookies_across_pooled_sessions():
    seen_cookies = []
    mu = threading.Lock()
    barrier = threading.Barrier(3, timeout=3.0)

    class CookieSession:
        def __init__(self, idx):
            self.idx = idx
            self.cookies = {}

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            if url.endswith("/warmup"):
                self.cookies["sid"] = "abc123"
                return SimpleNamespace(status_code=200, content=b"warm", headers={}, encoding="utf-8")
            with mu:
                seen_cookies.append((self.idx, dict(self.cookies)))
            barrier.wait()
            return SimpleNamespace(status_code=200, content=b"page", headers={}, encoding="utf-8")

    created = 0

    def factory():
        nonlocal created
        created += 1
        return CookieSession(created)

    h = Http(delay=0, max_concurrency=3)
    h._new_session = factory

    assert h.get("https://cookie.test/warmup") == "warm"
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        res = list(ex.map(h.get, [f"https://cookie.test/p{i}" for i in range(3)]))

    assert res == ["page"] * 3
    assert created == 3
    assert all(c.get("sid") == "abc123" for _, c in seen_cookies)


def test_sitemap_urls_and_crawl_pages_fetch_concurrently_in_deterministic_order():
    xml_barrier = threading.Barrier(3, timeout=3.0)
    page_barrier = threading.Barrier(3, timeout=3.0)

    root_xml = (
        "<sitemapindex>"
        "<sitemap><loc>https://shop.test/sm-1.xml</loc></sitemap>"
        "<sitemap><loc>https://shop.test/sm-2.xml</loc></sitemap>"
        "<sitemap><loc>https://shop.test/sm-3.xml</loc></sitemap>"
        "</sitemapindex>"
    )
    child_xmls = {
        "https://shop.test/sm-1.xml": "<urlset><url><loc>https://shop.test/omega-3-c</loc></url></urlset>",
        "https://shop.test/sm-2.xml": "<urlset><url><loc>https://shop.test/omega-3-a</loc></url></urlset>",
        "https://shop.test/sm-3.xml": "<urlset><url><loc>https://shop.test/omega-3-b</loc></url></urlset>",
    }

    def fetch_xml(u):
        if u.endswith("sitemap.xml"):
            return root_xml
        xml_barrier.wait()
        return child_xmls[u]

    def make_html(title, price):
        ld = {"@type": "Product", "name": title, "offers": {"@type": "Offer", "price": str(price), "priceCurrency": "EUR"}}
        return f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><h1>{title}</h1></body></html>'

    delays = {
        "https://shop.test/omega-3-a": 0.08,
        "https://shop.test/omega-3-b": 0.04,
        "https://shop.test/omega-3-c": 0.0,
    }

    def fetch_page(u):
        page_barrier.wait()
        time.sleep(delays[u])
        suffix = u[-1].upper()
        return make_html(f"Omega 3 {suffix}", 10.0)

    src = {
        "id": "shop",
        "base": "https://shop.test",
        "sitemaps": ["https://shop.test/sitemap.xml"],
        "in_source_workers": 3,
    }
    offers = list(adapters.sitemap(src, None, lambda *a: None, fetch_page=fetch_page, fetch_xml=fetch_xml))
    assert [o["url"] for o in offers] == [
        "https://shop.test/omega-3-a",
        "https://shop.test/omega-3-b",
        "https://shop.test/omega-3-c",
    ]


def test_woo_batches_variation_lookups_concurrently_in_order():
    base = "https://woo.test"
    var_barrier = threading.Barrier(3, timeout=3.0)
    var_delays = {101: 0.06, 102: 0.03, 103: 0.0}

    class ConcurrentWooHttp:
        def get(self, url, *, accept=None, retries=2, binary=False, allow_404=False):
            if url.endswith("&page=1"):
                return json.dumps([
                    {
                        "id": 1,
                        "name": "Omega 3 Marine",
                        "slug": "omega-3-marine",
                        "permalink": f"{base}/p/omega-3/",
                        "short_description": "<p>Omega 3 EPA DHA</p>",
                        "description": "",
                        "categories": [],
                        "prices": {"price": "1900", "currency_minor_unit": 2, "currency_code": "EUR"},
                        "is_in_stock": True,
                        "images": [],
                        "variations": [{"id": 101}, {"id": 102}, {"id": 103}],
                    }
                ])
            if url.endswith("&page=2"):
                return "[]"
            vid = int(url.rsplit("/", 1)[-1])
            var_barrier.wait()
            time.sleep(var_delays[vid])
            return json.dumps({
                "id": vid,
                "variation": f"size: {vid} caps",
                "permalink": f"{base}/p/omega-3/?v={vid}",
                "sku": f"SKU-{vid}",
                "prices": {"price": str(vid * 10), "currency_minor_unit": 2, "currency_code": "EUR"},
                "is_in_stock": True,
                "images": [],
            })

    offers = list(adapters.woo({"id": "woo", "base": base, "in_source_workers": 3}, ConcurrentWooHttp(), lambda *a: None))
    assert [o["sku"] for o in offers] == ["SKU-101", "SKU-102", "SKU-103"]


def test_post_feed_enrichment_deduplicates_and_fetches_concurrently(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "RAW", tmp_path / "raw")
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")

    def fake_algolia(src, http, log):
        for i in range(3):
            for variant in ("60 caps", "120 caps"):
                yield {
                    "url": f"https://alg.test/omega-{i}",
                    "product_name": f"Omega 3 {i}",
                    "variant_name": variant,
                    "brand": None,
                    "gtin": None,
                    "price": 19.99,
                    "text": "base",
                }

    monkeypatch.setattr(collect.adapters, "algolia", fake_algolia)

    barrier = threading.Barrier(3, timeout=3.0)
    fetched = []
    mu = threading.Lock()

    class ConcurrentEnrichHttp:
        def get(self, url):
            with mu:
                fetched.append(url)
            barrier.wait()
            idx = url.rsplit("-", 1)[-1]
            ld = {
                "@type": "Product",
                "name": f"Omega 3 {idx}",
                "brand": {"@type": "Brand", "name": f"Brand{idx}"},
                "gtin13": f"000000000000{idx}",
                "description": f"EPA 500mg DHA 250mg #{idx}",
                "offers": {"@type": "Offer", "price": "19.99", "priceCurrency": "EUR"},
            }
            return f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><h1>Omega 3 {idx}</h1></body></html>'

    src = {
        "id": "algshop",
        "name": "AlgShop",
        "country": "FR",
        "kind": "algolia",
        "base": "https://alg.test",
        "algolia": {"pages": True},
        "in_source_workers": 3,
    }
    st = collect.run_source(src, ConcurrentEnrichHttp(), collect.PageCache(0))
    assert st["status"] == "ok"
    assert st["pages"] == 3
    assert len(fetched) == 3

    rows = [json.loads(line) for line in (tmp_path / "raw" / "algshop.jsonl").read_text().splitlines()]
    assert len(rows) == 6
    assert rows[0]["brand"] == "Brand0" and rows[1]["brand"] == "Brand0"
    assert rows[0]["gtin"] == "0000000000000"
    assert "EPA 500mg DHA 250mg #2" in rows[5]["text"]

    saved = json.loads((tmp_path / "page_text" / "algshop.json").read_text())
    assert set(saved) == {f"https://alg.test/omega-{i}" for i in range(3)}


def test_page_cache_put_is_atomic(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    cache = collect.PageCache(max_age=3600)
    url = "https://shop.test/product"

    def writer(i):
        cache.put(url, f"<html>version {i} " + ("x" * 1000) + "</html>")

    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(writer, range(24)))

    assert not list((tmp_path / "html").glob("*.tmp"))
    content = cache.get(url)
    assert content is not None and content.startswith("<html>version ") and content.endswith("</html>")


def test_browser_multi_tab_readiness_wait_and_unsafe_url_rejection():
    br = Browser(max_tabs=3)
    br._start_loop()
    try:
        active = 0
        peak = 0
        timeouts_called = []
        selectors_waited = []

        class FakeAsyncPage:
            def __init__(self, idx):
                self.idx = idx
                self._html = ""
                self.url = ""

            async def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep(0.08 if url.endswith("0") else 0.04)
                    self.url = url
                    if "blocked" in url:
                        self._html = "<html><title>Just a moment...</title><body>cf-chl-opt</body></html>"
                        return SimpleNamespace(status=403, url=url)
                    self._html = f"<html><body><h1>Product {url[-1]}</h1></body></html>"
                    return SimpleNamespace(status=200, url=url)
                finally:
                    active -= 1

            async def wait_for_selector(self, selector, state="attached", timeout=2500):
                selectors_waited.append((selector, state, timeout))

            async def wait_for_timeout(self, ms):
                timeouts_called.append(ms)

            async def content(self):
                return self._html

        async def setup_fake_pool():
            br._relaunch_lock = asyncio.Lock()
            br._raw_lock = asyncio.Lock()
            br._pages = [FakeAsyncPage(i) for i in range(3)]
            br.page = br._pages[0]
            br._tab_pool = asyncio.Queue()
            br._generation = 1
            for p in br._pages:
                br._tab_pool.put_nowait((br._generation, p))

        br._run(setup_fake_pool())

        urls = [f"https://shop.test/p{i}" for i in range(6)]
        t0 = time.monotonic()
        results = br.get_many(urls)
        elapsed = time.monotonic() - t0

        assert len(results) == 6
        assert [f"Product {i}" in results[i] for i in range(6)] == [True] * 6
        assert peak == 3
        assert timeouts_called == []
        assert all(s == DEFAULT_READY_SELECTOR and st == "attached" for s, st, _ in selectors_waited)
        assert elapsed < 0.35

        # Unsafe URLs are rejected immediately without retry or tab leak
        with pytest.raises(UnsafeURLError):
            br.get("http://127.0.0.1/secret")
        assert br._tab_pool.qsize() == 3

        async def noop_relaunch():
            br._generation += 1
            br._drain_tab_pool()
            for p in br._pages:
                br._tab_pool.put_nowait((br._generation, p))

        br._alaunch = noop_relaunch
        import omega.browser as br_mod

        orig_sleep = asyncio.sleep

        async def fast_sleep(sec):
            await orig_sleep(0)

        orig_mod_sleep = br_mod.asyncio.sleep
        br_mod.asyncio.sleep = fast_sleep
        try:
            with pytest.raises(Blocked):
                br.get("https://shop.test/blocked")
        finally:
            br_mod.asyncio.sleep = orig_mod_sleep

        assert 6000 in timeouts_called
    finally:
        br._stop_loop()


def test_http_pooled_cookie_merge_does_not_clobber_fresh_or_disjoint_cookies():
    barrier = threading.Barrier(2, timeout=3.0)

    class DiffCookieSession:
        def __init__(self):
            self.cookies = {"sid": "v1"}

        def get(self, url, headers=None, timeout=None, allow_redirects=True):
            barrier.wait()
            if url.endswith("/fresh"):
                self.cookies["sid"] = "v2_fresh"
                self.cookies["a"] = "1"
            else:
                # S2 arrives second without modifying sid, adding disjoint cookie b
                time.sleep(0.05)
                self.cookies["b"] = "2"
            return SimpleNamespace(status_code=200, content=b"ok", headers={}, encoding="utf-8")

    h = Http(delay=0, max_concurrency=2)
    h._new_session = DiffCookieSession
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        list(ex.map(h.get, ["https://merge.test/fresh", "https://merge.test/other"]))

    # Fresh sid=v2_fresh must not be overwritten back to v1, and both a & b must persist.
    assert h._cookies["merge.test"][("", "", "sid")] == ("sid", "v2_fresh")
    assert h._cookies["merge.test"][("", "", "a")] == ("a", "1")
    assert h._cookies["merge.test"][("", "", "b")] == ("b", "2")


def test_browser_relaunch_does_not_deadlock_waiting_callers():
    br = Browser(max_tabs=2)
    br._start_loop()
    try:
        hit_first = True

        class RelaunchPage:
            def __init__(self):
                self.url = ""
                self._html = ""

            async def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                nonlocal hit_first
                self.url = url
                if url.endswith("/trigger") and hit_first:
                    hit_first = False
                    self._html = "<html><title>Just a moment...</title><body>cf-chl-opt</body></html>"
                    return SimpleNamespace(status=403, url=url)
                await asyncio.sleep(0.03)
                self._html = f"<html><body><h1>{url}</h1></body></html>"
                return SimpleNamespace(status=200, url=url)

            async def wait_for_selector(self, selector, state="attached", timeout=2500):
                pass

            async def wait_for_timeout(self, ms):
                pass

            async def content(self):
                return self._html

        async def setup():
            br._relaunch_lock = asyncio.Lock()
            br._raw_lock = asyncio.Lock()
            br._tab_pool = asyncio.Queue()
            br._generation = 1
            br._pages = [RelaunchPage() for _ in range(2)]
            br.page = br._pages[0]
            for p in br._pages:
                br._tab_pool.put_nowait((br._generation, p))

        async def fake_relaunch():
            br._generation += 1
            br._drain_tab_pool()
            br._pages = [RelaunchPage() for _ in range(2)]
            br.page = br._pages[0]
            for p in br._pages:
                br._tab_pool.put_nowait((br._generation, p))

        br._run(setup())
        br._alaunch = fake_relaunch

        import omega.browser as br_mod

        orig_sleep = br_mod.asyncio.sleep

        async def fast_sleep(sec):
            await orig_sleep(0)

        br_mod.asyncio.sleep = fast_sleep
        try:
            # 3 concurrent callers on max_tabs=2 while caller 1 triggers relaunch must all finish without deadlock.
            with cf.ThreadPoolExecutor(max_workers=3) as ex:
                futs = [
                    ex.submit(br.get, "https://relaunch.test/trigger"),
                    ex.submit(br.get, "https://relaunch.test/p2"),
                    ex.submit(br.get, "https://relaunch.test/p3"),
                ]
                results = [f.result(timeout=5.0) for f in futs]
            assert all("<h1>https://relaunch.test/" in r for r in results)
        finally:
            br_mod.asyncio.sleep = orig_sleep
    finally:
        br._stop_loop()


def test_time_budget_between_fetch_batch_waves_marks_source_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "RAW", tmp_path / "raw")
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")

    clock = [1000.0]
    monkeypatch.setattr("omega.collect.time.time", lambda: clock[0])
    wave_barrier = threading.Barrier(2, timeout=3.0)

    class SlowHttp:
        def get(self, url):
            # Both workers in wave 1 enter get() before budget expires; wave 1 finishes past budget.
            wave_barrier.wait()
            clock[0] = 1050.0
            return '<html><body><h1>Omega 3</h1><script type="application/ld+json">{"@type":"Product","name":"Omega 3","offers":{"@type":"Offer","price":"15.0","priceCurrency":"EUR"}}</script></body></html>'

    src = {
        "id": "slow",
        "name": "Slow",
        "country": "ES",
        "kind": "urls",
        "base": "https://slow.test",
        "urls": ["https://slow.test/p1", "https://slow.test/p2", "https://slow.test/p3"],
        "in_source_workers": 2,
        "budget_s": 40,
    }
    st = collect.run_source(src, SlowHttp(), collect.PageCache(0))
    assert st.get("partial") and "time budget" in st["partial"]
    assert st["pages"] == 2
