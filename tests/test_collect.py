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


def test_bulevip_error_streak_writes_partial_status_in_report(tmp_path, monkeypatch):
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


def test_partial_run_does_not_overwrite_larger_prior_raw_file(tmp_path, monkeypatch):
    raw_dir = tmp_path / ".cache" / "raw"
    raw_dir.mkdir(parents=True)
    raw_path = raw_dir / "bulevip.jsonl"
    prior_lines = [json.dumps({"url": f"https://bulevip.test/old-{i}"}) for i in range(37)]
    raw_path.write_text("\n".join(prior_lines) + "\n")

    monkeypatch.setattr(collect, "RAW", raw_dir)
    monkeypatch.setattr(collect.adapters, "urls", _fake_urls_adapter)

    class _FlakyHttp:
        def __init__(self):
            self.calls = 0

        def get(self, url):
            self.calls += 1
            if self.calls <= 3:
                return f"<html>ok {self.calls}</html>"
            raise Blocked("HTTP 403")

    st = collect.run_source(_bulevip_src(), _FlakyHttp(), _DummyCache())
    assert st["status"] == "partial"
    assert st["offers"] == 3
    kept_lines = [line for line in raw_path.read_text().splitlines() if line.strip()]
    assert len(kept_lines) == 37
    assert "old-0" in kept_lines[0]

    # A healthy ok run overwrites the prior raw file
    class _OkHttp:
        def get(self, url):
            return "<html>ok</html>"

    st_ok = collect.run_source(
        _bulevip_src(urls=[f"https://bulevip.test/new-{i}" for i in range(5)]),
        _OkHttp(),
        _DummyCache(),
    )
    assert st_ok["status"] == "ok"
    new_lines = [line for line in raw_path.read_text().splitlines() if line.strip()]
    assert len(new_lines) == 5
    assert "new-0" in new_lines[0]
