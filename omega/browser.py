"""Headless Chromium fetcher for shops that block plain HTTP clients (empleovino's recipe)."""

import random
import time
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


def _same_site_host(origin_a, origin_b):
    """True when two origins differ only by a leading www. (not a cross-TLD geo-redirect)."""
    a, b = urlsplit(origin_a), urlsplit(origin_b)
    return a.scheme == b.scheme and a.netloc.lower().removeprefix("www.") == b.netloc.lower().removeprefix("www.")


class Browser:
    def __init__(self, log=None, headless=True, raw_delay=1.0):
        self.log = log or (lambda *a: None)
        self.headless = headless
        self.raw_delay = raw_delay
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.count = 0
        self._origins = set()
        self._canonical = {}
        self._direct = set()
        self._last_raw = 0.0

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self.pw = sync_playwright().start()
        self._launch()
        return self

    def _handle_route(self, route):
        req = route.request
        if req.resource_type in ("image", "media", "font"):
            route.abort()
            return
        if isinstance(req.url, str) and req.url.startswith(("blob:", "data:")):
            route.continue_()
            return
        try:
            validate_url(req.url)
        except UnsafeURLError as e:
            self.log(f"browser blocked unsafe request {req.url}: {e}")
            route.abort()
            return
        route.continue_()

    def _launch(self):
        if self.browser:
            try:
                self.browser.close()
            except Exception:
                pass
        self.browser = self.pw.chromium.launch(
            headless=self.headless, args=["--disable-blink-features=AutomationControlled"]
        )
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent=UA,
            locale="es-ES",
            timezone_id="Europe/Madrid",
            extra_http_headers={"Accept-Language": "es-ES,es;q=0.9,fr;q=0.8,en;q=0.7"},
        )
        self.context.add_init_script(INIT)
        # Skip heavy assets and block requests to unsafe schemes or non-global IPs.
        self.context.route("**/*", self._handle_route)
        self.page = self.context.new_page()
        self._origins.clear()
        self._canonical.clear()
        self._direct.clear()
        self._last_raw = 0.0

    def __exit__(self, *exc):
        try:
            self.browser.close()
        finally:
            self.pw.stop()

    def get(self, url, wait_ms=(1500, 3000), selector=None):
        validate_url(url)
        for attempt in range(2):
            try:
                resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
                landed_url = getattr(resp, "url", None) or getattr(self.page, "url", None)
                if isinstance(landed_url, str) and landed_url and landed_url != "about:blank":
                    validate_url(landed_url)
                if selector:
                    try:
                        self.page.wait_for_selector(selector, timeout=8000)
                    except Exception:
                        pass
                self.page.wait_for_timeout(random.randint(*wait_ms))
                html = self.page.content()
                status = resp.status if resp else 0
                self.count += 1
                if status in (403, 429) or (len(html) < 40000 and BLOCK_MARKERS.search(html)):
                    # Challenge pages often clear themselves after a few seconds.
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
                self._launch()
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

    def get_raw(self, url):
        """Raw response body (sitemaps, JSON) fetched with the browser's cookies and fingerprint."""
        validate_url(url)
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
                    # Cross-domain/TLD geo-redirect (e.g. .com -> .es): keep original URL via direct navigation.
                    self._direct.add(origin)
        if origin in self._direct:
            validate_url(url)
            self._pace_raw()
            self.count += 1
            resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if resp is None:
                raise FetchError(f"browser empty response {url}")
            landed_url = getattr(resp, "url", None) or getattr(self.page, "url", None)
            if isinstance(landed_url, str) and landed_url and landed_url != "about:blank":
                validate_url(landed_url)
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
                res = self.page.evaluate(
                    "async u => { const r = await fetch(u, {credentials: 'include', redirect: 'manual'}); "
                    "if (r.type === 'opaqueredirect') return [302, '', '']; "
                    "const loc = r.headers ? (r.headers.get('location') || '') : ''; "
                    "if (r.status >= 300 && r.status < 400) return [r.status, '', loc]; "
                    "return [r.status, await r.text(), '']; }",
                    current_url,
                )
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

    def evaluate(self, js):
        return self.page.evaluate(js)
