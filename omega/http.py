"""HTTP fetching with a Chrome TLS fingerprint, per-host pacing, retries and block detection."""

import gzip
import inspect
import io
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


class Http:
    """One curl_cffi session per host so cookies from a first visit are reused like a browser."""

    def __init__(
        self,
        delay=1.0,
        timeout=30,
        impersonate="chrome",
        log=None,
        max_bytes=DEFAULT_MAX_BYTES,
        binary_max_bytes=DEFAULT_BINARY_MAX_BYTES,
        max_decompressed_bytes=None,
    ):
        self.delay = delay
        self.timeout = timeout
        self.impersonate = impersonate
        self.max_bytes = max_bytes
        self.binary_max_bytes = binary_max_bytes
        self.max_decompressed_bytes = max_decompressed_bytes
        self.sessions = {}
        self.last = {}
        self.locks = {}
        self.guard = threading.Lock()
        self.stats = {}
        self.log = log or (lambda *a: None)

    def _host(self, url):
        return urlsplit(url).netloc

    def _session(self, host):
        with self.guard:
            if host not in self.sessions:
                self.sessions[host] = cr.Session(impersonate=self.impersonate)
                self.locks[host] = threading.Lock()
                self.stats[host] = {"ok": 0, "blocked": 0, "error": 0}
            return self.sessions[host], self.locks[host]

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
        self._session(host)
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
            body = None
            status = None
            encoding = None
            for hop in range(MAX_REDIRECTS + 1):
                hop_host = self._host(current_url)
                session, lock = self._session(hop_host)
                stream = _supports_stream(session)
                r = None
                location = ""
                status = None
                body = None
                encoding = None
                with lock:
                    wait = self.delay - (time.monotonic() - self.last.get(hop_host, 0))
                    if wait > 0:
                        time.sleep(wait + random.uniform(0, self.delay / 3))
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
                        self.last[hop_host] = time.monotonic()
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
                                self.stats[host]["blocked"] += 1
                                raise Blocked(f"HTTP {status} {current_url}")
                            elif status == 503:
                                self.stats[host]["blocked"] += 1
                                err = Blocked(f"HTTP {status} {current_url}")
                                backoff = 5 * (attempt + 1)
                                ra = _header(r_headers, "retry-after")
                                if ra.isdigit():
                                    backoff = max(1, min(60, int(ra)))
                                retry_sleep = backoff
                            elif status >= 500:
                                err = FetchError(f"HTTP {status} {current_url}")
                                retry_sleep = 3 * (attempt + 1)
                            elif status not in (200, 202):
                                self.stats[host]["error"] += 1
                                raise FetchError(f"HTTP {status} {current_url}")
                            else:
                                cl = _header(r_headers, "content-length")
                                if raw_limit is not None and cl.isdigit() and int(cl) > raw_limit:
                                    self.stats[host]["error"] += 1
                                    raise ResponseTooLarge(
                                        f"response too large ({cl} > {raw_limit} bytes) {current_url}"
                                    )
                                ce = _header(r_headers, "content-encoding").lower()
                                stream_limit = decomp_limit if ce and ce != "identity" else raw_limit
                                try:
                                    body = _read_bounded(r, stream_limit, current_url)
                                except ResponseTooLarge:
                                    self.stats[host]["error"] += 1
                                    raise
                                except Exception as e:  # mid-stream network errors, timeouts
                                    err = FetchError(f"{type(e).__name__}: {str(e)[:120]}")
                                    retry_sleep = 2 * (attempt + 1)
                        finally:
                            close = getattr(r, "close", None)
                            if callable(close):
                                close()
                            self.last[hop_host] = time.monotonic()
                if retry_sleep is not None:
                    break
                if status in REDIRECT_STATUSES:
                    if not location:
                        self.stats[host]["error"] += 1
                        raise FetchError(f"HTTP {status} without Location header {current_url}")
                    if hop >= MAX_REDIRECTS:
                        self.stats[host]["error"] += 1
                        raise FetchError(f"Too many redirects (>{MAX_REDIRECTS}) {url}")
                    next_url = urljoin(current_url, location)
                    validate_url(next_url)
                    current_url = next_url
                    continue
                break
            if retry_sleep is not None:
                if attempt < retries:
                    time.sleep(retry_sleep)
                continue
            if not binary and body[:2] == b"\x1f\x8b":
                try:
                    body = _decompress_gzip_bounded(body, decomp_limit, current_url)
                except ResponseTooLarge:
                    self.stats[host]["error"] += 1
                    raise
                except (OSError, EOFError, zlib.error):
                    pass
            if status == 202:
                if not body.strip():
                    self.stats[host]["blocked"] += 1
                    err = Blocked(f"HTTP {status} {current_url}")
                    if attempt < retries:
                        time.sleep(5 * (attempt + 1))
                    continue
                self.stats[host]["error"] += 1
                raise FetchError(f"HTTP {status} {current_url}")
            if binary:
                self.stats[host]["ok"] += 1
                return body
            text = (
                body.decode(encoding or "utf-8", "ignore")
                if encoding
                else body.decode("utf-8", "ignore")
            )
            if len(text) < 30000 and BLOCK_MARKERS.search(text):
                self.stats[host]["blocked"] += 1
                err = Blocked(f"challenge page {current_url}")
                if attempt < retries:
                    time.sleep(5 * (attempt + 1))
                continue
            self.stats[host]["ok"] += 1
            return text
        if isinstance(err, Blocked):
            raise err
        self.stats[host]["error"] += 1
        raise err or FetchError(url)
