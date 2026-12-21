import http.server
import socket
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from omega import adapters
from omega.browser import Browser
from omega.http import FetchError, Http
from omega.netsec import UnsafeURLError, host_matches, validate_url


def _public_dns(host, port, type=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://0177.0.0.1/admin",
        "http://0177\u30020\u30020\u30021/admin",
        "http://012\u30020\u30020\u30021/admin",
        "http://0177\uff0e0\uff0e0\uff0e1/admin",
        "http://012.0.0.1/admin",
        "http://0x7f000001/admin",
        "http://2130706433/admin",
        "http://127.1/admin",
        "https://127.0.0.1:8443/secret",
        "http://[::1]/",
        "https://[1.2.3.4]/",
        "https://[::1/",
        "https://evil.com\\.shop.com/omega-3",
        " https://example.com/leading-space",
        "https://\texample.com/tab",
        "http://ex ample.com/space",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://172.16.0.5/internal",
        "http://192.168.1.10/router",
        "http://0.0.0.0/",
        "http://[::]/",
        "http://224.0.0.1/",
        "http://[ff02::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "https://user:pass@example.com/products",
        "https://@example.com/products",
        "https://example.com/\r\nX-Injected: 1",
        "",
    ],
)
def test_validate_url_rejects_unsafe_schemes_credentials_and_ips(bad_url):
    with pytest.raises(UnsafeURLError):
        validate_url(bad_url, resolver=_public_dns)


@pytest.mark.parametrize(
    "resolved_ip",
    ["127.0.0.1", "::1", "169.254.169.254", "10.0.0.1", "::ffff:127.0.0.1", "224.0.0.1"],
)
def test_validate_url_rejects_dns_resolving_to_non_global_ip(resolved_ip):
    def fake_dns(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved_ip, port))]

    with pytest.raises(UnsafeURLError):
        validate_url("https://rebind.shop.test/product", resolver=fake_dns)


def test_validate_url_accepts_public_http_and_https():
    assert validate_url("https://shop.test/products.json", resolver=_public_dns) == "https://shop.test/products.json"
    assert validate_url("http://93.184.216.34/page", resolver=_public_dns) == "http://93.184.216.34/page"
    assert (
        validate_url("https://sub.shop.test/p", allowed_hosts="https://www.shop.test", resolver=_public_dns)
        == "https://sub.shop.test/p"
    )


def test_host_matches_blocks_suffix_spoofing_and_allows_subdomains():
    assert host_matches("https://shop.com/omega-3", "https://www.shop.com")
    assert host_matches("https://www.shop.com/omega-3", "https://shop.com")
    assert host_matches("https://cdn.shop.com/sitemap.xml", "https://www.shop.com")
    assert not host_matches("https://evilshop.com/omega-3", "https://shop.com")
    assert not host_matches("https://evilshop.com/omega-3", "https://www.shop.com")
    assert not host_matches("https://shop.com.evil.com/omega-3", "https://shop.com")
    assert not host_matches("https://evil.com\\.shop.com/omega-3", "https://shop.com")
    assert not host_matches("https://evil.com/p", "https://www.com")
    assert not host_matches("https://[1.2.3.4]/p", "https://shop.com")
    assert not host_matches("file:///etc/passwd", "https://shop.com")
    assert (
        validate_url(
            "https://[2606:2800:220:1:248:1893:25c8:1946]/p",
            allowed_hosts=["https://[2606:2800:220:1:248:1893:25c8:1946]/"],
            resolver=_public_dns,
        )
        == "https://[2606:2800:220:1:248:1893:25c8:1946]/p"
    )


def test_http_get_rejects_direct_unsafe_urls():
    h = Http(delay=0)
    for url in (
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "file:///etc/passwd",
    ):
        with pytest.raises(UnsafeURLError):
            h.get(url)


def test_http_get_refuses_302_redirect_to_loopback_without_contacting_target(monkeypatch):
    target_hits = []

    class TargetHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            target_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"TOP_SECRET")

        def log_message(self, *args):
            pass

    target_srv = http.server.HTTPServer(("127.0.0.1", 0), TargetHandler)
    target_port = target_srv.server_address[1]

    class RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/bounce":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_port}/secret")
                self.end_headers()
            elif self.path == "/relative":
                self.send_response(302)
                self.send_header("Location", "/final")
                self.end_headers()
            elif self.path == "/final":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok-after-redirect")
            elif self.path.startswith("/loop/"):
                n = int(self.path.rsplit("/", 1)[1])
                self.send_response(302)
                self.send_header("Location", f"/loop/{n + 1}")
                self.end_headers()

        def log_message(self, *args):
            pass

    redirect_srv = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
    redirect_port = redirect_srv.server_address[1]

    t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=redirect_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    allowed_prefix = f"http://127.0.0.1:{redirect_port}/"
    real_validate = validate_url

    def guarded_validate(url, **kw):
        if url.startswith(allowed_prefix):
            return url
        return real_validate(url, **kw)

    monkeypatch.setattr("omega.http.validate_url", guarded_validate)
    h = Http(delay=0)
    try:
        assert h.get(f"{allowed_prefix}relative") == "ok-after-redirect"

        with pytest.raises(UnsafeURLError):
            h.get(f"{allowed_prefix}bounce")
        assert target_hits == []

        with pytest.raises(FetchError, match="Too many redirects"):
            h.get(f"{allowed_prefix}loop/0")
    finally:
        redirect_srv.shutdown()
        redirect_srv.server_close()
        target_srv.shutdown()
        target_srv.server_close()


def test_sitemap_urls_rejects_off_origin_suffix_spoofed_and_unsafe_robots_sitemaps(monkeypatch):
    monkeypatch.setattr("omega.netsec.socket.getaddrinfo", _public_dns)
    fetched = []
    responses = {
        "https://shop.com/robots.txt": (
            "Sitemap: http://127.0.0.1/evil.xml\n"
            "Sitemap: http://169.254.169.254/latest/meta-data/\n"
            "Sitemap: file:///etc/passwd\n"
            "Sitemap: https://evilshop.com/sitemap.xml\n"
            "Sitemap: https://shop.com/sitemap-index.xml\n"
        ),
        "https://shop.com/sitemap-index.xml": (
            "<sitemapindex>"
            "<sitemap><loc>http://10.0.0.1/internal.xml</loc></sitemap>"
            "<sitemap><loc>https://evilshop.com/products.xml</loc></sitemap>"
            "<sitemap><loc>https://www.shop.com/products.xml</loc></sitemap>"
            "</sitemapindex>"
        ),
        "https://www.shop.com/products.xml": (
            "<urlset>"
            "<url><loc>https://www.shop.com/omega-3-epa-dha</loc></url>"
            "<url><loc>https://evilshop.com/omega-3-epa-dha</loc></url>"
            "<url><loc>http://127.0.0.1/omega-3-epa-dha</loc></url>"
            "<url><loc>file:///etc/omega-3</loc></url>"
            "</urlset>"
        ),
    }

    def fake_fetch_xml(u):
        fetched.append(u)
        return responses[u]

    src = {"id": "shop", "base": "https://shop.com"}
    found = adapters.sitemap_urls(src, None, lambda *a: None, fetch_xml=fake_fetch_xml)
    assert found == ["https://www.shop.com/omega-3-epa-dha"]
    assert fetched == [
        "https://shop.com/robots.txt",
        "https://shop.com/sitemap-index.xml",
        "https://www.shop.com/products.xml",
    ]


def test_sitemap_urls_validates_robots_txt_target_url():
    with pytest.raises(UnsafeURLError):
        adapters.sitemap_urls({"id": "bad", "base": "http://127.0.0.1"}, None, lambda *a: None, fetch_xml=lambda u: "")


def test_woo_and_listing_reject_off_origin_and_suffix_spoofed_urls():
    class FakeHttp:
        def __init__(self, responses):
            self.responses = responses

        def get(self, url, **kw):
            return self.responses.get(url)

    base = "https://shop.com"
    http = FakeHttp({
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=1": (
            '[{"id": 1, "name": "Omega 3 EPA", "slug": "omega-3", '
            '"permalink": "https://evilshop.com/omega-3", "short_description": "Omega 3", '
            '"prices": {"price": "1990", "currency_minor_unit": 2, "currency_code": "EUR"}, '
            '"is_in_stock": true, "variations": []}, '
            '{"id": 2, "name": "Omega 3 Safe", "slug": "omega-3-safe", '
            '"permalink": "http://169.254.169.254/latest/meta-data/", "short_description": "Omega 3", '
            '"prices": {"price": "1990", "currency_minor_unit": 2, "currency_code": "EUR"}, '
            '"is_in_stock": true, "variations": []}, '
            '{"id": 3, "name": "Omega 3 Good", "slug": "omega-3-good", '
            '"permalink": "https://www.shop.com/omega-3-good", "short_description": "Omega 3", '
            '"prices": {"price": "1990", "currency_minor_unit": 2, "currency_code": "EUR"}, '
            '"is_in_stock": true, "variations": []}]'
        ),
        f"{base}/wp-json/wc/store/v1/products?per_page=100&page=2": "[]",
    })
    offers = list(adapters.woo({"id": "shop", "base": base}, http, lambda *a: None))
    assert [o["url"] for o in offers] == ["https://www.shop.com/omega-3-good"]

    visited = []

    def fake_page(u):
        visited.append(u)
        if u == "https://shop.com/list":
            return (
                '<a href="https://evilshop.com/p/omega-3.html">bad</a>'
                '<a href="http://127.0.0.1/p/omega-3.html">loopback</a>'
                '<a href="/p/omega-3-good.html">good</a>'
            )
        return "<html><h1>Omega 3 Good</h1></html>"

    list(
        adapters.listing(
            {
                "id": "shop",
                "base": "https://shop.com",
                "listings": ["https://shop.com/list"],
                "product_pattern": r"/p/[^/]+\.html",
            },
            None,
            lambda *a: None,
            fetch_page=fake_page,
        )
    )
    assert visited == ["https://shop.com/list", "https://shop.com/p/omega-3-good.html"]


def test_browser_route_guard_and_navigation_validation(monkeypatch):
    monkeypatch.setattr("omega.netsec.socket.getaddrinfo", _public_dns)
    br = Browser(raw_delay=0)
    br.page = MagicMock()

    for bad in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        with pytest.raises(UnsafeURLError):
            br.get(bad)
        with pytest.raises(UnsafeURLError):
            br.get_raw(bad)
    br.page.goto.assert_not_called()
    br.page.evaluate.assert_not_called()

    for bad in ("http://127.0.0.1/api", "http://[::1]/x", "http://169.254.169.254/", "file:///etc/passwd"):
        route = MagicMock(request=SimpleNamespace(url=bad, resource_type="xhr"))
        br._handle_route(route)
        route.abort.assert_called_once()
        route.continue_.assert_not_called()

    ok_route = MagicMock(request=SimpleNamespace(url="https://shop.test/api", resource_type="xhr"))
    br._handle_route(ok_route)
    ok_route.continue_.assert_called_once()
    ok_route.abort.assert_not_called()

    # blob:/data: subresources are allowed so challenge workers and inline CSS don't break
    blob_route = MagicMock(request=SimpleNamespace(url="blob:https://shop.test/worker-1", resource_type="script"))
    br._handle_route(blob_route)
    blob_route.continue_.assert_called_once()
    blob_route.abort.assert_not_called()

    # get_raw validates the final response URL returned by fetch
    br._origins.add("https://shop.test")
    br.page.evaluate.side_effect = ["https://shop.test", [200, "secret", "http://127.0.0.1/secret"]]
    with pytest.raises(UnsafeURLError):
        br.get_raw("https://shop.test/sitemap.xml")


def test_collect_sitemap_does_not_fallback_to_browser_on_unsafe_url(tmp_path, monkeypatch):
    from omega import collect

    monkeypatch.setattr(collect, "RAW", tmp_path / "raw")
    monkeypatch.setattr(collect, "HTML", tmp_path / "html")
    monkeypatch.setattr(collect, "PAGE_TEXT", tmp_path / "page_text")

    class GuardedHttp:
        def get(self, url, **kw):
            raise UnsafeURLError(f"blocked redirect for {url}")

    browser_calls = []

    class FakeBrowser:
        def get_raw(self, url):
            browser_calls.append(url)
            return ""

        def get(self, url, **kw):
            browser_calls.append(url)
            return ""

    src = {"id": "shop", "name": "Shop", "country": "ES", "kind": "sitemap", "base": "https://shop.test",
           "sitemaps": ["https://shop.test/sitemap.xml"]}
    st = collect.run_source(src, GuardedHttp(), collect.PageCache(0), browser=FakeBrowser())
    assert browser_calls == []
    assert st["offers"] == 0
