"""Headless Chromium fetcher with multi-tab async Playwright pool and SSRF route/redirect guards."""

import asyncio
import os
import random
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .http import BLOCK_MARKERS, MAX_REDIRECTS, REDIRECT_STATUSES, Blocked, FetchError
from .netsec import UnsafeURLError, validate_url

INIT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['es-ES', 'es', 'fr', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
"""
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)
DEFAULT_READY_SELECTOR = 'script[type="application/ld+json"], h1'
DEFAULT_MAX_TABS = 3
DEFAULT_READY_TIMEOUT_MS = 2500
EXPLICIT_SELECTOR_TIMEOUT_MS = 8000

_MANUAL_FETCH_JS = (
    "async u => { const r = await fetch(u, {credentials: 'include', redirect: 'manual'}); "
    "if (r.type === 'opaqueredirect') return [302, '', '']; "
    "const loc = r.headers ? (r.headers.get('location') || '') : ''; "
    "if (r.status >= 300 && r.status < 400) return [r.status, '', loc]; "
    "return [r.status, await r.text(), '']; }"
)


def _same_site_host(origin_a, origin_b):
    """True when two origins differ only by a leading www. (not a cross-TLD geo-redirect)."""
    a, b = urlsplit(origin_a), urlsplit(origin_b)
    return a.scheme == b.scheme and a.netloc.lower().removeprefix("www.") == b.netloc.lower().removeprefix("www.")


def _resolve_chromium_executable(pw):
    env_path = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", "").strip()
    if env_path and Path(env_path).exists():
        return env_path
    bundled = getattr(pw.chromium, "executable_path", None)
    if bundled and Path(bundled).exists():
        return None
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).exists():
            return candidate
    return None


def _validate_landed(resp, page):
    landed_url = getattr(resp, "url", None) or getattr(page, "url", None)
    if isinstance(landed_url, str) and landed_url and landed_url != "about:blank":
        validate_url(landed_url)


class Browser:
    def __init__(self, log=None, headless=True, raw_delay=1.0, max_tabs=DEFAULT_MAX_TABS):
        self.log = log or (lambda *a: None)
        self.headless = headless
        self.raw_delay = raw_delay
        self.max_tabs = max(1, int(max_tabs))
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self._pages = []
        self._loop = None
        self._thread = None
        self._tab_pool = None
        self._relaunch_lock = None
        self._raw_lock = None
        self._generation = 0
        self.count = 0
        self._origins = set()
        self._canonical = {}
        self._direct = set()
        self._last_raw = 0.0

    def _route_allowed(self, req):
        if req.resource_type in ("image", "media", "font"):
            return False
        if isinstance(req.url, str) and req.url.startswith(("blob:", "data:")):
            return True
        try:
            validate_url(req.url)
        except UnsafeURLError as e:
            self.log(f"browser blocked unsafe request {req.url}: {e}")
            return False
        return True

    def _handle_route(self, route):
        if self._route_allowed(route.request):
            route.continue_()
        else:
            route.abort()

    async def _ahandle_route(self, route):
        req = route.request
        if req.resource_type in ("image", "media", "font"):
            allowed = False
        elif isinstance(req.url, str) and req.url.startswith(("blob:", "data:")):
            allowed = True
        else:
            try:
                await asyncio.to_thread(validate_url, req.url)
                allowed = True
            except UnsafeURLError as e:
                self.log(f"browser blocked unsafe request {req.url}: {e}")
                allowed = False
        try:
            if allowed:
                await route.continue_()
            else:
                await route.abort()
        except Exception:
            pass

    def _start_loop(self):
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner():
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=_runner, name="omega-browser-loop", daemon=True)
        thread.start()
        ready.wait()
        self._loop = loop
        self._thread = thread

    def _run(self, coro):
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result()

    def __enter__(self):
        self._start_loop()
        try:
            self._run(self._astart())
        except Exception:
            try:
                self._run(self._aclose())
            except Exception:
                pass
            self._stop_loop()
            raise
        return self

    async def _astart(self):
        from playwright.async_api import async_playwright

        self._relaunch_lock = asyncio.Lock()
        self._raw_lock = asyncio.Lock()
        self._tab_pool = asyncio.Queue()
        self.pw = await async_playwright().start()
        await self._alaunch()

    def _drain_tab_pool(self):
        if self._tab_pool is None:
            return
        while True:
            try:
                self._tab_pool.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _alaunch(self):
        if self._tab_pool is None:
            self._tab_pool = asyncio.Queue()
        # Advance generation and drain stale tabs before closing so failed launches never return closed pages.
        self._generation += 1
        self._drain_tab_pool()
        old_browser = self.browser
        self.browser = None
        self.context = None
        self.page = None
        self._pages = []
        self._origins.clear()
        self._canonical.clear()
        self._direct.clear()
        self._last_raw = 0.0
        if old_browser:
            try:
                await old_browser.close()
            except Exception:
                pass
        try:
            launch_args = ["--disable-blink-features=AutomationControlled"]
            launch_kwargs = {"headless": self.headless, "args": launch_args}
            exec_path = _resolve_chromium_executable(self.pw)
            if exec_path:
                launch_kwargs["executable_path"] = exec_path
            self.browser = await self.pw.chromium.launch(**launch_kwargs)
            self.context = await self.browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent=UA,
                locale="es-ES",
                timezone_id="Europe/Madrid",
                extra_http_headers={"Accept-Language": "es-ES,es;q=0.9,fr;q=0.8,en;q=0.7"},
            )
            await self.context.add_init_script(INIT)
            await self.context.route("**/*", self._ahandle_route)
            self._pages = [await self.context.new_page() for _ in range(self.max_tabs)]
            self.page = self._pages[0]
            for p in self._pages:
                self._tab_pool.put_nowait((self._generation, p))
        except Exception:
            # Wake any coroutines awaiting a tab on the persistent queue so they never deadlock.
            for _ in range(self.max_tabs):
                self._tab_pool.put_nowait((self._generation, None))
            raise

    async def _checkout_tab(self):
        while True:
            item = await self._tab_pool.get()
            if isinstance(item, tuple) and len(item) == 2:
                gen, page = item
            else:
                gen, page = self._generation, item
            if gen != self._generation:
                continue
            if page is None:
                async with self._relaunch_lock:
                    if self.browser is None and self._generation == gen:
                        await self._alaunch()
                continue
            return gen, page

    def _checkin_tab(self, gen, page):
        if page is not None and self._generation == gen:
            self._tab_pool.put_nowait((gen, page))

    def _stop_loop(self):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread is not None:
                self._thread.join(timeout=10)
            if not self._loop.is_running():
                self._loop.close()
            self._loop = None
            self._thread = None

    async def _aclose(self):
        try:
            if self.browser:
                await self.browser.close()
        finally:
            self.browser = None
            self.context = None
            self.page = None
            self._pages = []
            if self.pw:
                await self.pw.stop()
                self.pw = None

    def __exit__(self, *exc):
        if self._loop is not None:
            try:
                self._run(self._aclose())
            finally:
                self._stop_loop()

    async def _aget_on_page(self, page, url, wait_ms=None, selector=None):
        validate_url(url)
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        _validate_landed(resp, page)
        target_selector = selector or DEFAULT_READY_SELECTOR
        ready_timeout = EXPLICIT_SELECTOR_TIMEOUT_MS if selector else DEFAULT_READY_TIMEOUT_MS
        try:
            await page.wait_for_selector(target_selector, state="attached", timeout=ready_timeout)
        except Exception:
            pass
        if wait_ms is not None:
            delay_ms = random.randint(*wait_ms) if isinstance(wait_ms, (tuple, list)) else int(wait_ms)
            if delay_ms > 0:
                await page.wait_for_timeout(delay_ms)
        html = await page.content()
        status = resp.status if resp else 0
        self.count += 1
        if status in (403, 429) or (len(html) < 40000 and BLOCK_MARKERS.search(html)):
            await page.wait_for_timeout(6000)
            html = await page.content()
            if len(html) < 40000 and BLOCK_MARKERS.search(html):
                raise Blocked(f"browser challenge {status} {url}")
        if status == 404:
            return None
        return html

    async def _aget(self, url, wait_ms=None, selector=None):
        validate_url(url)
        for attempt in range(2):
            gen, page = await self._checkout_tab()
            try:
                return await self._aget_on_page(page, url, wait_ms=wait_ms, selector=selector)
            except UnsafeURLError:
                raise
            except Blocked:
                if attempt == 1:
                    raise
                self.log(f"browser blocked on {url}; relaunching")
                async with self._relaunch_lock:
                    if self._generation == gen:
                        await asyncio.sleep(10 * (attempt + 1))
                        await self._alaunch()
            except Exception as e:
                if attempt == 1:
                    raise
                self.log(f"browser error {type(e).__name__} on {url}")
                await asyncio.sleep(3)
            finally:
                self._checkin_tab(gen, page)
        return None

    async def _aget_many(self, urls, *, wait_ms=None, selector=None, max_tabs=None):
        cap = min(max(1, int(max_tabs)), self.max_tabs) if max_tabs is not None else self.max_tabs
        sem = asyncio.Semaphore(cap)

        async def _one(u):
            async with sem:
                return await self._aget(u, wait_ms=wait_ms, selector=selector)

        tasks = [asyncio.create_task(_one(u)) for u in urls]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    def get(self, url, wait_ms=None, selector=None):
        validate_url(url)
        if self._loop is None:
            return self._get_sync(url, wait_ms=wait_ms, selector=selector)
        return self._run(self._aget(url, wait_ms=wait_ms, selector=selector))

    def get_many(self, urls, *, wait_ms=None, selector=None, max_tabs=None):
        """Fetch multiple URLs concurrently across bounded browser tabs, returning HTML in input order."""
        urls = list(urls)
        if not urls:
            return []
        if self._loop is None:
            return [self.get(u, wait_ms=wait_ms, selector=selector) for u in urls]
        return self._run(self._aget_many(urls, wait_ms=wait_ms, selector=selector, max_tabs=max_tabs))

    def _get_sync(self, url, wait_ms=None, selector=None):
        validate_url(url)
        for attempt in range(2):
            try:
                resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
                _validate_landed(resp, self.page)
                target_selector = selector or DEFAULT_READY_SELECTOR
                ready_timeout = EXPLICIT_SELECTOR_TIMEOUT_MS if selector else DEFAULT_READY_TIMEOUT_MS
                try:
                    self.page.wait_for_selector(target_selector, state="attached", timeout=ready_timeout)
                except Exception:
                    pass
                if wait_ms is not None:
                    delay_ms = random.randint(*wait_ms) if isinstance(wait_ms, (tuple, list)) else int(wait_ms)
                    if delay_ms > 0:
                        self.page.wait_for_timeout(delay_ms)
                html = self.page.content()
                status = resp.status if resp else 0
                self.count += 1
                if status in (403, 429) or (len(html) < 40000 and BLOCK_MARKERS.search(html)):
                    self.page.wait_for_timeout(6000)
                    html = self.page.content()
                    if len(html) < 40000 and BLOCK_MARKERS.search(html):
                        raise Blocked(f"browser challenge {status} {url}")
                if status == 404:
                    return None
                return html
            except UnsafeURLError:
                raise
            except Blocked:
                if attempt == 1:
                    raise
                self.log(f"browser blocked on {url}; relaunching")
                time.sleep(10 * (attempt + 1))
            except Exception as e:
                if attempt == 1:
                    raise
                self.log(f"browser error {type(e).__name__} on {url}")
                time.sleep(3)
        return None

    def _pace_raw(self):
        if self.raw_delay > 0 and self._last_raw:
            wait = self.raw_delay - (time.monotonic() - self._last_raw)
            if wait > 0:
                time.sleep(wait)
        self._last_raw = time.monotonic()

    async def _apace_raw(self):
        if self.raw_delay > 0 and self._last_raw:
            wait = self.raw_delay - (time.monotonic() - self._last_raw)
            if wait > 0:
                await asyncio.sleep(wait)
        self._last_raw = time.monotonic()

    async def _aget_raw(self, url):
        validate_url(url)
        async with self._raw_lock:
            origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
            if origin not in self._origins:
                # Warm up through _aget so first-visit challenges retry and relaunch cleanly.
                await self._aget(origin + "/")
                self._origins.add(origin)
                gen, page = await self._checkout_tab()
                try:
                    landed = await page.evaluate("location.origin")
                finally:
                    self._checkin_tab(gen, page)
                if landed and landed != "null" and landed != origin:
                    if _same_site_host(origin, landed):
                        validate_url(landed)
                        self._canonical[origin] = landed
                    else:
                        self._direct.add(origin)
            gen, page = await self._checkout_tab()
            try:
                if origin in self._direct:
                    validate_url(url)
                    await self._apace_raw()
                    self.count += 1
                    resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    if resp is None:
                        raise FetchError(f"browser empty response {url}")
                    _validate_landed(resp, page)
                    status, body = resp.status, await resp.text()
                else:
                    target_origin = self._canonical.get(origin, origin)
                    if target_origin != origin:
                        url = target_origin + url[len(origin):]
                    validate_url(url)
                    if await page.evaluate("location.origin") != target_origin:
                        await self._aget_on_page(page, target_origin + "/")
                    current_url = url
                    status, body = 0, ""
                    for hop in range(MAX_REDIRECTS + 1):
                        await self._apace_raw()
                        self.count += 1
                        res = await page.evaluate(_MANUAL_FETCH_JS, current_url)
                        if len(res) == 2:
                            status, body = res
                            loc = ""
                        else:
                            status, body, loc = res
                        if status in REDIRECT_STATUSES:
                            if not loc:
                                raise UnsafeURLError(f"browser blocked opaque/empty redirect from {current_url}")
                            if hop >= MAX_REDIRECTS:
                                raise FetchError(f"Too many redirects (>{MAX_REDIRECTS}) {url}")
                            next_url = urljoin(current_url, loc.strip())
                            validate_url(next_url)
                            current_url = next_url
                            continue
                        break
            finally:
                self._checkin_tab(gen, page)
            if status in (401, 403, 429) or (status == 202 and not body.strip()):
                raise Blocked(f"browser HTTP {status} {url}")
            if status >= 400:
                raise FetchError(f"browser HTTP {status} {url}")
            if len(body) < 30000 and BLOCK_MARKERS.search(body):
                raise Blocked(f"browser challenge {url}")
            return body

    def get_raw(self, url):
        """Raw response body (sitemaps, JSON) fetched with the browser's cookies and fingerprint."""
        validate_url(url)
        if self._loop is not None:
            return self._run(self._aget_raw(url))
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        if origin not in self._origins:
            self.get(origin + "/")
            self._origins.add(origin)
            landed = self.page.evaluate("location.origin")
            if landed and landed != "null" and landed != origin:
                if _same_site_host(origin, landed):
                    validate_url(landed)
                    self._canonical[origin] = landed
                else:
                    self._direct.add(origin)
        if origin in self._direct:
            validate_url(url)
            self._pace_raw()
            self.count += 1
            resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if resp is None:
                raise FetchError(f"browser empty response {url}")
            _validate_landed(resp, self.page)
            status, body = resp.status, resp.text()
        else:
            target_origin = self._canonical.get(origin, origin)
            if target_origin != origin:
                url = target_origin + url[len(origin):]
            validate_url(url)
            if self.page.evaluate("location.origin") != target_origin:
                self.get(target_origin + "/")
            current_url = url
            status, body = 0, ""
            for hop in range(MAX_REDIRECTS + 1):
                self._pace_raw()
                self.count += 1
                res = self.page.evaluate(_MANUAL_FETCH_JS, current_url)
                if len(res) == 2:
                    status, body = res
                    loc = ""
                else:
                    status, body, loc = res
                if status in REDIRECT_STATUSES:
                    if not loc:
                        raise UnsafeURLError(f"browser blocked opaque/empty redirect from {current_url}")
                    if hop >= MAX_REDIRECTS:
                        raise FetchError(f"Too many redirects (>{MAX_REDIRECTS}) {url}")
                    next_url = urljoin(current_url, loc.strip())
                    validate_url(next_url)
                    current_url = next_url
                    continue
                break
        if status in (401, 403, 429) or (status == 202 and not body.strip()):
            raise Blocked(f"browser HTTP {status} {url}")
        if status >= 400:
            raise FetchError(f"browser HTTP {status} {url}")
        if len(body) < 30000 and BLOCK_MARKERS.search(body):
            raise Blocked(f"browser challenge {url}")
        return body

    async def _aevaluate(self, js):
        gen, page = await self._checkout_tab()
        try:
            return await page.evaluate(js)
        finally:
            self._checkin_tab(gen, page)

    def evaluate(self, js):
        if self._loop is None:
            return self.page.evaluate(js)
        return self._run(self._aevaluate(js))
