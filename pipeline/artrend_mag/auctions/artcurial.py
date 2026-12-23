"""Artcurial results: lot URLs from the yearly sitemap, one sale page per sale for the date, one page per lot."""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Iterator

from . import lot
from ..http import Blocked, FetchError

HOUSE = "Artcurial"
BASE = "https://www.artcurial.com"
TAG = re.compile(r"<[^>]+>")
LOT_RE = re.compile(r"/sales/([^/]+)/lots/[^/]+$")


def _devalue(arr):
    memo = {}

    def hy(i):
        if isinstance(i, str):
            return i
        if i < 0:
            return None
        if i in memo:
            return memo[i]
        v = arr[i]
        if not isinstance(v, (dict, list)):
            memo[i] = v
            return v
        if isinstance(v, list):
            out = []
            memo[i] = out
            for e in v:
                out.append(hy(e))
            return out
        out = {}
        memo[i] = out
        for k, val in v.items():
            key = hy(int(k[1:])) if k.startswith("_") and k[1:].lstrip("-").isdigit() else k
            out[key] = hy(val)
        return out

    return hy(0)


def _nuxt(html: str):
    i = html.find("__NUXT_DATA__")
    if i < 0:
        return None
    j = html.find(">", i) + 1
    k = html.find("</script>", j)
    try:
        return _devalue(json.loads(html[j:k]))[1]["data"][1]
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", TAG.sub("", s or "")).strip()


def _num(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _sitemap_lots(f, years) -> dict:
    """{saleRef: [lot urls]} in sitemap order."""
    index = f.get(BASE + "/sitemap.xml").text
    known = set(re.findall(r"<loc>([^<]+)</loc>", index))
    sales: dict = {}
    for y in years:
        url = "%s/sitemap/sales-%d-en.xml" % (BASE, y)
        if known and url not in known:
            continue
        try:
            xml = f.get(url).text
        except (Blocked, FetchError):
            continue
        for loc in dict.fromkeys(re.findall(r"<loc>([^<]+)</loc>", xml)):
            m = LOT_RE.search(loc)
            if m and "/motorcars" not in loc:
                sales.setdefault(m.group(1), []).append(loc)
    return sales


def _sale_info(f, ref: str):
    """(sale dict, end date iso) from the sale page, or None."""
    data = _nuxt(f.get("%s/en/sales/%s" % (BASE, ref), accept="text/html").text)
    sale = (data or {}).get("sale")
    if not isinstance(sale, dict):
        return None
    vacs = sale.get("vacations") or []
    ends = [((v.get("validity") or {}).get("endDate") or "")[:10] for v in vacs]
    ends = [e for e in ends if e]
    return (sale, max(ends)) if ends else None


def _parse(html: str, url: str, sale: dict, ref: str):
    data = _nuxt(html)
    l = (((data or {}).get("lot") or {}).get("lot"))
    if not isinstance(l, dict):
        return None
    st = (l.get("status") or "").upper()
    if st == "SOLD":
        status = "sold"
    elif "WITHDRAW" in st:
        status = "withdrawn"
    elif st in ("UNSOLD", "PASSED", "NOT_SOLD", "NOTSOLD", "BOUGHT_IN", "UNSOLD_LOT"):
        status = "unsold"
    else:
        return None
    descs = l.get("descriptions") or {}
    desc = descs.get("ENGLISH") or descs.get("FRENCH") or next(iter(descs.values()), {}) or {}
    party = (l.get("artist") or {}).get("party") or {}
    title = _clean(desc.get("titleWithHtml") or "")
    sub = _clean(desc.get("subtitleWithHtml") or "")
    body = desc.get("descriptionWithHtml") or ""
    medium = _clean(body.split("</p>")[0]) if body else ""
    vacs = sale.get("vacations") or []
    city = ((vacs[0].get("address") or {}).get("city") if vacs else None) or None
    return lot(
        house=HOUSE, sale_id=ref, sale_name=sale.get("name"), location=city,
        sale_date=(l.get("adjudicationDate") or "")[:10] or None,
        lot_number="%s%s" % (l.get("index", ""), l.get("subIndex") or ""),
        artist=party.get("fullName") or None,
        title=(title + (" - " + sub if sub else "")) or None,
        medium=medium or None,
        est_low=_num(l.get("low")), est_high=_num(l.get("high")), currency=l.get("currency") or "EUR",
        price=_num(l.get("adjudicationPrice")) if status == "sold" else None,
        price_basis="hammer", status=status, url=url,
        sale_offered_n=sale.get("totalLots"),
    )


def harvest(f, since: dt.date, until: dt.date, max_lots: int = 3000, skip: frozenset = frozenset()) -> Iterator[dict]:
    """max_lots bounds lot-page requests (one per lot); sale pages cost one request each on top."""
    sales = _sitemap_lots(f, range(since.year, until.year + 1))
    budget = max_lots
    for ref, urls in sales.items():
        if budget <= 0:
            return
        if str(ref) in skip:
            continue
        try:
            info = _sale_info(f, ref)
        except (Blocked, FetchError):
            continue
        if not info or not (since.isoformat() <= info[1] <= until.isoformat()):
            continue
        sale = info[0]
        rows, complete = [], True
        for u in urls:
            if budget <= 0:
                complete = False
                break
            budget -= 1
            try:
                row = _parse(f.get(u, accept="text/html").text, u, sale, ref)
            except (Blocked, FetchError):
                complete = False
                continue
            if row:
                rows.append(row)
        sold = sum(1 for r in rows if r["status"] == "sold") if complete else None
        for r in rows:
            r["sale_sold_n"] = sold
            r["sale_date"] = r["sale_date"] or info[1]
            yield r
