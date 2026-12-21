"""HTTP fetching with Chrome TLS fingerprint, bounded session pools, pacing, redirects and size caps."""

import copy
import gzip
import inspect
import io
import queue
import random
import re
import threading
import time
import zlib
from urllib.parse import urljoin, urlsplit

from curl_cffi import requests as cr

from .netsec import UnsafeURLError, validate_url

MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_BINARY_MAX_BYTES = 30 * 1024 * 1024
DEFAULT_MAX_DECOMPRESSED_BYTES = 25 * 1024 * 1024
_DECOMPRESS_CHUNK_SIZE = 64 * 1024

BLOCK_MARKERS = re.compile(
    r"cf-chl-|challenge-platform|captcha-delivery|datadome|px-captcha|/distil/|"
    r"Access Denied</title>|Attention Required|Just a moment\.\.\.|Pardon Our Interruption",
    re.I,
)


class Blocked(RuntimeError):
    pass


class FetchError(RuntimeError):
    pass


class ResponseTooLarge(FetchError):
    pass


def _header(headers, name):
    if not headers:
        return ""
    val = headers.get(name)
    if val is not None:
        return str(val).strip()
    target = name.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return str(v).strip()
    return ""


def _parse_retry_after(headers):
    ra = _header(headers, "retry-after")
    if ra.isdigit():
        return max(1, min(60, int(ra)))
    return None


def _supports_stream(session):
    if isinstance(session, cr.Session):
        return True
    try:
        sig = inspect.signature(session.get)
    except (TypeError, ValueError):
        return False
    return "stream" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _read_bounded(r, max_bytes, url):
    iter_content = getattr(r, "iter_content", None)
    if not callable(iter_content):
        body = r.content
        if max_bytes is not None and len(body) > max_bytes:
            raise ResponseTooLarge(f"response too large (>{max_bytes} bytes) {url}")
        return body
    buf = bytearray()
    for chunk in iter_content():
        if not chunk:
            continue
        if max_bytes is not None and len(buf) + len(chunk) > max_bytes:
            raise ResponseTooLarge(f"response too large (>{max_bytes} bytes) {url}")
        buf.extend(chunk)
    return bytes(buf)


def _decompress_gzip_bounded(data, max_bytes, url):
    if max_bytes is None:
        return gzip.decompress(data)
    buf = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        while True:
            remaining = max_bytes - len(buf)
            chunk = gz.read(min(_DECOMPRESS_CHUNK_SIZE, remaining + 1))
            if not chunk:
                break
            if len(chunk) > remaining:
                raise ResponseTooLarge(f"decompressed response too large (>{max_bytes} bytes) {url}")
            buf.extend(chunk)
    return bytes(buf)


def _extract_cookies_map(session):
    """Return ({(domain, path, name): cookie_obj_or_tuple}, {(domain, path, name): value_str})."""
    cookies = getattr(session, "cookies", None)
    if cookies is None:
        return {}, {}
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        objs = {}
        vals = {}
        for c in jar:
            key = (str(getattr(c, "domain", "") or ""), str(getattr(c, "path", "") or ""), str(getattr(c, "name", "") or ""))
            objs[key] = copy.copy(c)
            vals[key] = str(getattr(c, "value", "") or "")
        return objs, vals
    if isinstance(cookies, dict):
        objs = {}
        vals = {}
        for k, v in cookies.items():
            key = ("", "", str(k))
            objs[key] = (k, v)
            vals[key] = str(v)
        return objs, vals
    return {}, {}


def _apply_cookies(session, seed_cookies):
    if not seed_cookies:
        return
    cookies = getattr(session, "cookies", None)
    if cookies is None:
        return
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        for item in seed_cookies.values():
            if isinstance(item, tuple):
                k, v = item
                cookies.set(k, v)
            else:
                jar.set_cookie(copy.copy(item))
    elif isinstance(cookies, dict):
        for item in seed_cookies.values():
            if isinstance(item, tuple):
                k, v = item
                cookies[k] = v


class Http:
    """Bounded per-host curl_cffi session pools with shared cookies and non-blocking pacing."""

    def __init__(
        self,
        delay=1.0,
        timeout=30,
        impersonate="chrome",
        log=None,
        max_concurrency=4,
        max_bytes=DEFAULT_MAX_BYTES,
        binary_max_bytes=DEFAULT_BINARY_MAX_BYTES,
        max_decompressed_bytes=None,
    ):
        self.delay = delay
        self.timeout = timeout
        self.impersonate = impersonate
        self.max_concurrency = max(1, int(max_concurrency))
        self.max_bytes = max_bytes
        self.binary_max_bytes = binary_max_bytes
        self.max_decompressed_bytes = max_decompressed_bytes
        self.sessions = {}
        self.last = {}
        self.locks = {}
        self.guard = threading.Lock()
        self.stats = {}
        self.log = log or (lambda *a: None)
        self._pools = {}
        self._semaphores = {}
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
                self._cookies[host] = {}
                self._cookie_ver[host] = 0
                if host in self.sessions:
                    # Preserve compatibility with tests that inject a single mock session directly.
                    self._semaphores[host] = threading.BoundedSemaphore(1)
                    self._pools[host].put(self.sessions[host])
                else:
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
                    self.sessions.setdefault(host, session)
            with lock:
                ver = self._cookie_ver.get(host, 0)
                seed = dict(self._cookies.get(host, {})) if ver > getattr(session, "_omega_cookie_ver", -1) else None
            if seed:
                _apply_cookies(session, seed)
                try:
                    session._omega_cookie_ver = ver
                except Exception:
                    pass
            _, pre_vals = _extract_cookies_map(session)
            return session, pre_vals
        except Exception:
            sem.release()
            raise

    def _checkin_session(self, host, lock, sem, pool, session, pre_vals):
        try:
            try:
                objs, post_vals = _extract_cookies_map(session)
                changed = {k: objs[k] for k, v in post_vals.items() if pre_vals.get(k) != v}
                if changed:
                    with lock:
                        self._cookies[host].update(changed)
                        self._cookie_ver[host] = self._cookie_ver.get(host, 0) + 1
                        try:
                            session._omega_cookie_ver = self._cookie_ver[host]
                        except Exception:
                            pass
            except Exception:
                pass
        finally:
            pool.put(session)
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

    def get(
        self,
        url,
        *,
        accept=None,
        retries=2,
        binary=False,
        allow_404=False,
        max_bytes=None,
        max_decompressed_bytes=None,
    ):
        validate_url(url)
        host = self._host(url)
        host_lock, _, _ = self._ensure_host(host)
        headers = {"Accept-Language": "es-ES,es;q=0.9,fr;q=0.8,en;q=0.7"}
        if accept:
            headers["Accept"] = accept
        raw_limit = (
            max_bytes
            if max_bytes is not None
            else (self.binary_max_bytes if binary else self.max_bytes)
        )
        if max_decompressed_bytes is not None:
            decomp_limit = max_decompressed_bytes
        elif self.max_decompressed_bytes is not None:
            decomp_limit = self.max_decompressed_bytes
        elif max_bytes is not None or self.max_bytes != DEFAULT_MAX_BYTES:
            decomp_limit = raw_limit
        elif binary:
            decomp_limit = max(DEFAULT_MAX_DECOMPRESSED_BYTES, raw_limit)
        else:
            decomp_limit = DEFAULT_MAX_DECOMPRESSED_BYTES
        err = None
        for attempt in range(retries + 1):
            current_url = url
            retry_sleep = None
            retry_via_slot = False
            body = None
            status = None
            encoding = None
            for hop in range(MAX_REDIRECTS + 1):
                hop_host = self._host(current_url)
                hop_lock, hop_sem, hop_pool = self._ensure_host(hop_host)
                self._reserve_slot(hop_host, hop_lock)
                session, pre_vals = self._checkout_session(hop_host, hop_lock, hop_sem, hop_pool)
                stream = _supports_stream(session)
                r = None
                location = ""
                status = None
                body = None
                encoding = None
                try:
                    try:
                        if stream:
                            r = session.get(
                                current_url,
                                headers=headers,
                                timeout=self.timeout,
                                allow_redirects=False,
                                stream=True,
                            )
                        else:
                            r = session.get(
                                current_url,
                                headers=headers,
                                timeout=self.timeout,
                                allow_redirects=False,
                            )
                    except UnsafeURLError:
                        raise
                    except Exception as e:  # network errors, TLS resets
                        err = FetchError(f"{type(e).__name__}: {str(e)[:120]}")
                        retry_sleep = 2 * (attempt + 1)
                        r = None
                    if r is not None:
                        try:
                            status = r.status_code
                            r_headers = getattr(r, "headers", None)
                            encoding = getattr(r, "encoding", None)
                            if status in REDIRECT_STATUSES:
                                location = _header(r_headers, "location")
                            elif status == 404 and allow_404:
                                return None
                            elif status in (403, 429):
                                self._inc_stat(host, host_lock, "blocked")
                                if status == 429:
                                    ra = _parse_retry_after(r_headers)
                                    self._throttle_host(hop_host, hop_lock, backoff=ra)
                                raise Blocked(f"HTTP {status} {current_url}")
                            elif status == 503:
                                self._inc_stat(host, host_lock, "blocked")
                                err = Blocked(f"HTTP {status} {current_url}")
                                backoff = _parse_retry_after(r_headers)
                                if backoff is None:
                                    backoff = 5 * (attempt + 1)
                                self._throttle_host(hop_host, hop_lock, backoff=backoff)
                                retry_via_slot = True
                            elif status >= 500:
                                err = FetchError(f"HTTP {status} {current_url}")
                                retry_sleep = 3 * (attempt + 1)
                            elif status not in (200, 202):
                                self._inc_stat(host, host_lock, "error")
                                raise FetchError(f"HTTP {status} {current_url}")
                            else:
                                cl = _header(r_headers, "content-length")
                                if raw_limit is not None and cl.isdigit() and int(cl) > raw_limit:
                                    self._inc_stat(host, host_lock, "error")
                                    raise ResponseTooLarge(
                                        f"response too large ({cl} > {raw_limit} bytes) {current_url}"
                                    )
                                ce = _header(r_headers, "content-encoding").lower()
                                stream_limit = decomp_limit if ce and ce != "identity" else raw_limit
                                try:
                                    body = _read_bounded(r, stream_limit, current_url)
                                except ResponseTooLarge:
                                    self._inc_stat(host, host_lock, "error")
                                    raise
                                except Exception as e:  # mid-stream network errors, timeouts
                                    err = FetchError(f"{type(e).__name__}: {str(e)[:120]}")
                                    retry_sleep = 2 * (attempt + 1)
                        finally:
                            close = getattr(r, "close", None)
                            if callable(close):
                                close()
                finally:
                    self._checkin_session(hop_host, hop_lock, hop_sem, hop_pool, session, pre_vals)
                if retry_sleep is not None or retry_via_slot:
                    break
                if status in REDIRECT_STATUSES:
                    if not location:
                        self._inc_stat(host, host_lock, "error")
                        raise FetchError(f"HTTP {status} without Location header {current_url}")
                    if hop >= MAX_REDIRECTS:
                        self._inc_stat(host, host_lock, "error")
                        raise FetchError(f"Too many redirects (>{MAX_REDIRECTS}) {url}")
                    next_url = urljoin(current_url, location)
                    validate_url(next_url)
                    current_url = next_url
                    continue
                break
            if retry_via_slot:
                continue
            if retry_sleep is not None:
                if attempt < retries:
                    time.sleep(retry_sleep)
                continue
            if not binary and body[:2] == b"\x1f\x8b":
                try:
                    body = _decompress_gzip_bounded(body, decomp_limit, current_url)
                except ResponseTooLarge:
                    self._inc_stat(host, host_lock, "error")
                    raise
                except (OSError, EOFError, zlib.error):
                    pass
            if status == 202:
                if not body.strip():
                    self._inc_stat(host, host_lock, "blocked")
                    err = Blocked(f"HTTP {status} {current_url}")
                    backoff = 5 * (attempt + 1)
                    hop_host = self._host(current_url)
                    hop_lock, _, _ = self._ensure_host(hop_host)
                    self._throttle_host(hop_host, hop_lock, backoff=backoff)
                    continue
                self._inc_stat(host, host_lock, "error")
                raise FetchError(f"HTTP {status} {current_url}")
            if binary:
                self._inc_stat(host, host_lock, "ok")
                return body
            text = (
                body.decode(encoding or "utf-8", "ignore")
                if encoding
                else body.decode("utf-8", "ignore")
            )
            if len(text) < 30000 and BLOCK_MARKERS.search(text):
                self._inc_stat(host, host_lock, "blocked")
                err = Blocked(f"challenge page {current_url}")
                backoff = 5 * (attempt + 1)
                hop_host = self._host(current_url)
                hop_lock, _, _ = self._ensure_host(hop_host)
                self._throttle_host(hop_host, hop_lock, backoff=backoff)
                continue
            self._inc_stat(host, host_lock, "ok")
            return text
        if isinstance(err, Blocked):
            raise err
        self._inc_stat(host, host_lock, "error")
        raise err or FetchError(url)
