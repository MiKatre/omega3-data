"""Unit and integration tests for bounded streaming and gzip decompression in omega.http."""

import gzip
import http.server
import threading
import tracemalloc

import pytest

from omega.http import Blocked, FetchError, Http


class FakeStreamResponse:
    def __init__(self, status_code=200, chunks=(), headers=None, encoding="utf-8"):
        self.status_code = status_code
        self._chunks = list(chunks)
        self.headers = headers or {}
        self.encoding = encoding
        self.chunks_yielded = 0
        self.iter_called = False
        self.closed = False

    def iter_content(self):
        self.iter_called = True
        for chunk in self._chunks:
            self.chunks_yielded += 1
            yield chunk

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, factory):
        self._factory = factory
        self.calls = []
        self.responses = []

    def get(self, url, headers=None, timeout=None, allow_redirects=True, stream=False):
        self.calls.append({"url": url, "stream": stream, "headers": headers})
        resp = self._factory(url)
        self.responses.append(resp)
        return resp


def _make_http(session, **kwargs):
    h = Http(delay=0, **kwargs)
    h.sessions["shop.test"] = session
    h.locks["shop.test"] = threading.Lock()
    h.stats["shop.test"] = {"ok": 0, "blocked": 0, "error": 0}
    return h


@pytest.fixture(autouse=True)
def _mock_public_dns(monkeypatch):
    monkeypatch.setattr(
        "omega.netsec.socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))],
    )


def test_normal_text_and_binary_responses_stream_and_close():
    session = FakeSession(
        lambda u: FakeStreamResponse(200, chunks=[b"hello ", b"omega-3"], encoding="utf-8")
    )
    h = _make_http(session)

    text = h.get("https://shop.test/page")
    assert text == "hello omega-3"
    assert session.calls[0]["stream"] is True
    assert session.responses[0].iter_called is True
    assert session.responses[0].closed is True

    raw = h.get("https://shop.test/report.pdf", binary=True)
    assert raw == b"hello omega-3"
    assert session.responses[1].closed is True
    assert h.stats["shop.test"]["ok"] == 2


def test_valid_gzip_and_multimember_gzip_responses_succeed():
    payload = b"<urlset><url><loc>https://shop.test/p1</loc></url></urlset>"
    compressed = gzip.compress(payload)
    session = FakeSession(lambda u: FakeStreamResponse(200, chunks=[compressed[:10], compressed[10:]]))
    h = _make_http(session)

    assert h.get("https://shop.test/sitemap.xml.gz") == payload.decode("utf-8")
    assert session.responses[0].closed is True

    multi = gzip.compress(b"part1-") + gzip.compress(b"part2")
    session2 = FakeSession(lambda u: FakeStreamResponse(200, chunks=[multi]))
    h2 = _make_http(session2)
    assert h2.get("https://shop.test/multi.xml.gz") == "part1-part2"


def test_corrupt_payload_with_gzip_magic_falls_back_gracefully():
    for payload in (
        b"\x1f\x8bnot-actually-gzip-data",
        gzip.compress(b"hello world")[:12],  # truncated -> EOFError
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03\xff\xff\xff\xff",  # corrupt deflate -> zlib.error
    ):
        session = FakeSession(lambda u, p=payload: FakeStreamResponse(200, chunks=[p]))
        h = _make_http(session)
        assert isinstance(h.get("https://shop.test/raw.txt"), str)
        assert session.responses[0].closed is True

    # binary=True keeps gzip bytes untouched without auto-decompression
    gz_bytes = gzip.compress(b"raw archive")
    session_bin = FakeSession(lambda u: FakeStreamResponse(200, chunks=[gz_bytes]))
    h_bin = _make_http(session_bin)
    assert h_bin.get("https://shop.test/archive.gz", binary=True) == gz_bytes


def test_oversized_content_length_fails_before_reading():
    session = FakeSession(
        lambda u: FakeStreamResponse(
            200,
            chunks=[b"x" * 1024],
            headers={"Content-Length": "10000"},
        )
    )
    h = _make_http(session, max_bytes=1024)

    with pytest.raises(FetchError, match="too large"):
        h.get("https://shop.test/huge", retries=2)

    assert len(session.calls) == 1
    assert session.responses[0].iter_called is False
    assert session.responses[0].closed is True
    assert h.stats["shop.test"]["error"] == 1


def test_oversized_streaming_response_aborts_early_and_closes():
    chunks = [b"a" * 400 for _ in range(20)]
    session = FakeSession(lambda u: FakeStreamResponse(200, chunks=chunks))
    h = _make_http(session, max_bytes=1000)

    with pytest.raises(FetchError, match="too large"):
        h.get("https://shop.test/stream", retries=2)

    assert len(session.calls) == 1
    assert session.responses[0].chunks_yielded == 3
    assert session.responses[0].closed is True
    assert h.stats["shop.test"]["error"] == 1


def test_binary_uses_binary_max_bytes():
    data = b"B" * 2048
    session = FakeSession(lambda u: FakeStreamResponse(200, chunks=[data]))
    h = _make_http(session, max_bytes=1024, binary_max_bytes=4096)

    with pytest.raises(FetchError, match="too large"):
        h.get("https://shop.test/page.html")

    assert h.get("https://shop.test/report.pdf", binary=True) == data

    too_big = b"B" * 4097
    session2 = FakeSession(lambda u: FakeStreamResponse(200, chunks=[too_big]))
    h2 = _make_http(session2, max_bytes=1024, binary_max_bytes=4096)
    with pytest.raises(FetchError, match="too large"):
        h2.get("https://shop.test/huge.pdf", binary=True)


def test_raw_gzip_bomb_raises_fetch_error_without_full_allocation():
    bomb = gzip.compress(b"\x00" * (20 * 1024 * 1024))
    assert len(bomb) < 100 * 1024

    session = FakeSession(lambda u: FakeStreamResponse(200, chunks=[bomb]))
    h = _make_http(session, max_bytes=1024 * 1024, max_decompressed_bytes=512 * 1024)

    tracemalloc.start()
    try:
        with pytest.raises(FetchError, match="decompressed response too large"):
            h.get("https://shop.test/bomb.xml.gz", retries=2)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(session.calls) == 1
    assert session.responses[0].closed is True
    assert h.stats["shop.test"]["error"] == 1
    assert peak < 5 * 1024 * 1024


def test_exact_boundary_sizes_succeed():
    raw_payload = b"X" * 512
    session = FakeSession(lambda u: FakeStreamResponse(200, chunks=[raw_payload]))
    h = _make_http(session, max_bytes=512)
    assert h.get("https://shop.test/exact") == "X" * 512

    gz_payload = gzip.compress(b"Y" * 1024)
    session2 = FakeSession(lambda u: FakeStreamResponse(200, chunks=[gz_payload]))
    h2 = _make_http(session2, max_bytes=512, max_decompressed_bytes=1024)
    assert h2.get("https://shop.test/exact.gz") == "Y" * 1024

    gz_over = gzip.compress(b"Y" * 1025)
    session3 = FakeSession(lambda u: FakeStreamResponse(200, chunks=[gz_over]))
    h3 = _make_http(session3, max_bytes=512, max_decompressed_bytes=1024)
    with pytest.raises(FetchError, match="decompressed response too large"):
        h3.get("https://shop.test/over.gz")


@pytest.mark.parametrize(
    "status,allow_404,exc",
    [
        (404, True, None),
        (403, False, Blocked),
        (429, False, Blocked),
        (503, False, Blocked),
        (500, False, FetchError),
        (400, False, FetchError),
    ],
)
def test_status_checked_before_reading_or_decompressing_body(monkeypatch, status, allow_404, exc):
    monkeypatch.setattr("omega.http.time.sleep", lambda *a: None)
    bomb = gzip.compress(b"\x00" * (1024 * 1024))
    session = FakeSession(lambda u: FakeStreamResponse(status, chunks=[bomb]))
    h = _make_http(session, max_bytes=1024, max_decompressed_bytes=1024)

    if exc is None:
        assert h.get("https://shop.test/item", retries=0, allow_404=allow_404) is None
    else:
        with pytest.raises(exc):
            h.get("https://shop.test/item", retries=0, allow_404=allow_404)

    assert session.responses[0].iter_called is False
    assert session.responses[0].closed is True


def test_status_202_empty_retries_as_blocked_and_non_empty_raises_fetch_error(monkeypatch):
    monkeypatch.setattr("omega.http.time.sleep", lambda *a: None)

    empty_session = FakeSession(lambda u: FakeStreamResponse(202, chunks=[b"   "]))
    h_empty = _make_http(empty_session)
    with pytest.raises(Blocked):
        h_empty.get("https://shop.test/wait", retries=1)
    assert len(empty_session.calls) == 2
    assert all(r.closed for r in empty_session.responses)

    non_empty_session = FakeSession(lambda u: FakeStreamResponse(202, chunks=[b"accepted"]))
    h_non_empty = _make_http(non_empty_session)
    with pytest.raises(FetchError, match="HTTP 202"):
        h_non_empty.get("https://shop.test/wait", retries=1)
    assert len(non_empty_session.calls) == 1
    assert non_empty_session.responses[0].closed is True


def test_transport_content_encoding_gzip_bomb_capped_with_real_curl_cffi(monkeypatch):
    monkeypatch.setattr("omega.http.validate_url", lambda url, **kw: url)
    small_body = b"hello compressed world"
    small_gz = gzip.compress(small_body)
    bomb_gz = gzip.compress(b"\x00" * (20 * 1024 * 1024))

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/ok":
                data = small_gz
            elif self.path == "/bomb":
                data = bomb_gz
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    try:
        h = Http(delay=0, max_bytes=1024 * 1024, max_decompressed_bytes=512 * 1024)
        assert h.get(f"http://127.0.0.1:{port}/ok", retries=0) == "hello compressed world"

        tracemalloc.start()
        try:
            with pytest.raises(FetchError, match="too large"):
                h.get(f"http://127.0.0.1:{port}/bomb", retries=0)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert peak < 5 * 1024 * 1024
    finally:
        srv.shutdown()
        srv.server_close()
