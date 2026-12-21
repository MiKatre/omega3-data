"""Source adapters. Each yields raw offer dicts: shop fields, price, pack text and composition text."""

import concurrent.futures as cf
import html as htmllib
import json
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from curl_cffi import requests as cr

from .composition import BLEND_PATTERN
from .http import DEFAULT_MAX_BYTES, Blocked, FetchError, _read_bounded
from .netsec import UnsafeURLError, host_matches, is_http_url, safe_http_url, validate_url
from .page import parse_product

MARINE = re.compile(
    r"om[eé]ga[\s\-_]?3|omega3|\bEPA\b|\bDHA\b|krill|aceite de pescado|huile de poisson|fish oil|"
    r"h[ií]gado de bacalao|foie de morue|cod liver|epax|omegor|aceite de krill|calamar|calanus",
    re.I,
)
NOT_MARINE = re.compile(
    r"\b(lin|linaza|lino|flax|chia|ch[ií]a|perilla|p[eé]rilla|onagra|primrose|bourrache|borraja|argousier|"
    r"espino amarillo|sacha inchi|nigelle|n[ée]gra|courge|calabaza|cannabis|chanvre|c[áa]ñamo|"
    r"cam[ée]line|camelina)\b|"
    r"\b(perros?|gatos?|chiens?|chats?|mascotas?|pets?|dogs?|cats?|v[ée]t[ée]rinaire|veterinari[ao]|"
    r"caballos?|chevaux)\b|shampoo|champ[uú]|cr[eè]me|crema|\bs[ée]rum\b|lotion|gel douche|savon|"
    r"pienso|croquettes|t-shirt|shaker|libro|book|test kit|index test|"
    r"\b(gominolas?|gumm(?:y|ies)|gommes?|g[ée]lifi[ée]s?|jelly|masticables?|chewables?|chews?)\b|"
    rf"(?:{BLEND_PATTERN})|"
    r"\b(?:co[- ]?)?q[- ]?10\b|\bubiquinol\b|levure[\s\-]+de[\s\-]+riz[\s\-]+rouge|levadura[\s\-]+de[\s\-]+arroz[\s\-]+rojo",
    re.I,
)
ASTAXANTHIN = re.compile(r"astaxanth?in[ae]?", re.I)
KRILL = re.compile(r"krill", re.I)

SITEMAP_SKIP = re.compile(
    r"/blog|/c/|/categor|/ingredientes/|/actifs/|conseil|/articles?/|/b/|"
    r"/inhaltsstoffe|benefits|/guia|/dossier|/actualites|comprendre|/ranges/|libro|/avis|/reviews?|"
    r"/pages?/|/tag/|/search|/recherche|/buscar",
    re.I,
)
SITEMAP_KW = re.compile(
    r"om[eé]ga[-_ ]?3|omega3|(^|[-/_])epa([-_/]|$)|(^|[-/_])dha([-_/]|$)|krill|aceite-de-pescado|"
    r"huile-de-poisson|fish-oil|higado-de-bacalao|foie-de-morue|cod-liver|epax|omegor|"
    r"ultra-omega|omega-forte|super-omega|mega-omega|aceite-de-higado",
    re.I,
)

DEFAULT_IN_SOURCE_WORKERS = 4


def _in_source_workers(src, default=DEFAULT_IN_SOURCE_WORKERS):
    if not isinstance(src, dict):
        return max(1, int(default))
    val = src.get("in_source_workers", src.get("max_concurrency", default))
    return max(1, int(val))


def fetch_batch(items, fetch_fn, *, workers=DEFAULT_IN_SOURCE_WORKERS, wave_size=None, stop_check=None):
    """Fetch items in bounded parallel waves, returning [(item, result), ...] in input order."""
    items = list(items)
    if not items:
        return []
    workers = max(1, int(workers))
    if workers == 1 or len(items) == 1:
        out = []
        for item in items:
            if stop_check and stop_check():
                break
            out.append((item, fetch_fn(item)))
        return out
    wave = max(workers, int(wave_size)) if wave_size else workers
    out = []
    with cf.ThreadPoolExecutor(max_workers=min(workers, len(items))) as ex:
        for i in range(0, len(items), wave):
            if stop_check and stop_check():
                break
            chunk = items[i : i + wave]
            results = list(ex.map(fetch_fn, chunk))
            out.extend(zip(chunk, results))
    return out


def strip_html(s):
    s = re.sub(r"<(br|/p|/li|/tr|/td|/th|/h\d)[^>]*>", " \n ", s or "", flags=re.I)
    return re.sub(r"[ \t\r\f\v]+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def is_candidate(*texts):
    blob = " ".join(t or "" for t in texts)
    return bool(MARINE.search(blob))


def is_excluded(*texts):
    parts = []
    for t in texts:
        if not t:
            continue
        parts.append(urlsplit(t).path if isinstance(t, str) and t.startswith(("http://", "https://")) else str(t))
    blob = " ".join(parts)
    if NOT_MARINE.search(blob):
        return True
    return bool(ASTAXANTHIN.search(blob) and not KRILL.search(blob))


# ---------------------------------------------------------------- Shopify
def shopify(src, http, log, fetch_json=None):
    base = src["base"].rstrip("/")
    get_json = fetch_json or (lambda u: http.get(u, accept="application/json"))
    page = 1
    seen = 0
    while page <= 40:
        raw = get_json(f"{base}/products.json?limit=250&page={page}")
        products = json.loads(raw).get("products", [])
        if not products:
            break
        for p in products:
            seen += 1
            tags = p.get("tags") or []
            tags = tags if isinstance(tags, list) else [tags]
            body = strip_html(p.get("body_html"))
            head = " ".join([p["title"], p.get("product_type") or "", " ".join(tags), p["handle"]])
            if not is_candidate(head) or is_excluded(p["title"], p["handle"]):
                continue
            url = safe_http_url(f"{base}/products/{p['handle']}")
            if not url or not host_matches(url, base):
                continue
            for v in p.get("variants", []):
                yield {
                    "url": url,
                    "product_name": p["title"],
                    "variant_name": None if v.get("title") in ("Default Title", "Default title")
                    else v.get("title"),
                    "brand": p.get("vendor"),
                    "gtin": v.get("barcode") or None,
                    "sku": v.get("sku"),
                    "price": float(v["price"]) if v.get("price") else None,
                    "currency": src.get("currency", "EUR"),
                    "available": v.get("available"),
                    "image": (p.get("images") or [{}])[0].get("src"),
                    "text": body,
                }
        page += 1
    log(f"{src['id']}: scanned {seen} products")


# ---------------------------------------------------------------- WooCommerce Store API
def _woo_price(prices):
    pr = prices if isinstance(prices, dict) else {}
    currency = pr.get("currency_code") or "EUR"
    cands = [pr.get("price"), pr.get("regular_price")]
    prange = pr.get("price_range")
    if isinstance(prange, dict):
        cands.extend([prange.get("min_amount"), prange.get("max_amount")])
    if not any(raw not in (None, "") for raw in cands):
        return None, currency
    raw_unit = pr.get("currency_minor_unit", 2)
    if isinstance(raw_unit, (bool, float)):
        return None, currency
    try:
        unit = int(raw_unit)
    except (TypeError, ValueError):
        return None, currency
    if not 0 <= unit <= 6:
        return None, currency
    minor = 10**unit
    for raw in cands:
        if raw in (None, "") or isinstance(raw, (bool, float)):
            continue
        try:
            val = int(raw) / minor
        except (TypeError, ValueError, OverflowError):
            continue
        if val > 0:
            return val, currency
    return None, currency


def _woo_attributes_text(attrs):
    parts = []
    for a in attrs or []:
        if not isinstance(a, dict):
            continue
        name = htmllib.unescape(str(a.get("name") or "")).strip()
        vals = []
        for t in a.get("terms") or []:
            if isinstance(t, dict) and t.get("name"):
                vals.append(htmllib.unescape(str(t["name"])).strip())
            elif isinstance(t, str) and t.strip():
                vals.append(htmllib.unescape(t).strip())
        if a.get("value"):
            vals.append(htmllib.unescape(str(a["value"])).strip())
        for opt in a.get("options") or []:
            if opt:
                vals.append(htmllib.unescape(str(opt)).strip())
        if vals:
            parts.append(f"{name}: {', '.join(vals)}" if name else ", ".join(vals))
    return " \n ".join(parts)


def _woo_variant_name(raw_variation):
    if not raw_variation:
        return None
    parts = [re.sub(r"^[^:]+:\s*", "", part).strip() for part in raw_variation.split(",")]
    return " ".join(p for p in parts if p) or None


def woo(src, http, log):
    base = src["base"].rstrip("/")
    workers = _in_source_workers(src)
    page = 1
    while page <= 30:
        raw = http.get(f"{base}/wp-json/wc/store/v1/products?per_page=100&page={page}",
                       accept="application/json", allow_404=True)
        if raw is None:
            break
        products = json.loads(raw)
        if not products:
            break
        candidates = []
        var_ids = []
        for p in products:
            name = htmllib.unescape(p["name"])
            short = strip_html(p.get("short_description"))
            attrs_text = _woo_attributes_text(p.get("attributes"))
            base_body = strip_html((p.get("short_description") or "") + " \n " + (p.get("description") or ""))
            body = (base_body + " \n " + attrs_text).strip() if attrs_text else base_body
            cats = " ".join(c.get("name", "") for c in p.get("categories", []))
            if not is_candidate(name, cats, p.get("slug"), short) or is_excluded(name, p.get("slug"), p.get("permalink")):
                continue
            p_vids = [v["id"] for v in (p.get("variations") or []) if v.get("id")]
            var_ids.extend(p_vids)
            candidates.append((p, name, base_body, body, p_vids))
        unique_vids = list(dict.fromkeys(var_ids))
        var_by_id = {}
        if unique_vids:
            def _fetch_var(vid):
                return http.get(
                    f"{base}/wp-json/wc/store/v1/products/{vid}",
                    accept="application/json",
                    allow_404=True,
                )

            for vid, vraw in fetch_batch(unique_vids, _fetch_var, workers=workers, wave_size=workers):
                if vraw:
                    var_by_id[vid] = json.loads(vraw)
        for p, name, base_body, body, p_vids in candidates:
            brand = (p.get("brands") or [{}])[0].get("name") if p.get("brands") else None
            default_image = (p.get("images") or [{}])[0].get("src")
            variations = [var_by_id[vid] for vid in p_vids if vid in var_by_id]
            if variations:
                for v in variations:
                    raw_url = v.get("permalink") or p.get("permalink")
                    offer_url = safe_http_url(raw_url)
                    if not offer_url or not host_matches(offer_url, base):
                        log(f"{src['id']}: skipping off-origin woo permalink {raw_url!r}")
                        continue
                    price, currency = _woo_price(v.get("prices"))
                    v_attrs = _woo_attributes_text(v.get("attributes"))
                    v_body = (base_body + " \n " + v_attrs).strip() if v_attrs else body
                    yield {
                        "url": offer_url,
                        "product_name": name,
                        "variant_name": _woo_variant_name(htmllib.unescape(v.get("variation") or "")),
                        "brand": brand,
                        "gtin": None,
                        "sku": v.get("sku") or p.get("sku"),
                        "price": price,
                        "currency": currency,
                        "available": v.get("is_in_stock"),
                        "image": (v.get("images") or [{}])[0].get("src") or default_image,
                        "text": v_body,
                        "_needs_page": True,
                    }
            else:
                raw_url = p.get("permalink")
                offer_url = safe_http_url(raw_url)
                if not offer_url or not host_matches(offer_url, base):
                    log(f"{src['id']}: skipping off-origin woo permalink {raw_url!r}")
                    continue
                price, currency = _woo_price(p.get("prices"))
                yield {
                    "url": offer_url,
                    "product_name": name,
                    "variant_name": None,
                    "brand": brand,
                    "gtin": None,
                    "sku": p.get("sku"),
                    "price": price,
                    "currency": currency,
                    "available": p.get("is_in_stock"),
                    "image": default_image,
                    "text": body,
                    "_needs_page": True,
                }
        page += 1


# ---------------------------------------------------------------- Algolia search index
ALGOLIA_QUERIES = ("omega", "krill", "dha", "epa", "huile de poisson", "foie de morue", "calamar",
                   "epax", "aceite de pescado", "fish oil")


def algolia(src, http, log):
    """Shops whose search runs on Algolia, using the search-only key the shop's own page publishes.
    Algolia's hosts are not behind the shop's bot protection."""
    a = src["algolia"]
    url = f"https://{a['app']}-dsn.algolia.net/1/indexes/{a['index']}/query"
    validate_url(url, allowed_hosts=["algolia.net"])
    headers = {"X-Algolia-Application-Id": a["app"], "X-Algolia-API-Key": a["key"]}
    base = src["base"].rstrip("/")
    hits = {}
    for q in a.get("queries", ALGOLIA_QUERIES):
        for page in range(10):
            body = json.dumps({"query": q, "hitsPerPage": 100, "page": page})
            for attempt in range(3):
                r = None
                try:
                    r = cr.post(url, data=body, headers=headers, timeout=30, allow_redirects=False, stream=True)
                    if r.status_code != 200:
                        if 300 <= r.status_code < 400:
                            raise FetchError(f"Algolia unexpected redirect HTTP {r.status_code} {url}")
                        r.raise_for_status()
                    raw_bytes = _read_bounded(r, DEFAULT_MAX_BYTES, url)
                    d = json.loads(raw_bytes)
                    break
                except FetchError:
                    raise
                except Exception:
                    if attempt == 2:
                        raise
                finally:
                    close = getattr(r, "close", None)
                    if callable(close):
                        close()
            for h in d.get("hits", []):
                hits.setdefault(h["objectID"], h)
            if page + 1 >= d.get("nbPages", 0):
                break
    log(f"{src['id']}: {len(hits)} index hits")
    for h in hits.values():
        name = htmllib.unescape(h.get("name") or "")
        head = " ".join([name, h.get("slug") or "", " ".join(h.get("ingredients") or []),
                         " ".join(h.get("active_ingredients") or [])])
        if h.get("type") not in (None, "product") or h.get("bundle") or not is_candidate(head) \
                or is_excluded(name, h.get("slug"), h.get("url")) or re.match(r"(?i)pack\b", name):
            continue
        for v in h.get("variants") or []:
            if v.get("enabled") is False:
                continue
            raw_url = v.get("url") or h.get("url")
            offer_url = safe_http_url(urljoin(base, raw_url)) if isinstance(raw_url, str) and raw_url.strip() else None
            if not offer_url or not host_matches(offer_url, base):
                log(f"{src['id']}: skipping off-origin algolia url {raw_url!r}")
                continue
            text = strip_html(" \n ".join(x or "" for x in (
                v.get("short_description"), v.get("main_feature"), v.get("advantage"),
                v.get("description"))))
            yield {
                "url": offer_url,
                "product_name": f"{name} - {v.get('name')}" if v.get("name") else name,
                "variant_name": v.get("name"),
                "brand": h.get("brand_name"),
                "gtin": None,
                "sku": v.get("code"),
                "price": v["price"] / 100 if v.get("price") else None,
                "currency": src.get("currency", "EUR"),
                "available": v.get("hasStock"),
                "image": h.get("main_image_url"),
                "text": text,
                "_needs_page": a.get("pages", False),
            }


SITEMAP_MAX_BYTES = 25 * 1024 * 1024  # Large pharmacy sitemaps (e.g. naturitas) exceed 10 MiB.


def _get_xml_http(http, url):
    import inspect

    params = inspect.signature(http.get).parameters.values()
    if any(p.name == "max_bytes" or p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return http.get(url, accept="application/xml,text/xml,*/*", max_bytes=SITEMAP_MAX_BYTES)
    return http.get(url, accept="application/xml,text/xml,*/*")


# ---------------------------------------------------------------- Sitemaps + product pages
def sitemap_urls(src, http, log, fetch_xml=None):
    allowed_hosts = [src["base"], *(src.get("sitemaps") or [])]
    get_xml = fetch_xml or (lambda u: _get_xml_http(http, u))
    maps = src.get("sitemaps")
    if not maps:
        robots_url = src["base"].rstrip("/") + "/robots.txt"
        validate_url(robots_url)
        try:
            rb = get_xml(robots_url) or ""
        except UnsafeURLError:
            raise
        except Exception:
            rb = ""
        raw_maps = re.findall(r"(?im)^sitemap:\s*(\S+)", rb)
        maps = []
        for sm in raw_maps:
            if is_http_url(sm) and host_matches(sm, allowed_hosts):
                maps.append(sm)
            else:
                log(f"{src['id']}: skipping off-origin sitemap from robots.txt: {sm!r}")
        if not maps:
            maps = [src["base"].rstrip("/") + "/sitemap.xml"]
    seen, queue, urls, blocked = set(), list(dict.fromkeys(maps)), [], []
    include = re.compile(src["include"]) if src.get("include") else None
    max_sitemaps = src.get("max_sitemaps", 80)
    workers = _in_source_workers(src)
    sub = src.get("sitemap_filter")

    def _fetch_one(m):
        try:
            return get_xml(m), None
        except UnsafeURLError:
            raise
        except Exception as e:
            return None, e

    while queue and len(seen) < max_sitemaps:
        batch = []
        while queue and len(seen) < max_sitemaps and len(batch) < workers:
            m = queue.pop(0)
            if m in seen:
                continue
            seen.add(m)
            if not is_http_url(m) or not host_matches(m, allowed_hosts):
                log(f"{src['id']}: skipping off-origin sitemap {m!r}")
                continue
            batch.append(m)
        if not batch:
            continue
        for m, (x, err) in fetch_batch(batch, _fetch_one, workers=workers, wave_size=workers):
            if err is not None:
                log(f"{src['id']}: sitemap {m} failed: {err}")
                if isinstance(err, Blocked):
                    blocked.append(err)
                continue
            locs = [htmllib.unescape(u) for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", x or "")]
            if "<sitemapindex" in (x or ""):
                locs.sort(key=lambda u: 0 if re.search(r"product|produit|producto|article", u, re.I) else 1)
                for u in locs:
                    if re.search(r"image|blog|post|categor|page-sitemap|cms|brand|marque|video", u, re.I):
                        continue
                    if sub and not re.search(sub, u):
                        continue
                    if not is_http_url(u) or not host_matches(u, allowed_hosts):
                        log(f"{src['id']}: skipping off-origin child sitemap {u!r}")
                        continue
                    queue.append(u)
            else:
                for u in locs:
                    if SITEMAP_KW.search(u) and not SITEMAP_SKIP.search(u):
                        if include and not include.search(u):
                            continue
                        if is_http_url(u) and host_matches(u, allowed_hosts):
                            urls.append(u)
    if not urls and blocked:
        # Every sitemap was refused: report the source as blocked so it is retried in Chromium.
        raise blocked[0]
    return sorted(set(urls))


def canonical_url(u):
    if not u:
        return ""
    p = urlsplit(u.strip())
    path = p.path.rstrip("/") or "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def page_offers(src, url, html):
    rec = parse_product(html, url)
    name = rec.get("name") or rec.get("h1") or ""
    if is_excluded(name, url):
        return []
    text = " \n ".join(x for x in [rec.get("description") or "", rec.get("text") or ""] if x)
    page_canon = canonical_url(url)
    out = []
    variants = rec["variants"] or [{}]
    for v in variants:
        if v.get("currency") and v["currency"] != "EUR":
            continue
        raw_offer_url = safe_http_url(v.get("url"))
        fallback_url = safe_http_url(url)
        allowed_origin = src.get("base") or fallback_url
        if raw_offer_url and allowed_origin and host_matches(raw_offer_url, allowed_origin):
            offer_url = raw_offer_url
        else:
            offer_url = fallback_url
        if not offer_url:
            continue
        is_own = canonical_url(offer_url) == page_canon
        out.append({
            "url": offer_url,
            "product_name": name,
            "variant_name": v.get("name") if v.get("name") and v.get("name") != name else None,
            "brand": rec.get("brand"),
            "gtin": v.get("gtin") or rec.get("gtin"),
            "sku": v.get("sku") or rec.get("sku"),
            "price": v.get("price"),
            "currency": v.get("currency") or "EUR",
            "available": None if not v.get("availability") else v["availability"] in (
                "InStock", "in stock", "instock", "LimitedAvailability", "OnlineOnly", "PreOrder"),
            "image": rec.get("image"),
            "text": text,
            "h1": rec.get("h1") if is_own else None,
        })
    # Drop unpriced ghost offers (e.g. from a ProductGroup parent node) when the same URL has priced offers.
    priced_urls = {canonical_url(o["url"]) for o in out if o["price"] is not None}
    out = [o for o in out if o["price"] is not None or canonical_url(o["url"]) not in priced_urls]
    # Several offers for the same variant are quantity tiers (buy 2, buy 3): keep the single-unit
    # price and remember the best tier separately.
    uniq = {}
    for o in out:
        k = (canonical_url(o["url"]), o["variant_name"], o["gtin"])
        if k in uniq:
            first = uniq[k]
            if o["price"] and first["price"] and o["price"] < first["price"]:
                first["volume_price"] = min(first.get("volume_price") or 1e9, o["price"])
            continue
        uniq[k] = o
    return list(uniq.values())


def _crawl_pages(src, page_urls, fetch_page):
    """Fetch product pages in bounded parallel waves and emit each variant URL once,
    preferring its own canonical page, in deterministic URL order."""
    workers = _in_source_workers(src)
    stop_check = getattr(fetch_page, "should_stop", None)
    by_url = {}
    for u, html in fetch_batch(page_urls, fetch_page, workers=workers, wave_size=workers, stop_check=stop_check):
        if html is None:
            continue
        page_canon = canonical_url(u)
        own_offers = []
        sib_by_url = {}
        for o in page_offers(src, u, html):
            cu = canonical_url(o["url"])
            if cu == page_canon:
                own_offers.append(o)
            else:
                sib_by_url.setdefault(cu, []).append(o)
        if own_offers:
            by_url[page_canon] = own_offers
        for cu, offs in sib_by_url.items():
            if cu not in by_url:
                by_url[cu] = offs
    for offs in by_url.values():
        yield from offs


def sitemap(src, http, log, fetch_page, fetch_xml=None):
    urls = sitemap_urls(src, http, log, fetch_xml)
    limit = src.get("max_pages", 400)
    log(f"{src['id']}: {len(urls)} candidate URLs from sitemaps")
    yield from _crawl_pages(src, urls[:limit], fetch_page)


def listing(src, http, log, fetch_page):
    """Category/search listing pages -> product links -> product pages."""
    allowed_hosts = [h for h in (src.get("base"), *src["listings"]) if h]
    workers = _in_source_workers(src)
    stop_check = getattr(fetch_page, "should_stop", None)
    links = []
    for lst, html in fetch_batch(src["listings"], fetch_page, workers=workers, wave_size=workers, stop_check=stop_check):
        if not html:
            continue
        for h in re.findall(r'href="([^"#]+)"', html):
            u = safe_http_url(urljoin(lst, htmllib.unescape(h)).split("?")[0])
            if not u or not host_matches(u, allowed_hosts):
                continue
            if re.search(src["product_pattern"], u) and SITEMAP_KW.search(u):
                links.append(u)
    links = list(dict.fromkeys(links))
    log(f"{src['id']}: {len(links)} product links from listings")
    yield from _crawl_pages(src, links[: src.get("max_pages", 200)], fetch_page)


def urls(src, http, log, fetch_page):
    """A fixed list of product pages (shops with one or two omega-3 products and no usable sitemap)."""
    yield from _crawl_pages(src, src["urls"], fetch_page)
