"""Collect raw offers from every source in catalog.json into .cache/raw/<source>.jsonl.

Usage:
  python -m omega.collect                 # all http sources, then browser sources
  python -m omega.collect --only hsn onatera
  python -m omega.collect --no-browser
"""

import argparse
import concurrent.futures as cf
import faulthandler
import gzip
import hashlib
import json
import math
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from . import adapters
from .http import Blocked, Http

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"
RAW = CACHE / "raw"
PAGE_TEXT = ROOT / "data" / "page_text"
HTML = CACHE / "html"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


class PageCache:
    """Reuses pages fetched within max_age seconds (local iteration); 0 disables reuse."""

    def __init__(self, max_age):
        self.max_age = max_age
        HTML.mkdir(parents=True, exist_ok=True)

    def path(self, url):
        return HTML / (hashlib.sha1(url.encode()).hexdigest() + ".html.gz")

    def get(self, url):
        p = self.path(url)
        if self.max_age and p.exists() and time.time() - p.stat().st_mtime < self.max_age:
            return gzip.decompress(p.read_bytes()).decode("utf-8", "ignore")
        return None

    def put(self, url, html):
        p = self.path(url)
        data = gzip.compress(html.encode("utf-8", "ignore"))
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)


def run_source(src, http, cache, browser=None):
    t0 = time.time()
    budget = src.get("budget_s", 1500 if browser else 1200)
    stats = {"id": src["id"], "pages": 0, "blocked": 0, "errors": 0, "offers": 0, "status": "ok",
             "via": "browser" if browser else "http"}
    offers = []
    streak = {"blocked": 0, "errors": 0}
    state_lock = threading.Lock()

    enriching = False

    def mark_partial(reason, msg):
        if enriching:
            return
        if not stats.get("partial"):
            stats["partial"] = reason
            log(f"{src['id']}: {msg}")

    def should_stop():
        with state_lock:
            return (
                streak["blocked"] >= 4
                or streak["errors"] >= 8
                or (time.time() - t0 > budget)
            )

    def fetch_page(url):
        cached = cache.get(url)
        if cached is not None:
            return cached
        with state_lock:
            if streak["blocked"] >= 4:
                mark_partial(f"blocked streak ({streak['blocked']})",
                             f"aborting after {streak['blocked']} consecutive blocks")
                return None
            if streak["errors"] >= 8:
                mark_partial(f"error streak ({streak['errors']})",
                             f"aborting after {streak['errors']} consecutive errors")
                return None
            if time.time() - t0 > budget:
                mark_partial(f"time budget {budget}s reached",
                             f"time budget reached after {stats['pages']} pages")
                return None
        try:
            if browser is not None:
                html = browser.get(url, selector=src.get("wait_for"))
            else:
                html = http.get(url)
            with state_lock:
                streak["blocked"] = streak["errors"] = 0
        except Blocked as e:
            with state_lock:
                stats["blocked"] += 1
                streak["blocked"] += 1
                blocked_streak = streak["blocked"]
                log(f"{src['id']}: blocked {e}")
                if blocked_streak >= 4:
                    mark_partial(f"blocked streak ({blocked_streak})",
                                 f"aborting after {blocked_streak} consecutive blocks")
            return None
        except Exception as e:
            with state_lock:
                stats["errors"] += 1
                streak["errors"] += 1
                error_streak = streak["errors"]
                log(f"{src['id']}: error {type(e).__name__} {str(e)[:120]}")
                if error_streak >= 8:
                    mark_partial(f"error streak ({error_streak})",
                                 f"aborting after {error_streak} consecutive errors")
            return None
        if html:
            cache.put(url, html)
            with state_lock:
                stats["pages"] += 1
                pages_done = stats["pages"]
            if pages_done % 50 == 0:
                log(f"{src['id']}: {pages_done} pages, {round(time.time() - t0)}s")
        return html

    fetch_page.should_stop = should_stop
    adapter_src = src
    if browser is not None and "in_source_workers" not in src and "max_concurrency" not in src:
        adapter_src = dict(src, in_source_workers=getattr(browser, "max_tabs", adapters.DEFAULT_IN_SOURCE_WORKERS))

    kind = src["kind"]
    try:
        if kind == "shopify":
            gen = adapters.shopify(src, http, log, fetch_json=browser.get_raw if browser is not None else None)
        elif kind == "woo":
            gen = adapters.woo(src, http, log)
        elif kind == "algolia":
            gen = adapters.algolia(src, http, log)
        elif kind == "sitemap":
            fetch_xml = None
            if browser is not None:
                def fetch_xml(u):
                    try:
                        return http.get(u, accept="application/xml,text/xml,*/*")
                    except Exception:
                        return browser.get_raw(u)
            gen = adapters.sitemap(adapter_src, http, log, fetch_page, fetch_xml)
        elif kind == "urls":
            gen = adapters.urls(adapter_src, http, log, fetch_page)
        elif kind == "listing":
            gen = adapters.listing(adapter_src, http, log, fetch_page)
        elif kind == "custom":
            from . import custom

            gen = getattr(custom, src["id"].replace("-", "_"))(src, http, log, fetch_page, browser)
        else:
            raise ValueError(kind)
        for o in gen:
            o.update(source=src["id"], shop=src["name"], country=src["country"], fetched_at=now())
            offers.append(o)
    except Blocked as e:
        stats["status"] = f"blocked: {e}"
    except Exception as e:
        stats["status"] = f"error: {type(e).__name__}: {str(e)[:200]}"
        traceback.print_exc()
    if offers and (kind in ("woo", "shopify") or src.get("algolia", {}).get("pages")):
        # Feed offers are already complete; enrichment aborts should not mark the offer list partial.
        enriching = True
        # Feeds carry short descriptions; composition tables live on the product page.
        # A shop that blocks GitHub's IPs falls back to the page text saved by the last run that
        # could reach it (data/page_text/<id>.json, also refreshable from any machine).
        saved_path = PAGE_TEXT / f"{src['id']}.json"
        saved = json.loads(saved_path.read_text()) if saved_path.exists() else {}
        url_counts = {}
        unique_urls = []
        for o in offers:
            u = o["url"]
            if u not in url_counts:
                unique_urls.append(u)
            url_counts[u] = url_counts.get(u, 0) + 1
        default_workers = (
            getattr(browser, "max_tabs", adapters.DEFAULT_IN_SOURCE_WORKERS)
            if browser is not None
            else adapters.DEFAULT_IN_SOURCE_WORKERS
        )
        enrich_workers = adapters._in_source_workers(src, default=default_workers)
        pages = {}
        for u, html in adapters.fetch_batch(
            unique_urls, fetch_page, workers=enrich_workers, wave_size=enrich_workers, stop_check=should_stop
        ):
            found = adapters.page_offers(src, u, html) if html else []
            if found:
                saved[u] = {k: found[0].get(k) for k in ("gtin", "brand", "text")}
            pages[u] = (found, [saved[u]] if u in saved else [])
        for o in offers:
            u = o["url"]
            found, fallback = pages.get(u, ([], [saved[u]] if u in saved else []))
            extra = found[:1] or fallback
            if extra:
                o["gtin"] = o.get("gtin") or extra[0].get("gtin")
                o["brand"] = o.get("brand") or extra[0].get("brand")
                if (
                    not o.get("price")
                    and url_counts[u] == 1
                    and len(found) == 1
                    and found[0].get("price")
                    and found[0]["price"] > 0
                ):
                    o["price"] = found[0]["price"]
                o["text"] = (o.get("text") or "") + " \n " + (extra[0].get("text") or "")
        if src.get("algolia", {}).get("pages") and saved:
            PAGE_TEXT.mkdir(parents=True, exist_ok=True)
            saved_path.write_text(json.dumps(saved, ensure_ascii=False, indent=0, sort_keys=True))
    if stats["status"] == "ok" and offers and stats["blocked"] and not stats["pages"]:
        stats["status"] = "blocked: product pages"  # offers kept; the browser step retries
    if stats["status"] == "ok" and not offers:
        stats["status"] = "empty" if not stats["blocked"] else "blocked"
    if stats["status"] == "ok" and stats.get("partial"):
        stats["status"] = "partial"
    stats["offers"] = len(offers)
    stats["seconds"] = round(time.time() - t0)
    RAW.mkdir(parents=True, exist_ok=True)
    raw_path = RAW / f"{src['id']}.jsonl"
    prior_count = sum(1 for line in raw_path.open() if line.strip()) if raw_path.exists() else 0
    # Only preserve a larger prior raw file during a browser retry in the same run;
    # multi-day carryover and TTL enforcement belong solely to omega.build.carry_over.
    keep_prior_raw = browser is not None and prior_count > len(offers)
    if not keep_prior_raw:
        with open(raw_path, "w") as f:
            for o in offers:
                f.write(json.dumps(o, ensure_ascii=False) + "\n")
    log(f"{src['id']}: {stats}")
    return stats


DEFAULT_MIN_OK_RATIO = 0.5
DEFAULT_MIN_OK_OFFERS = 1


def _resolve_threshold(cli_val, env_name, parse, ap, *, low=0, high=None):
    val = cli_val
    if val is None:
        raw = os.environ.get(env_name, "").strip()
        if raw:
            try:
                val = parse(raw)
            except ValueError:
                ap.error(f"invalid {env_name}={raw!r}")
    if val is not None:
        if (isinstance(val, float) and not math.isfinite(val)) or val < low or (high is not None and val > high):
            ap.error(f"threshold out of range: {val!r}")
    return val


def check_health(
    sources,
    *,
    partial=False,
    browser_only=False,
    min_sources=None,
    min_ratio=None,
    min_offers=None,
):
    """Evaluate collector run health against configured thresholds.

    Partial runs (--only) skip default full-catalog thresholds unless explicit
    min_sources/min_ratio/min_offers thresholds are supplied.
    """
    total = len(sources)
    ok = sum(1 for s in sources if s.get("offers", 0) > 0)
    total_offers = sum(s.get("offers", 0) for s in sources)
    summary = f"{ok}/{total} sources with offers, {total_offers} offers"

    if total == 0:
        if partial or browser_only:
            return True, f"no sources selected ({summary})"
        return False, f"no sources ran ({summary})"

    has_explicit = any(v is not None for v in (min_sources, min_ratio, min_offers))
    if partial and not has_explicit:
        if ok > 0:
            return True, summary
        return False, f"partial run yielded 0 sources with offers ({summary})"

    eff_ratio = min_ratio
    if eff_ratio is None and not browser_only and not partial:
        eff_ratio = DEFAULT_MIN_OK_RATIO
    eff_offers = DEFAULT_MIN_OK_OFFERS if (min_offers is None and not partial) else min_offers

    reasons = []
    if (
        ok == 0
        and (min_sources is None or min_sources > 0)
        and (eff_ratio is None or eff_ratio > 0)
        and (eff_offers is None or eff_offers > 0)
    ):
        reasons.append("0 sources returned offers")
    if min_sources is not None and ok < min_sources:
        reasons.append(f"ok sources {ok} < min {min_sources}")
    if eff_ratio is not None and (ok / total) < eff_ratio:
        reasons.append(f"ok ratio {ok / total:.2f} < min {eff_ratio:.2f}")
    if eff_offers is not None and total_offers < eff_offers:
        reasons.append(f"offers {total_offers} < min {eff_offers}")

    if reasons:
        return False, f"health check failed ({'; '.join(reasons)}; {summary})"
    return True, summary


def main(argv=None):
    # If a request ever hangs past the per-request timeout, dump every thread's stack once.
    faulthandler.dump_traceback_later(1500, exit=False)
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--skip", nargs="*", default=[])
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser-only", action="store_true")
    ap.add_argument("--cache-age", type=int, default=int(os.environ.get("OMEGA_CACHE_AGE", "0")))
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--min-ok-sources", type=int, default=None)
    ap.add_argument("--min-ok-ratio", type=float, default=None)
    ap.add_argument("--min-ok-offers", type=int, default=None)
    args = ap.parse_args(argv)
    min_sources = _resolve_threshold(args.min_ok_sources, "OMEGA_MIN_OK_SOURCES", int, ap, low=0)
    min_ratio = _resolve_threshold(args.min_ok_ratio, "OMEGA_MIN_OK_RATIO", float, ap, low=0.0, high=1.0)
    min_offers = _resolve_threshold(args.min_ok_offers, "OMEGA_MIN_OK_OFFERS", int, ap, low=0)

    catalog = json.loads((ROOT / "catalog.json").read_text())["sources"]
    sources = [s for s in catalog if not s.get("disabled")]
    if args.only:
        sources = [s for s in sources if s["id"] in args.only]
    sources = [s for s in sources if s["id"] not in args.skip]
    http = Http(delay=float(os.environ.get("OMEGA_DELAY", "1.0")), log=log)
    cache = PageCache(args.cache_age)
    report = {"started_at": now(), "sources": []}

    plain = [s for s in sources if not s.get("browser")]
    via_browser = [s for s in sources if s.get("browser")]
    delay = float(os.environ.get("OMEGA_DELAY", "1.0"))
    (ROOT / "runs").mkdir(exist_ok=True)
    report_path = ROOT / "runs" / ("report-browser.json" if args.browser_only else "report.json")
    report_lock = threading.Lock()

    def write_report(finished=False):
        with report_lock:
            if finished:
                report["finished_at"] = now()
                report["http"] = http.stats
            report_path.write_text(json.dumps(report, indent=1))

    if not args.browser_only:
        # Pace Shopify stores serially so all stores do not hit Shopify's shared edge in one burst.
        shopify_lock = threading.Lock()

        def run_plain(s):
            max_conc = adapters._in_source_workers(s)
            if s["kind"] == "shopify":
                client = Http(delay=delay, log=log)
                if hasattr(client, "max_concurrency"):
                    client.max_concurrency = 1
                with shopify_lock:
                    st = run_source(s, client, cache)
                    time.sleep(delay)
            else:
                src_delay = float(s.get("delay", delay / max(1, min(max_conc, 3))))
                client = Http(delay=src_delay, log=log)
                if hasattr(client, "max_concurrency"):
                    client.max_concurrency = max_conc
                st = run_source(s, client, cache)
            with report_lock:
                report["sources"].append(st)
            write_report()
            return st

        with cf.ThreadPoolExecutor(args.workers) as ex:
            # One client per source: curl sessions are not shared between threads.
            list(ex.map(run_plain, plain))
    if args.browser_only:
        # Retry in Chromium the plain sources that were blocked in the HTTP phase.
        prev = ROOT / "runs" / "report.json"
        if prev.exists():
            blocked = {s["id"] for s in json.loads(prev.read_text())["sources"]
                       if "blocked" in s["status"]
                       or "blocked" in (s.get("partial") or "")
                       or (not s["offers"] and s["blocked"])}
            via_browser += [
                dict(s, budget_s=min(s.get("budget_s", 300), 300))
                for s in plain if s["id"] in blocked
            ]
            if blocked:
                log(f"retrying in browser: {', '.join(sorted(blocked))}")
    if via_browser and not args.no_browser:
        from .browser import Browser

        with Browser(log=log) as br:
            for s in via_browser:
                report["sources"].append(run_source(s, http, cache, browser=br))
                write_report()

    write_report(finished=True)
    healthy, message = check_health(
        report["sources"],
        partial=bool(args.only),
        browser_only=args.browser_only,
        min_sources=min_sources,
        min_ratio=min_ratio,
        min_offers=min_offers,
    )
    log(f"done: {message}")
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
