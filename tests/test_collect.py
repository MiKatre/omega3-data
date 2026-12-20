import json

from omega import collect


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
    assert healthy is False
    assert "ok ratio" in msg

    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 10}, {"id": "b", "offers": 5}],
        min_sources=3,
    )
    assert healthy is False
    assert "ok sources" in msg

    healthy, msg = collect.check_health(
        [{"id": "a", "offers": 2}, {"id": "b", "offers": 3}],
        min_offers=20,
    )
    assert healthy is False
    assert "offers 5 < min 20" in msg


def test_check_health_preserves_partial_and_browser_only_runs():
    healthy, _ = collect.check_health(
        [{"id": "a", "offers": 1}, {"id": "b", "offers": 0}, {"id": "c", "offers": 0}],
        partial=True,
        min_sources=10,
        min_ratio=0.9,
        min_offers=500,
    )
    assert healthy is True

    healthy, _ = collect.check_health([], partial=True)
    assert healthy is True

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

    # Full run: 1/3 ok (< 0.5 default ratio) must fail
    assert collect.main(["--no-browser"]) == 1
    # Lower threshold passes
    assert collect.main(["--no-browser", "--min-ok-ratio", "0.3"]) == 0
    # Partial --only run bypasses full-catalog threshold
    assert collect.main(["--no-browser", "--only", "s1", "s2", "s3"]) == 0
