"""Extract a product offer from an HTML product page: JSON-LD first, then meta tags, plus text."""

import html as htmllib
import json
import re

from selectolax.parser import HTMLParser


def _walk(node):
    if isinstance(node, list):
        for x in node:
            yield from _walk(x)
    elif isinstance(node, dict):
        yield node
        for k in ("@graph", "mainEntity", "hasVariant"):
            if k in node:
                yield from _walk(node[k])


def _types(node):
    t = node.get("@type", [])
    return {t} if isinstance(t, str) else set(t)


def _loads(raw):
    raw = raw.strip().rstrip(";")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Some shops leave raw newlines or trailing commas in JSON-LD.
        cleaned = re.sub(r",\s*([}\]])", r"\1", raw.replace("\n", " ").replace("\t", " "))
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("\u00a0", "").replace("\u202f", "").replace("€", "").replace("EUR", "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})*,\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _pos(v):
    n = _num(v)
    return n if n is not None and n > 0 else None


SIZE_PROP_RE = re.compile(
    r"size|pack|format|formato|tama[ñn]o|conten|cantidad|quantit|count|unit|poids|peso|volume|net|cap|perl|g[ée]l",
    re.I,
)


def _size_hint(node, *, include_description=True):
    parts = []
    sz = node.get("size")
    if isinstance(sz, str) and sz.strip():
        parts.append(sz.strip())
    elif isinstance(sz, dict):
        v = sz.get("name") or f"{sz.get('value') or ''} {sz.get('unitText') or ''}".strip()
        if v:
            parts.append(str(v).strip())
    props = node.get("additionalProperty")
    if isinstance(props, dict):
        props = [props]
    if isinstance(props, list):
        for prop in props:
            if not isinstance(prop, dict):
                continue
            pname = str(prop.get("name") or "")
            if not SIZE_PROP_RE.search(pname):
                continue
            val = prop.get("value")
            unit = prop.get("unitText") or ""
            if val is not None and str(val).strip():
                text = f"{val} {unit}".strip()
                if len(text) <= 80:
                    parts.append(text)
    if include_description and node.get("description"):
        desc = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", str(node["description"])))).strip()
        if desc and len(desc) <= 80:
            parts.append(desc)
    return " ".join(dict.fromkeys(parts)) or None


def _offers(o):
    if isinstance(o, dict) and "offers" in o and o.get("@type") != "Offer":
        o = o["offers"]
    out = []
    for x in o if isinstance(o, list) else [o]:
        if not isinstance(x, dict):
            continue
        if "offers" in x and isinstance(x["offers"], (list, dict)):
            out.extend(_offers(x["offers"]))
            continue
        price = _pos(x.get("price")) or _pos(x.get("lowPrice"))
        if price is None and isinstance(x.get("priceSpecification"), dict):
            price = _pos(x["priceSpecification"].get("price"))
        if price is None and isinstance(x.get("priceSpecification"), list):
            for ps in x["priceSpecification"]:
                price = price or _pos(ps.get("price"))
        name = x.get("name")
        hint = _size_hint(x, include_description=True)
        if hint and (not name or hint.lower() not in name.lower()):
            name = f"{name} {hint}".strip() if name else hint
        out.append(
            {
                "price": price,
                "high": _num(x.get("highPrice")),
                "currency": x.get("priceCurrency"),
                "availability": str(x.get("availability", "")).split("/")[-1] or None,
                "sku": x.get("sku"),
                "gtin": x.get("gtin13") or x.get("gtin") or x.get("gtin14") or x.get("gtin8"),
                "name": name,
                "url": x.get("url"),
            }
        )
    return out


def _fallback_price(tree, meta):
    price = _pos(
        meta.get("product:price:amount")
        or meta.get("og:price:amount")
        or meta.get("price")
    )
    if price is not None:
        return price
    n = tree.css_first('[itemprop="price"]')
    if n is not None:
        price = _pos(n.attributes.get("content") or n.text())
        if price is not None:
            return price
    for sel in (
        ".summary .price ins .woocommerce-Price-amount",
        ".summary .price .woocommerce-Price-amount",
    ):
        n = tree.css_first(sel)
        if n is not None:
            price = _pos(n.text())
            if price is not None:
                return price
    return None


def _brand(b):
    if isinstance(b, list):
        b = b[0] if b else None
    if isinstance(b, dict):
        return b.get("name")
    return b


def clean_text(tree):
    for sel in ("script", "style", "noscript", "svg", "header", "footer", "nav", "iframe"):
        for n in tree.css(sel):
            n.decompose()
    body = tree.body or tree.root
    txt = body.text(separator=" ") if body else ""
    return re.sub(r"\s+", " ", htmllib.unescape(txt)).strip()


def parse_product(html, url):
    tree = HTMLParser(html)
    products = []
    for s in tree.css('script[type="application/ld+json"]'):
        data = _loads(s.text() or "")
        if data is None:
            continue
        for node in _walk(data):
            if _types(node) & {"Product", "ProductGroup", "IndividualProduct", "Drug"}:
                products.append(node)
    meta = {}
    for m in tree.css("meta"):
        k = m.attributes.get("property") or m.attributes.get("name") or m.attributes.get("itemprop")
        v = m.attributes.get("content")
        if k and v and k not in meta:
            meta[k] = v
    title_node = tree.css_first("h1")
    h1 = re.sub(r"\s+", " ", title_node.text()).strip() if title_node else None
    rec = {"url": url, "h1": h1, "variants": []}
    if products:
        p = products[0]
        rec.update(
            name=p.get("name"),
            brand=_brand(p.get("brand")),
            gtin=p.get("gtin13") or p.get("gtin") or p.get("gtin14") or p.get("ean"),
            sku=p.get("sku"),
            description=htmllib.unescape(re.sub(r"<[^>]+>", " ", str(p.get("description") or ""))),
            image=(p.get("image")[0] if isinstance(p.get("image"), list) else p.get("image")),
        )
        if isinstance(rec["image"], dict):
            rec["image"] = rec["image"].get("url")
        main = [p] + [v for v in p.get("hasVariant", []) if isinstance(v, dict)] if isinstance(
            p.get("hasVariant"), list) else [p]
        for node in main:
            node_hint = _size_hint(node, include_description=(node is not p))
            for off in _offers(node):
                base_name = off.get("name") or node.get("name")
                if node_hint and (not base_name or node_hint.lower() not in base_name.lower()):
                    base_name = f"{base_name} {node_hint}".strip() if base_name else node_hint
                off["name"] = base_name
                off["gtin"] = off.get("gtin") or node.get("gtin13") or node.get("gtin")
                rec["variants"].append(off)
    if not rec.get("name"):
        rec["name"] = meta.get("og:title") or h1
    if not rec["variants"] or (len(rec["variants"]) == 1 and rec["variants"][0].get("price") is None):
        price = _fallback_price(tree, meta)
        if price is not None:
            currency = meta.get("product:price:currency") or meta.get("og:price:currency")
            if not rec["variants"]:
                # PrestaShop puts the selected combination in the itemprop url fragment.
                hint = meta.get("url") or ""
                frag = hint.split("#", 1)[1].replace("_", " ").replace("-", " ") if "#" in hint else None
                rec["variants"].append(
                    {
                        "price": price,
                        "currency": currency,
                        "availability": meta.get("product:availability"),
                        "name": frag or rec.get("name"),
                    }
                )
            else:
                rec["variants"][0]["price"] = price
                rec["variants"][0]["currency"] = rec["variants"][0].get("currency") or currency
    rec["text"] = clean_text(tree)
    return rec
