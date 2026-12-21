"""Build data/latest.json from raw offers: parse composition, group by product, attach IFOS lots.

Usage: python -m omega.build
"""

import html as htmllib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .adapters import is_excluded
from .composition import certs_of, form_of, kind_of, pack_from_text, pack_size, resolve, totox_claim
from .ifos import ALIASES, brand_matches
from .ifos import norm as brand_norm

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / ".cache" / "raw"
# Natural oils cannot be concentrated beyond these EPA+DHA amounts per unit.
KIND_MAX = {("cod_liver", "capsule"): 400, ("cod_liver", "ml"): 300, ("krill", "capsule"): 350,
            ("krill", "ml"): 300, ("blend", "capsule"): 700, ("algae", "capsule"): 900}
CONF_RANK = {"override": 4, "high": 3, "medium": 2, "low": 1, None: 0}

SHOP_SUFFIX = re.compile(
    r"\s*[|\-–—]\s*(onatera|prozis|drasanvi|puro omega|santé de l'athlète|salud del atleta|"
    r"atida|mifarma|dosfarma|promofarma|nutritienda|bulevip|myprotein|hsn|cocooncenter|newpharma|"
    r"pharma gdd|pharmashopi|supersmart|bulk|naturitas|greenweez|nutripure|comprar.*|"
    r"compra.*|achat.*|acheter.*|avis.*|precio.*|prix.*)\s*(?:[|\-–—].*)?$",
    re.I,
)


def slug(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def clean_name(n):
    n = re.sub(r"\s+", " ", htmllib.unescape(htmllib.unescape(n or ""))).strip()
    prev = None
    while prev != n:
        prev = n
        n = SHOP_SUFFIX.sub("", n).strip()
    return n


def gtin_of(v):
    d = re.sub(r"\D", "", str(v or ""))
    if len(d) == 12:
        d = "0" + d
    if len(d) == 14 and d.startswith("0"):
        d = d[1:]
    if len(d) not in (8, 13) or set(d) == {"0"}:
        return None
    return d


def load_overrides():
    p = ROOT / "overrides.json"
    return json.loads(p.read_text()) if p.exists() else {"rules": []}


def apply_override(o, rules):
    for r in rules:
        m = r["match"]
        if "gtin" in m and o.get("gtin") != m["gtin"]:
            continue
        if "url" in m and m["url"] not in (o.get("url") or ""):
            continue
        if "source" in m and o["source"] != m["source"]:
            continue
        if "name" in m and not re.search(m["name"], o.get("name") or "", re.I):
            continue
        if "exclude" in r:
            return "exclude"
        if "composition" in r:
            c = dict(r["composition"])
            c.setdefault("confidence", "override")
            c.setdefault("method", "reviewed")
            c["total"] = c.get("total") or (c.get("epa") or 0) + (c.get("dha") or 0)
            o["comp"] = c
        if "pack" in r:
            o["pack"] = r["pack"]
        for k in ("kind", "form", "brand"):
            if k in r:
                o[k] = r[k]
    return None


def offer_record(raw, rules):
    name = clean_name(raw.get("product_name") or raw.get("h1"))
    variant = raw.get("variant_name")
    if variant and re.fullmatch(r"(default title|\d+ ?(x|unidad|ud)?)", variant, re.I):
        variant = None
    full = f"{name} {variant}" if variant and variant.lower() not in name.lower() else name
    if is_excluded(full, raw.get("url")):
        return None
    text = raw.get("text") or ""
    pack = pack_size(variant, name, raw.get("h1"))
    if not pack:
        m = re.search(
            r"(?:contenido|contenu|contenance|contient|contains|formato|format|presentaci[oó]n|"
            r"conditionnement|envase de|bo[iî]te de|pot de|flacon de)\s*:?\s*(?:de\s+)?([^.\n]{0,40})",
            text, re.I)
        if m:
            pack = pack_size(m.group(1))
    if not pack:
        pack = pack_from_text(text, variant or name)
    o = {
        "source": raw["source"], "shop": raw["shop"], "country": raw["country"],
        "url": raw["url"], "name": full, "base_name": name,
        "brand": htmllib.unescape(raw["brand"]).strip() if raw.get("brand") else None,
        "gtin": gtin_of(raw.get("gtin")), "price": raw.get("price"),
        "available": raw.get("available"), "image": raw.get("image"),
        "fetched_at": raw.get("fetched_at"), "pack": pack,
    }
    o["kind"] = kind_of(full, text)
    o["comp"] = resolve(name, variant, text, pack)
    c = o["comp"]
    if c and c["confidence"] != "override":
        cap = KIND_MAX.get((o["kind"], c["unit"]))
        if cap and c["total"] > cap:
            o["comp"] = None
    o["form"] = form_of(text)
    o["certs"] = certs_of(f"{full} {text}")
    o["totox_claim"] = totox_claim(text)
    if apply_override(o, rules) == "exclude":
        return None
    if o["kind"] == "blend" or (o["pack"] and o["pack"].get("unit") == "gummy") or (o["comp"] and o["comp"].get("unit") == "gummy"):
        return None
    return o


def product_key(o):
    if o["gtin"]:
        return "g" + o["gtin"]
    n = re.sub(r"\b\d+\s*(?:c[áa]psulas?|capsules?|caps|perlas?|softgels?|g[ée]lules?|ml|uds?)\b",
               "", o["base_name"], flags=re.I)
    count = int(o["pack"]["count"]) if o["pack"] else 0
    return f"n{slug(o['source'])}:{slug(n)}:{count}"


def brand_candidates(o):
    out = []
    if o.get("brand"):
        out.append(o["brand"])
    words = re.findall(r"[\w'&+.-]+", o["base_name"])
    out += [" ".join(words[:k]) for k in (3, 2, 1) if len(words) >= k]
    out.append(o["shop"])
    return out


def ifos_index(path):
    if not path.exists():
        return {}, {}
    data = json.loads(path.read_text())
    brand_meta = {b["id"]: b for b in data.get("brands", [])}
    by_brand = defaultdict(list)
    for p in data.get("products", []):
        if p.get("report"):
            rec = dict(p)
            bm = brand_meta.get(rec.get("brand_id")) or {}
            for flag in ("ifos", "ikos", "iaos"):
                if flag not in rec and flag in bm:
                    rec[flag] = bool(bm[flag])
            by_brand[rec["brand_id"]].append(rec)
    brands = {b["id"]: brand_norm(b["name"]) for b in data.get("brands", [])}
    return by_brand, brands


RDA_WORDS = {
    "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0,
    "six": 6.0, "seven": 7.0, "eight": 8.0, "nine": 9.0, "ten": 10.0,
}
RDA_NUM = r"(?:\d+(?:\.\d+)?|" + "|".join(RDA_WORDS) + r")"
RDA_ADJ = (
    r"(?:(?:mini|small|large|soft|liquid|chewable|vegan|vegetarian|enteric(?:-coated)?|"
    r"easy-to-swallow|gelatin|concentrated|daily|lemon|citrus|orange|flavored)\s+){0,2}"
)
RDA_RE = re.compile(
    rf"\b(?P<lo>{RDA_NUM})\b\s*(?:\([^)]*\)\s*)?"
    rf"(?:(?:-|–|—|\bto\b|\ba\b|\bà\b)\s*(?P<hi>{RDA_NUM})\b\s*(?:\([^)]*\)\s*)?)?"
    rf"{RDA_ADJ}"
    rf"(?P<unit>softgels?|capsules?|caps?|pearls?|tablets?|gumm(?:y|ies)|ml|teaspoons?|tsp|tablespoons?|tbsp)\b",
    re.I,
)


def _parse_rda_num(tok):
    low = tok.lower()
    return RDA_WORDS[low] if low in RDA_WORDS else float(low)


def rda_count(rda):
    m = RDA_RE.search(rda or "")
    if not m:
        return None, None, None
    lo = _parse_rda_num(m.group("lo"))
    hi = _parse_rda_num(m.group("hi")) if m.group("hi") else lo
    if hi < lo:
        lo, hi = hi, lo
    w = m.group("unit").lower()
    if w in ("teaspoon", "teaspoons", "tsp"):
        return lo * 5.0, hi * 5.0, "ml"
    if w in ("tablespoon", "tablespoons", "tbsp"):
        return lo * 10.0, hi * 10.0, "ml"
    return lo, hi, ("ml" if w == "ml" else "capsule")


def tokens(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    stop = {"omega", "3", "omega-3", "capsules", "capsulas", "softgels", "perlas", "mg", "de", "the",
            "oil", "aceite", "huile", "fish", "pescado", "poisson", "con", "with", "avec", "y", "et"}
    return {t for t in re.findall(r"[a-z0-9]+", s) if t not in stop and len(t) > 1}


def _program_kind_ok(kind, p):
    pname = (p.get("name") or "").lower() + " " + (p.get("summary") or "").lower()
    has_ifos, has_ikos, has_iaos = p.get("ifos"), p.get("ikos"), p.get("iaos")
    has_flags = any(v is not None for v in (has_ifos, has_ikos, has_iaos))
    ikos_only = has_flags and bool(has_ikos) and not has_ifos and not has_iaos
    iaos_only = has_flags and bool(has_iaos) and not has_ifos and not has_ikos
    if kind == "krill":
        if has_flags and has_ikos is False:
            return False
        return "krill" in pname or ikos_only
    if kind == "blend":
        if has_flags and has_ifos is False and (has_ikos or has_iaos):
            return False
        return bool(re.search(r"3-6-9|omega 3-6|omega-6", pname))
    if kind == "algae":
        return bool(re.search(r"alga|vegan|schizo", pname)) or iaos_only
    if kind in ("fish", "cod_liver"):
        if has_flags and has_ifos is False and (has_ikos or has_iaos):
            return False
        return not re.search(r"krill|alga|vegan", pname)
    return True


def _dose_fits(rep, comp, k):
    has_epa, has_dha = "epa" in rep, "dha" in rep
    comp_epa = comp.get("epa") or 0
    comp_dha = comp.get("dha") or 0
    if has_epa and has_dha:
        pe, pd = rep["epa"]["label"] / k, rep["dha"]["label"] / k
        return (
            abs(pe - comp_epa) <= max(6, 0.06 * comp_epa)
            and abs(pd - comp_dha) <= max(6, 0.06 * comp_dha)
        )
    if has_epa:
        if comp_epa <= 0 or comp_dha > max(30, 0.05 * comp_epa):
            return False
        pe = rep["epa"]["label"] / k
        return abs(pe - comp_epa) <= max(6, 0.06 * comp_epa)
    if has_dha:
        if comp_dha <= 0 or comp_epa > max(30, 0.05 * comp_dha):
            return False
        pd = rep["dha"]["label"] / k
        return abs(pd - comp_dha) <= max(6, 0.06 * comp_dha)
    return False


def match_ifos(group, by_brand, brand_names):
    """Pick the registry product whose label EPA/DHA per daily dose matches this product."""
    comp = group["comp"]
    if not comp or (comp.get("epa") is None and comp.get("dha") is None):
        return None
    cands = set()
    for o in group["offers"]:
        for b in brand_candidates(o):
            n = brand_norm(b)
            if not n:
                continue
            if n in ALIASES:
                cands.add(ALIASES[n])
            for bid, bn in brand_names.items():
                if brand_matches(n, bn):
                    cands.add(bid)
    best = None
    for bid in cands:
        for p in by_brand.get(bid, []):
            rep = p["report"]
            if "epa" not in rep and "dha" not in rep:
                continue
            lo, _hi, unit = rda_count(p.get("rda"))
            if unit and unit != comp["unit"]:
                continue
            if lo is not None:
                # Labels are per single unit or per lower-bound daily serving; never range upper bound.
                divisors = sorted({1.0, lo})
            else:
                divisors = [1.0, 5.0, 8.0, 10.0] if comp["unit"] == "ml" else [1.0, 2.0, 3.0]
            fits = [k for k in divisors if _dose_fits(rep, comp, k)]
            if not fits:
                continue
            if not _program_kind_ok(group["kind"], p):
                continue
            nt = tokens(p.get("name"))
            gt = tokens(group["name"])
            sim = len(nt & gt) / max(1, len(nt | gt))
            if p.get("name") and sim == 0 and len(by_brand.get(bid, [])) > 1:
                continue
            pn = name_tokens(p.get("name"), p.get("brand"))
            gn = name_tokens(group["name"], group.get("brand"))
            if p.get("name") and (pn ^ gn) & DISTINCT - {"1000", "500", "2000", "3000", "700", "1200", "1500"}:
                continue
            k = fits[0]
            preferred = {1.0, lo} if lo is not None else {1.0}
            score = 1 + sim + (0.5 if k in preferred else 0) + (0.1 if k == 1.0 else 0)
            if best is None or score > best[0]:
                best = (score, p, k)
    if not best:
        return None
    p, k = best[1], best[2]
    rep = p["report"]
    return {
        "id": p["id"], "name": p.get("name"), "brand": p.get("brand"), "page": p["page"],
        "report_url": p.get("report_url"), "lot": p.get("lot"), "expiry": p.get("expiry"),
        "lots": p.get("lots"), "dose_units": k,
        "label": [rep["epa"]["label"] if "epa" in rep else 0, rep["dha"]["label"] if "dha" in rep else 0],
        "measured": [rep["epa"]["measured"] if "epa" in rep else 0, rep["dha"]["measured"] if "dha" in rep else 0],
        **{f: rep.get(f) for f in ("totox", "peroxide", "anisidine", "mercury", "pcbs", "dioxins")},
    }


def prune_conflicting_ifos(products):
    """Drop conflicting multi-scale attachments of the same IFOS report across products."""
    by_report = defaultdict(list)
    for g in products:
        ifos = g.get("ifos")
        if ifos and ifos.get("id"):
            by_report[ifos["id"]].append(g)
    pruned = 0
    for groups in by_report.values():
        scales = Counter(g["ifos"].get("dose_units") for g in groups)
        if len(scales) <= 1:
            continue
        # Keep the dominant scale; break ties toward single-unit (smaller dose_units).
        keep_scale = min(scales, key=lambda k: (-scales[k], k if k is not None else float("inf")))
        for g in groups:
            if g["ifos"].get("dose_units") != keep_scale:
                g["ifos"] = None
                pruned += 1
    return pruned


NAME_STOP = {"omega", "omega3", "3", "aceite", "huile", "oil", "de", "del", "la", "le", "les", "el", "con",
             "avec", "with", "y", "et", "and", "en", "pescado", "poisson", "poissons", "fish", "capsulas",
             "capsules", "capsule", "caps", "perlas", "perla", "gelules", "softgels", "blandas", "mg", "ml",
             "pack", "x", "complemento", "alimenticio", "complement", "alimentaire", "food", "supplement",
             "acidos", "grasos", "acides", "gras", "a", "au", "aux", "for", "para", "pour", "gel", "softgel"}
# Words that make a different product when one name has them and the other does not.
DISTINCT = {"ultra", "premium", "forte", "plus", "double", "dobbel", "doble", "triple", "super", "extra",
            "max", "mega", "concentrado", "concentrated", "concentre", "concentree", "dha", "epa", "kids",
            "ninos", "nino", "enfants", "enfant", "junior", "child", "children", "vegan", "vegano", "vegana",
            "vegetal", "vegetale", "krill", "higado", "foie", "morue", "bacalao", "cod", "liver", "6", "9",
            "d3", "k2", "cardio", "cerveau", "vision", "embarazo", "prenatal", "grossesse", "gummies",
            "gominolas", "gommes", "liquido", "liquide", "liquid", "msc", "1000", "500", "2000", "3000",
            "700", "1200", "1500", "infantil", "memoire", "memoria", "joint", "articulaciones", "q10"}


def name_tokens(name, brand):
    s = unicodedata.normalize("NFKD", strip_pack(name or "")).encode("ascii", "ignore").decode().lower()
    bt = set(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", brand or "").encode(
        "ascii", "ignore").decode().lower()))
    return {t for t in re.findall(r"[a-z0-9]+", s)
            if t not in NAME_STOP and t not in bt and (len(t) > 1 or t.isdigit())}


def propagate(products):
    """Give a composition to products whose listing has none, from the same product elsewhere.

    Same brand, same unit (capsule/ml), same kind and a near-identical name; candidates must agree.
    """
    known = defaultdict(list)
    for g in products:
        c = g["comp"]
        if c and c["confidence"] in ("high", "medium", "override") and "matched" not in c["method"]:
            known[(brand_key(g), g["kind"], c["unit"])].append((name_tokens(g["name"], g["brand"]), c, g))
    n = 0
    for g in products:
        if g["comp"] and g["comp"]["confidence"] != "low":
            continue
        unit = (g.get("pack") or {}).get("unit") or "capsule"
        cands = known.get((brand_key(g), g["kind"], unit), [])
        mine = name_tokens(g["name"], g["brand"])
        if not mine or not cands:
            continue
        scored = []
        for toks, c, other in cands:
            if not toks:
                continue
            if (mine ^ toks) & DISTINCT:
                continue
            sim = len(mine & toks) / len(mine | toks)
            scored.append((sim, c, other))
        scored.sort(key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.6:
            continue
        top = [x for x in scored if x[0] >= scored[0][0] - 0.1]
        totals = {round(x[1]["total"]) for x in top}
        if len(totals) != 1:
            continue
        sim, c, other = scored[0]
        g["comp"] = dict(c, confidence="medium", method=f"matched from {other['offers'][0]['shop']}",
                         snippet=f"Same product as \"{other['name']}\" ({other['offers'][0]['shop']}): "
                                 + (c.get("snippet") or "")[:200])
        n += 1
    return n


def is_excluded_offer(o, kind=None):
    return o.get("unit") == "gummy" or is_excluded(o.get("name"), o.get("url"), kind)


def _effective_kind(g):
    """Recompute stale 'blend' tags from older snapshots (fixes prior 'omega 3 60' false blends)."""
    kind = g.get("kind")
    if kind != "blend":
        return kind
    offer_names = " ".join(o.get("name") or "" for o in (g.get("offers") or []))
    snippet = (g.get("comp") or {}).get("snippet") or ""
    return kind_of(f"{g.get('name') or ''} {offer_names}", snippet)


def is_excluded_product(g):
    """Drop non-comparable formats (gummies, true blends, pets, co-actives) even on carried-over data."""
    eff_kind = _effective_kind(g)
    if eff_kind == "blend":
        return True
    comp = g.get("comp") or {}
    if comp.get("unit") == "gummy":
        return True
    offers = g.get("offers") or []
    if is_excluded(g.get("name"), g.get("brand"), eff_kind):
        return True
    if offers and all(is_excluded_offer(o, eff_kind) for o in offers):
        return True
    return False


def carry_over(products, report, max_age_days=7):
    """Keep last-known offers for sources that failed this run (marked by their old fetched_at)."""
    prev_path = ROOT / "data" / "latest.json"
    if not prev_path.exists():
        return {}
    failed = {s["id"] for s in report.get("sources", []) if s.get("offers", 0) == 0}
    if not failed:
        return {}
    prev = json.loads(prev_path.read_text())
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_days * 86400
    by_id = {g["id"]: g for g in products}
    carried = Counter()
    for g in prev.get("products", []):
        if is_excluded_product(g):
            continue
        eff_kind = _effective_kind(g)
        keep = []
        for o in g.get("offers", []):
            if o.get("source") not in failed or not o.get("fetched_at"):
                continue
            if datetime.fromisoformat(o["fetched_at"]).timestamp() < cutoff:
                continue
            if is_excluded_offer(o, eff_kind):
                continue
            keep.append(o)
        if not keep:
            continue
        carried.update(o["source"] for o in keep)
        if g["id"] in by_id:
            cur = by_id[g["id"]]
            cur["offers"].extend(keep)
            # Carried eur_per_g was priced from last run's composition; keep it with the offers.
            if not cur["comp"] and any(o.get("eur_per_g") for o in keep):
                cur["comp"] = g.get("comp")
        else:
            g = dict(g, kind=eff_kind, offers=keep)
            products.append(g)
            by_id[g["id"]] = g
    for g in products:
        priced = [x["eur_per_g"] for x in g["offers"] if x.get("eur_per_g")]
        g["best_eur_per_g"] = min(priced) if priced else None
    return carried


def main():
    rules = load_overrides().get("rules", [])
    raws = []
    for p in sorted(RAW.glob("*.jsonl")):
        raws += [json.loads(line) for line in p.open()]
    offers = [o for o in (offer_record(r, rules) for r in raws) if o]
    groups = defaultdict(list)
    for o in offers:
        groups[product_key(o)].append(o)

    by_brand, brand_names = ifos_index(ROOT / "data" / "ifos.json")
    products, stats = [], Counter()
    for key, offs in groups.items():
        comps = [o["comp"] for o in offs if o["comp"]]
        comps.sort(key=lambda c: -CONF_RANK.get(c.get("confidence"), 0))
        comp = comps[0] if comps else None
        names = Counter(o["base_name"] for o in offs)
        name = min(names, key=lambda n: (-names[n], len(n)))
        packs = [o["pack"] for o in offs if o["pack"]]
        pack = Counter(json.dumps(p, sort_keys=True) for p in packs).most_common(1)
        pack = json.loads(pack[0][0]) if pack else None
        kinds = Counter(o["kind"] for o in offs)
        g = {
            "id": key, "name": name, "brand": next((o["brand"] for o in offs if o["brand"]), None),
            "gtin": next((o["gtin"] for o in offs if o["gtin"]), None),
            "kind": kinds.most_common(1)[0][0],
            "form": next((o["form"] for o in offs if o["form"]), None),
            "certs": sorted({c for o in offs for c in o["certs"]}),
            "totox_claim": next((o["totox_claim"] for o in offs if o["totox_claim"]), None),
            "comp": comp, "offers": offs, "pack": pack,
            "image": next((o["image"] for o in offs if o["image"]), None),
        }
        products.append(g)
    stats["propagated"] = propagate(products)
    final = []
    for g in products:
        offs = g["offers"]
        comp = g["comp"]
        pack = g["pack"]
        g["ifos"] = match_ifos(g, by_brand, brand_names)
        out_offers = []
        for o in offs:
            pk = o["pack"] or pack
            row = {
                "shop": o["shop"], "source": o["source"], "country": o["country"], "url": o["url"],
                "name": o["name"], "price": o["price"], "available": o["available"],
                "count": pk["count"] if pk else None, "unit": pk["unit"] if pk else None,
                "fetched_at": o["fetched_at"],
            }
            ok = (comp and pk and o["price"] and pk["unit"] == comp["unit"]
                  and comp["confidence"] in ("high", "medium", "override"))
            if ok:
                grams = pk["count"] * comp["total"] / 1000
                row["eur_per_g"] = round(o["price"] / grams, 4) if grams else None
                floor = 0.03 if comp["confidence"] == "override" else 0.12
                if not row["eur_per_g"] or not floor <= row["eur_per_g"] <= 15:
                    # Far below every reviewed product: almost always a misread dose; hide it.
                    row["suspect_eur_per_g"] = row["eur_per_g"]
                    row["eur_per_g"] = None
                    stats["implausible_eur_per_g"] += 1
            out_offers.append(row)
        g["offers"] = out_offers
        priced = [x["eur_per_g"] for x in out_offers if x.get("eur_per_g")]
        g["best_eur_per_g"] = min(priced) if priced else None
        stats["products"] += 1
        stats["with_comp"] += bool(comp)
        stats["comparable"] += bool(priced)
        stats["ifos"] += bool(g["ifos"])
        final.append(g)
    products = final

    for g in products:
        g.pop("pack", None)
    merged = {}
    for name in ("report.json", "report-browser.json"):
        rp = ROOT / "runs" / name
        if rp.exists():
            for src in json.loads(rp.read_text()).get("sources", []):
                # A source retried in Chromium appears twice: keep the attempt with more offers.
                if src["id"] not in merged or src["offers"] >= merged[src["id"]]["offers"]:
                    merged[src["id"]] = src
    report = {"sources": list(merged.values())}
    carried = carry_over(products, report)
    prune_conflicting_ifos(products)
    stats["ifos"] = sum(bool(g.get("ifos")) for g in products)
    products.sort(key=lambda g: (g["best_eur_per_g"] is None, g["best_eur_per_g"] or 0))
    per_source = Counter(o["source"] for o in offers)
    comparable_source = Counter(x["source"] for g in products for x in g["offers"] if x.get("eur_per_g"))
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stats": dict(stats, offers=len(offers)),
        "sources": [
            {"id": s["id"], "status": s["status"], "offers": per_source.get(s["id"], 0),
             "comparable": comparable_source.get(s["id"], 0), "carried": carried.get(s["id"], 0)}
            for s in report.get("sources", [])
        ],
        "products": products,
    }
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "report.json").write_text(json.dumps(report, indent=1))
    (ROOT / "data" / "latest.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    out["stats"]["site_products"] = export_site(out)
    print(json.dumps(out["stats"]))
    return 0



PACK_WORDS = re.compile(
    r"[\s,\-–]*(?:\(|\b)(?:pack\s+(?:de\s+)?)?(?:\d+\s*[x×]\s*)?\d+(?:\s*\+\s*\d+)?\s*"
    r"(?:c[áa]psulas?(?:\s+blandas)?|capsules?|caps|g[ée]lules?|perlas?|p[ée]rolas?|softgels?|"
    r"comprimidos?|comprim[ée]s?|gominolas?|gummies|ml|uds?|unidades)\b\.?\)?(?:\s+(?:offertes?|gratis))?",
    re.I,
)


def strip_pack(name):
    out = PACK_WORDS.sub("", name or "").strip(" -–,")
    return out or name


BRAND_ALIASES = {"essential": "hsn", "vitaminalia": "hsn", "gh": "gema", "zentrum": "ynsadiet",
                 "arkogelules": "arkopharma", "mollers": "moller", "moller-s": "moller", "now": "now",
                 "nature": "naturessential", "natural": "naturalhealth"}


def brand_key(g):
    b = g.get("brand") or ""
    if not b or b.lower() in ("default", "generic"):
        b = g["name"].split()[0] if g["name"] else ""
    k = slug(b).replace("-s-", "s-").split("-")[0]
    return BRAND_ALIASES.get(k, k)


def family_key(g):
    c = g["comp"]
    return (brand_key(g), g["kind"], c["unit"], round(c["total"] / 5) * 5,
            round((c["epa"] or 0) / 10) * 10)


def export_site(out):
    """Slim, comparable-only copy for the static site, one row per product family."""
    rows = []
    for g in out["products"]:
        if is_excluded_product(g):
            continue
        eff_kind = _effective_kind(g)
        offers = [o for o in g["offers"] if o.get("eur_per_g") and not is_excluded_offer(o, eff_kind)]
        if not offers:
            continue
        if not g["comp"]:
            print(f"warning: {g['id']} has priced offers but no composition; left off the site",
                  file=sys.stderr)
            continue
        rows.append((dict(g, kind=eff_kind) if eff_kind != g.get("kind") else g, offers))
    # Merge SKUs of the same product sold in other pack sizes or under other listing names.
    families = defaultdict(list)
    for g, offers in rows:
        families[family_key(g)].append((g, offers))
    merged = []
    for fam in families.values():
        clusters = []
        for g, offers in fam:
            gt = tokens(g["name"])
            for cl in clusters:
                ct = cl["tokens"]
                if len(gt & ct) / max(1, min(len(gt), len(ct))) >= 0.5:
                    cl["items"].append((g, offers))
                    cl["tokens"] |= gt
                    break
            else:
                clusters.append({"tokens": set(gt), "items": [(g, offers)]})
        merged += [cl["items"] for cl in clusters]
    site_rows = []
    for items in merged:
        items.sort(key=lambda it: min(o["eur_per_g"] for o in it[1]))
        lead = items[0][0]
        rank = {"override": 0, "high": 1, "medium": 2}
        best_comp = min((it[0] for it in items), key=lambda g: rank.get(g["comp"]["confidence"], 3))
        c = best_comp["comp"]
        ifos = next((it[0]["ifos"] for it in items if it[0]["ifos"]), None)
        offers = []
        for g, offs in items:
            for o in offs:
                offers.append({k: o[k] for k in ("shop", "country", "url", "price", "count", "unit",
                                                  "eur_per_g", "available", "fetched_at")})
        offers.sort(key=lambda o: o["eur_per_g"])
        names = Counter(strip_pack(it[0]["name"]) for it in items)
        site_rows.append({
            "id": lead["id"], "name": min(names, key=lambda n: (len(n) > 70, -names[n], len(n))),
            "brand": next((it[0]["brand"] for it in items if it[0]["brand"]), None),
            "kind": lead["kind"], "form": next((it[0]["form"] for it in items if it[0]["form"]), None),
            "certs": sorted({x for it in items for x in it[0]["certs"]}),
            "gtin": lead["gtin"],
            "epa": c["epa"], "dha": c["dha"], "total": c["total"], "unit": c["unit"],
            "conf": c["confidence"], "method": c["method"], "snippet": (c.get("snippet") or "")[:260],
            "dose": c.get("daily_dose"),
            "totox_claim": next((it[0]["totox_claim"] for it in items if it[0]["totox_claim"]), None),
            "ifos": ifos, "offers": offers[:40],
        })
    site_rows.sort(key=lambda r: r["offers"][0]["eur_per_g"])
    site = {
        "generated_at": out["generated_at"],
        "stats": out["stats"],
        "shops": sorted({(o["shop"], o["country"]) for r in site_rows for o in r["offers"]}),
        "products": site_rows,
    }
    (ROOT / "site").mkdir(exist_ok=True)
    (ROOT / "site" / "data.json").write_text(json.dumps(site, ensure_ascii=False, separators=(",", ":")))
    return len(site_rows)

if __name__ == "__main__":
    sys.exit(main())
