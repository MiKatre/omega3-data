"""IFOS / IKOS / IAOS registry (SGS Nutrasource): brands, products and the latest lot report.

Only brands that match a brand seen in collected offers are expanded, so a run stays small.
Writes data/ifos.json.
"""

import argparse
import copy
import html as htmllib
import io
import json
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from selectolax.parser import HTMLParser

from .http import Http

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://certifications.nutrasource.ca"
FILES = "https://andi.nutrasource.ca/files/"

LEGAL = re.compile(
    r"\b(inc|ltd|ltda|llc|gmbh|s\.?l\.?u?|s\.?a\.?(?:u|s|r\.?l)?|sas|sarl|b\.?v|co|corp|corporation|"
    r"company|limited|pty|pvt|ag|a\.?s|a/s|ab|oy|s\.?r\.?l|s\.?p\.?a|sp\.?\s*z\s*o\.?\s*o|kft|"
    r"laboratories|laboratorios|laboratoires|labs?|formulations|products|health|international|"
    r"group|nutrition|nutraceuticals?)\b\.?",
    re.I,
)
# Retail brand names that differ from the registry's company names.
ALIASES = {
    "essential series": "HSNS",
    "hsn": "HSNS",
    "ivb wellness": "VNBS",
    "ivb": "VNBS",
    "norsan": "SANO",
    "puro omega": "PURO",
    "gema herrerias": "GEMA",
    "gh": "GEMA",
    "gh gema herrerias": "GEMA",
    "enerzona": "ENRV",
    "nua": "NUAB",
}
# Generic single-word tokens that must not trigger bare or prefix matching across brands.
PREFIX_STOP = {
    "omega", "natural", "nature", "essential", "super", "ultra", "extra", "premium", "double",
    "triple", "golden", "pharma", "health", "nutri", "vitamin", "vitamins", "marine", "nordic",
    "total", "daily", "active", "global", "organic", "vegan", "krill", "algae", "pure", "clean",
    "smart", "green", "black", "white", "royal", "first", "prime", "micro", "macro", "multi",
    "laboratorio", "laboratoires", "laboratorios", "brand", "default", "generic",
}


def norm(s):
    s = re.sub(r"[™®]", "", s or "")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = LEGAL.sub(" ", s)
    s = re.sub(r"[^a-z0-9&+ ]", " ", s)
    s = LEGAL.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def all_brands(http):
    out, page = [], 1
    while page < 40:
        raw = http.get(f"{BASE}/umbraco/surface/NutrasourceContent/GetFilteredBrands?pageNumber={page}"
                       f"&pageSize=100&byName=", accept="application/json")
        lst = json.loads(raw).get("list") or []
        if not lst:
            break
        for b in lst:
            if b.get("HasIfos") or b.get("HasIkos") or b.get("HasIAOS"):
                out.append({"id": b["BrandId"], "name": b["Name"].strip(), "norm": norm(b["Name"]),
                            "ifos": bool(b.get("HasIfos")), "ikos": bool(b.get("HasIkos")),
                            "iaos": bool(b.get("HasIAOS"))})
        if len(lst) < 100:
            break
        page += 1
    return out


def _can_prefix(tok):
    if tok in PREFIX_STOP or re.fullmatch(r"[a-z]+ [a-z]", tok):
        return False
    return " " in tok or len(tok) >= 5


def brand_matches(n, bn):
    """Guarded symmetric token-prefix matching between normalized offer and registry brand names."""
    if not n or not bn or len(n) < 3 or len(bn) < 3:
        return False
    if n in PREFIX_STOP or bn in PREFIX_STOP:
        return False
    if n == bn:
        return True
    if _can_prefix(bn) and n.startswith(bn + " "):
        return True
    if _can_prefix(n) and bn.startswith(n + " "):
        return True
    return False


def match_brands(brands, offer_brands):
    by_id = {b["id"]: b for b in brands}
    hits = {}
    for raw in offer_brands:
        n = norm(raw)
        if not n:
            continue
        if n in ALIASES and ALIASES[n] in by_id:
            hits[ALIASES[n]] = by_id[ALIASES[n]]
            continue
        if len(n) < 3:
            continue
        for b in brands:
            bn = b.get("norm") or norm(b["name"])
            if brand_matches(n, bn):
                hits[b["id"]] = b
    return list(hits.values())


VALUE_PATTERNS = {
    "epa": r"^EPA\s+([\d.]+)\s+([\d.]+)",
    "dha": r"^DHA\s+([\d.]+)\s+([\d.]+)",
    "total_o3": r"^(?:Total\s+Omega-?3s?|Omega-?3\s+Total)\s+([\d.]+)\s+([\d.]+)",
    "totox": r"TOTOX\s*<=?\s*[\d.]+\s+([\d.]+)",
    "peroxide": r"Peroxide\s*<=?.*?meq/kg\s+([\d.]+)",
    "anisidine": r"Anisidine\s*<=?\s*[\d.]+\s+([\d.]+)",
    "acid_value": r"Acid\s+Value\s*<=?.*?KOH/g\s+([\d.]+)",
    "mercury": r"Mercury\s*<=?.*?ppm\s+(<?\s*[\d.]+)",
    "lead": r"Lead\s*<=?.*?ppm\s+(<?\s*[\d.]+)",
    "pcbs": r"^PCBs\s*<=?.*?ppb\s+(<?\s*[\d.]+)",
    "dioxins": r"Dioxins\s+and\s+Furans\s*<=?.*?ppt\s+(<?\s*[\d.]+)",
    "dl_pcbs": r"Dioxin-Like\s+PCBs\s*<=?.*?ppt\s+(<?\s*[\d.]+)",
}


def parse_report(pdf_bytes):
    import pypdf

    text = "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages)
    out = {}
    for k, pat in VALUE_PATTERNS.items():
        m = re.search(pat, text, re.M | re.I)
        if not m:
            continue
        if k in ("epa", "dha", "total_o3"):
            out[k] = {"label": float(m.group(1)), "measured": float(m.group(2))}
        else:
            out[k] = m.group(1).replace(" ", "")
    stars = re.search(r"(\d)\s*(?:out of 5|/\s*5)\s*stars?", text, re.I)
    if stars:
        out["stars"] = int(stars.group(1))
    return out


def _extract_product_fields(txt: str) -> dict | None:
    i = txt.find("Blog ")
    if i == -1:
        return None
    rest = txt[i + len("Blog "):]
    name, sep, rest = rest.partition(" Product Summary")
    if not sep:
        return None
    summary, sep, rest = rest.partition("Product Type: ")
    if not sep:
        return None
    ptype, sep, rest = rest.partition(" Recommended Daily Allowance: ")
    if not sep:
        return None
    end_positions = [pos for marker in (" Website", " Testing Results") if (pos := rest.find(marker)) != -1]
    if not end_positions:
        return None
    rda = rest[: min(end_positions)]
    return {
        "name": name.strip(),
        "summary": summary.strip()[:400],
        "type": ptype.strip(),
        "rda": rda.strip(),
    }


def product(http, pid, previous=None):
    raw_page = http.get(f"{BASE}/certified-products/product?id={pid}")
    tree = HTMLParser(raw_page)
    for node in tree.css("style, script"):
        node.decompose()
    body = tree.body or tree.root
    txt = re.sub(r"\s+", " ", htmllib.unescape(body.text(separator=" ") if body else "")).strip()
    rec = {"id": pid, "page": f"{BASE}/certified-products/product?id={pid}"}
    fields = _extract_product_fields(txt)
    if fields:
        rec.update(fields)
    else:
        h1 = tree.css_first("h1")
        rec["name"] = re.sub(r"\s+", " ", htmllib.unescape(h1.text(separator=" "))).strip() if h1 else None
    lots = [
        (val, htmllib.unescape(opt.text()))
        for opt in tree.css("option")
        if (val := opt.attributes.get("value")) and val.endswith(".pdf")
    ]
    rec["lots"] = len(lots)
    if lots:
        f, label = lots[0]
        rec["lot_label"] = label.strip()
        lm = re.search(r"Lot #:\s*([^()]+?)\s*(?:-\s*[^()]*)?\(([^)]+)\)", label)
        if lm:
            rec["lot"], rec["expiry"] = lm.group(1).strip(), lm.group(2).strip()
        rec["report_url"] = FILES + quote(f)
        if (
            previous
            and previous.get("report_url") == rec["report_url"]
            and previous.get("report")
            and not previous.get("report_error")
        ):
            rec["report"] = copy.deepcopy(previous["report"])
        else:
            try:
                rec["report"] = parse_report(http.get(rec["report_url"], binary=True))
            except Exception as e:
                rec["report_error"] = str(e)[:160]
    return rec


def brand_products(http, bid):
    page = http.get(f"{BASE}/certified-products/brand?id={bid}")
    return list(dict.fromkeys(re.findall(r"product\?id=(\w+)", page)))


def _add_name_candidates(names, text):
    words = re.findall(r"[\w'&+.-]+", text or "")
    for k in (1, 2, 3):
        if len(words) >= k:
            names.add(" ".join(words[:k]))


def offer_brands(max_age_days=7):
    names = set()
    for p in (ROOT / ".cache" / "raw").glob("*.jsonl"):
        for line in p.open():
            o = json.loads(line)
            for k in ("brand", "shop"):
                if o.get(k):
                    names.add(o[k])
            _add_name_candidates(names, o.get("product_name"))
    latest_path = ROOT / "data" / "latest.json"
    if latest_path.exists():
        cutoff = datetime.now(timezone.utc).timestamp() - max_age_days * 86400
        latest = json.loads(latest_path.read_text())
        for g in latest.get("products", []):
            recent = []
            for o in g.get("offers", []):
                fetched_at = o.get("fetched_at")
                if not fetched_at:
                    continue
                try:
                    dt = datetime.fromisoformat(fetched_at)
                except ValueError:
                    continue
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt.timestamp() >= cutoff:
                    recent.append(o)
            if not recent:
                continue
            if g.get("brand"):
                names.add(g["brand"])
            _add_name_candidates(names, g.get("name"))
            for o in recent:
                if o.get("shop"):
                    names.add(o["shop"])
                _add_name_candidates(names, o.get("name"))
    return names


def _with_program_flags(rec, brand):
    out = dict(rec)
    out["ifos"] = bool(brand.get("ifos"))
    out["ikos"] = bool(brand.get("ikos"))
    out["iaos"] = bool(brand.get("iaos"))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--brands", nargs="*", help="registry brand ids to expand (default: matched)")
    ap.add_argument("--refresh-reports", action="store_true", help="re-download and re-parse all PDF reports")
    args = ap.parse_args(argv)
    http = Http(delay=0.8)
    brands = all_brands(http)
    print(f"registry: {len(brands)} omega brands", flush=True)
    if not brands:
        print("registry returned 0 brands; preserving existing data/ifos.json", flush=True)
        return 1
    if args.brands:
        chosen = [b for b in brands if b["id"] in args.brands]
    else:
        chosen = match_brands(brands, offer_brands())
    print(f"expanding {len(chosen)}: {', '.join(b['name'] for b in chosen)}", flush=True)
    previous = {}
    previous_by_brand = defaultdict(list)
    out_path = ROOT / "data" / "ifos.json"
    if out_path.exists():
        prev_products = json.loads(out_path.read_text()).get("products", [])
        previous = {p["id"]: p for p in prev_products}
        for p in prev_products:
            if p.get("brand_id"):
                previous_by_brand[p["brand_id"]].append(p)
    products = []
    for b in chosen:
        try:
            pids = brand_products(http, b["id"])
        except Exception as e:
            print(f"{b['id']}: {e}", flush=True)
            for prev_rec in previous_by_brand.get(b["id"], []):
                products.append(_with_program_flags(prev_rec, b))
            continue
        if not pids and previous_by_brand.get(b["id"]):
            for prev_rec in previous_by_brand[b["id"]]:
                products.append(_with_program_flags(prev_rec, b))
            continue
        for pid in pids:
            try:
                prev_rec = None if args.refresh_reports else previous.get(pid)
                rec = product(http, pid, previous=prev_rec)
            except Exception as e:
                print(f"{pid}: {e}", flush=True)
                if pid in previous:
                    products.append(_with_program_flags(previous[pid], b))
                continue
            if rec.get("report_error") and not rec.get("report") and pid in previous and previous[pid].get("report"):
                rec["report"] = previous[pid]["report"]
            rec["brand_id"], rec["brand"] = b["id"], b["name"]
            rec = _with_program_flags(rec, b)
            products.append(rec)
            r = rec.get("report") or {}
            print(f"{pid} {rec.get('name')!s:40.40} lots={rec['lots']} totox={r.get('totox')}",
                  flush=True)
    out = {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "brands": [{k: b[k] for k in ("id", "name", "ifos", "ikos", "iaos")} for b in brands],
        "products": products,
    }
    out_path.parent.mkdir(exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"wrote {len(products)} IFOS products", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
