"""HTTP fetching with a Chrome TLS fingerprint, per-host pacing, retries and block detection."""

import copy
import gzip
import queue
import random
import re
import threading
import time
from urllib.parse import urlsplit

from curl_cffi import requests as cr

BLOCK_MARKERS = re.compile(
    r"cf-chl-|challenge-platform|captcha-delivery|datadome|px-captcha|/distil/|"
    r"Access Denied</title>|Attention Required|Just a moment\.\.\.|Pardon Our Interruption",
    re.I,
)


class Blocked(RuntimeError):
    pass


class FetchError(RuntimeError):
    pass


def _parse_retry_after(headers):
    if not headers:
        return None
    ra = (headers.get("retry-after") or headers.get("Retry-After") or "").strip()
    if ra.isdigit():
        return max(1, min(60, int(ra)))
    return None


def _extract_cookies(session):
    cookies = getattr(session, "cookies", None)
    if cookies is None:
        return []
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        return [copy.copy(c) for c in jar]
    if isinstance(cookies, dict):
        return list(cookies.items())
    return []


def _apply_cookies(session, seed_cookies):
    if not seed_cookies:
        return
    cookies = getattr(session, "cookies", None)
    if cookies is None:
        return
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        for item in seed_cookies:
            if isinstance(item, tuple):
                k, v = item
                cookies.set(k, v)
            else:
                jar.set_cookie(copy.copy(item))
    elif isinstance(cookies, dict):
        for item in seed_cookies:
            if isinstance(item, tuple):
                k, v = item
                cookies.setdefault(k, v)


class Http:
    """Bounded per-host curl_cffi session pools with shared cookies and non-blocking pacing."""

    def __init__(self, delay=1.0, timeout=30, impersonate="chrome", log=None, max_concurrency=4):
        self.delay = delay
        self.timeout = timeout
        self.impersonate = impersonate
        self.max_concurrency = max(1, int(max_concurrency))
        self.sessions = {}
        self.last = {}
        self.locks = {}
        self.guard = threading.Lock()
        self.stats = {}
        self.log = log or (lambda *a: None)
        self._pools = {}
        self._semaphores = {}
        self._pool_created = {}
        self._fixed_session = {}
        self._next_allowed = {}
        self._host_delays = {}
        self._cookies = {}
        self._cookie_ver = {}

    def _host(self, url):
        return urlsplit(url).netloc

    def _new_session(self):
        return cr.Session(impersonate=self.impersonate)

    def _ensure_host(self, host):
        with self.guard:
            if host not in self.locks:
                self.locks[host] = threading.Lock()
            if host not in self.stats:
                self.stats[host] = {"ok": 0, "blocked": 0, "error": 0}
            if host not in self._pools:
                self._pools[host] = queue.LifoQueue()
                self._pool_created[host] = 0
                self._cookies[host] = []
                self._cookie_ver[host] = 0
                if host in self.sessions:
                    # Preserve compatibility with tests that inject a single mock session directly.
                    self._fixed_session[host] = True
                    self._semaphores[host] = threading.BoundedSemaphore(1)
                    self._pools[host].put(self.sessions[host])
                    self._pool_created[host] = 1
                else:
                    self._fixed_session[host] = False
                    self._semaphores[host] = threading.BoundedSemaphore(max(1, int(self.max_concurrency)))
            return self.locks[host], self._semaphores[host], self._pools[host]

    def _checkout_session(self, host, lock, sem, pool):
        sem.acquire()
        try:
            try:
                session = pool.get_nowait()
            except queue.Empty:
                session = self._new_session()
                with self.guard:
                    self._pool_created[host] += 1
                    self.sessions.setdefault(host, session)
            with lock:
                ver = self._cookie_ver.get(host, 0)
                seed = list(self._cookies.get(host, ())) if ver > getattr(session, "_omega_cookie_ver", -1) else None
            if seed is not None:
                _apply_cookies(session, seed)
                try:
                    session._omega_cookie_ver = ver
                except Exception:
                    pass
            return session
        except Exception:
            sem.release()
            raise

    def _checkin_session(self, host, lock, sem, pool, session):
        try:
            harvested = _extract_cookies(session)
            if harvested:
                with lock:
                    self._cookies[host] = harvested
                    self._cookie_ver[host] = self._cookie_ver.get(host, 0) + 1
                    try:
                        session._omega_cookie_ver = self._cookie_ver[host]
                    except Exception:
                        pass
            pool.put(session)
        finally:
            sem.release()

    def _reserve_slot(self, host, lock):
        with lock:
            now = time.monotonic()
            delay = self._host_delays.get(host, self.delay)
            next_at = self._next_allowed.get(host, 0.0)
            slot = now if now >= next_at else next_at
            jitter = random.uniform(0, delay / 3) if delay > 0 else 0.0
            self._next_allowed[host] = slot + delay + jitter
            self.last[host] = slot
        wait = slot - now
        if wait > 0:
            time.sleep(wait)

    def _throttle_host(self, host, lock, backoff=None):
        with lock:
            cur = self._host_delays.get(host, self.delay)
            cap = max(self.delay * 4, 4.0)
            self._host_delays[host] = min(cap, max(cur, 0.25) * 2) if (cur > 0 or backoff) else 0.0
            if backoff:
                target = time.monotonic() + backoff
                if target > self._next_allowed.get(host, 0.0):
                    self._next_allowed[host] = target

    def _inc_stat(self, host, lock, key):
        with lock:
            self.stats[host][key] += 1

    def get(self, url, *, accept=None, retries=2, binary=False, allow_404=False):
        host = self._host(url)
        lock, sem, pool = self._ensure_host(host)
        headers = {"Accept-Language": "es-ES,es;q=0.9,fr;q=0.8,en;q=0.7"}
        if accept:
            headers["Accept"] = accept
        err = None
        backed_off = False
        for attempt in range(retries + 1):
            if not backed_off:
                self._reserve_slot(host, lock)
            backed_off = False
            session = self._checkout_session(host, lock, sem, pool)
            try:
                try:
                    r = session.get(url, headers=headers, timeout=self.timeout, allow_redirects=True)
                except Exception as e:  # network errors, TLS resets
                    err = FetchError(f"{type(e).__name__}: {str(e)[:120]}")
                    if attempt < retries:
                        time.sleep(2 * (attempt + 1))
                        backed_off = True
                    continue
            finally:
                self._checkin_session(host, lock, sem, pool, session)
            status = r.status_code
            body = r.content
            if body[:2] == b"\x1f\x8b":
                try:
                    body = gzip.decompress(body)
                except OSError:
                    pass
            if status == 404 and allow_404:
                return None
            if status in (403, 429):
                self._inc_stat(host, lock, "blocked")
                if status == 429:
                    ra = _parse_retry_after(r.headers)
                    self._throttle_host(host, lock, backoff=ra)
                raise Blocked(f"HTTP {status} {url}")
            if status == 503 or (status == 202 and not body.strip()):
                self._inc_stat(host, lock, "blocked")
                err = Blocked(f"HTTP {status} {url}")
                if attempt < retries:
                    backoff = 5 * (attempt + 1)
                    if status == 503:
                        ra = _parse_retry_after(r.headers)
                        if ra is not None:
                            backoff = ra
                    self._throttle_host(host, lock, backoff=backoff)
                    time.sleep(backoff)
                    backed_off = True
                continue
            if status >= 500:
                err = FetchError(f"HTTP {status} {url}")
                if attempt < retries:
                    time.sleep(3 * (attempt + 1))
                    backed_off = True
                continue
            if status != 200:
                self._inc_stat(host, lock, "error")
                raise FetchError(f"HTTP {status} {url}")
            if binary:
                self._inc_stat(host, lock, "ok")
                return body
            text = body.decode(r.encoding or "utf-8", "ignore") if r.encoding else body.decode(
                "utf-8", "ignore"
            )
            if len(text) < 30000 and BLOCK_MARKERS.search(text):
                self._inc_stat(host, lock, "blocked")
                err = Blocked(f"challenge page {url}")
                if attempt < retries:
                    backoff = 5 * (attempt + 1)
                    self._throttle_host(host, lock, backoff=backoff)
                    time.sleep(backoff)
                    backed_off = True
                continue
            self._inc_stat(host, lock, "ok")
            return text
        if isinstance(err, Blocked):
            raise err
        self._inc_stat(host, lock, "error")
        raise err or FetchError(url)
