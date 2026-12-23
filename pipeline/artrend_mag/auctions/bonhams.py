"""Bonhams results via the public Next.js data endpoints (hammer prices, no login)."""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from typing import Iterator

from . import lot
from ..http import Blocked, FetchError

HOUSE = "Bonhams"
BASE = "https://www.bonhams.com"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
TAG = re.compile(r"<[^>]+>")
STATUS = {"SOLD": "sold", "BI": "unsold", "WD": "withdrawn"}
MAX_SALE_PAGES = 12
MAX_LOT_PAGES = 120


def _build_id(f) -> str | None:
    html = f.get(BASE + "/auctions/results/", accept="text/html").text
    m = re.search(r'"buildId":"([^"]+)"', html)
    return m.group(1) if m else None


def _months(since: dt.date, until: dt.date):
    y, m = since.year, since.month
    while (y, m) <= (until.year, until.month):
        yield "%s %d" % (MONTHS[m - 1], y)
        m += 1
        if m == 13:
            y, m = y + 1, 1


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", TAG.sub("", s or "")).strip()


def _styled(styled: str, fallback: str):
    artist = ""
    m = re.search(r'class="firstLine">(.*?)</div>', styled or "", re.S)
    if m:
        artist = _clean(m.group(1))
    others = re.findall(r'class="otherLine">(.*?)</div>', styled or "", re.S)
    title = " ".join(_clean(o) for o in others).strip() or _clean(fallback)
    return artist or None, title or None


def _num(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _sales(f, build_id: str, month: str) -> list:
    out, seen = [], set()
    for page in range(1, MAX_SALE_PAGES + 1):
        url = "%s/_next/data/%s/en/auctions/results.json?page=%d&monthsAndYears=%s" % (
            BASE, build_id, page, urllib.parse.quote(month))
        pp = (f.get(url, accept="application/json").json().get("pageProps") or {})
        flat = [a for pg in (pp.get("pagesOfAuctions") or []) for a in pg]
        new = [a for a in flat if a.get("id") not in seen]
        if not new:
            break
        for a in new:
            seen.add(a.get("id"))
        out.extend(new)
        if len(out) >= (pp.get("nbHits") or 0):
            break
    return out


def _sale_lots(f, build_id: str, auc: dict) -> Iterator[dict]:
    aid, slug = str(auc.get("id")), auc.get("slug") or ""
    sale_name = auc.get("auctionTitle") or ""
    country = (auc.get("country") or {}).get("name") or ""
    venue = auc.get("venue") or ""
    if isinstance(venue, dict):
        venue = venue.get("name") or venue.get("city") or ""
    location = ", ".join(x for x in (venue, country) if x) or None
    sale_date = (((auc.get("dates") or {}).get("end") or {}).get("datetime") or "")[:10]
    sale_cur = (auc.get("currency") or {}).get("iso_code")
    rows, total = [], None
    for page in range(1, MAX_LOT_PAGES + 1):
        url = "%s/_next/data/%s/en/auction/%s/%s.json?auctionId=%s&auctionName=%s&page=%d" % (
            BASE, build_id, aid, slug, aid, urllib.parse.quote(slug), page)
        ld = (f.get(url, accept="application/json").json().get("pageProps") or {}).get("lotData") or {}
        lots = ld.get("auctionLots") or []
        if total is None:
            total = ld.get("nbHits") or 0
        if not lots:
            break
        for l in lots:
            p = l.get("price") or {}
            artist, title = _styled(l.get("styledDescription") or "", l.get("title") or "")
            status = STATUS.get(l.get("status") or "")
            if status is None:
                continue
            no = (l.get("lotNo") or {}).get("full") or ""
            price = _num(p.get("hammerPrice")) if status == "sold" else None
            rows.append(lot(
                house=HOUSE, sale_id=aid, sale_name=sale_name, location=location,
                sale_date=((l.get("hammerTime") or {}).get("datetime") or "")[:10] or sale_date,
                lot_number=str(no), artist=artist, title=title,
                medium=(l.get("department") or {}).get("name") or None,
                est_low=_num(p.get("estimateLow")), est_high=_num(p.get("estimateHigh")),
                currency=(l.get("currency") or {}).get("iso_code") or sale_cur,
                price=price, price_basis="hammer", status=status,
                url="%s/auction/%s/lot/%s/%s/" % (BASE, aid, no, l.get("slug") or ""),
            ))
        if len(lots) < 48 or (total and page * 48 >= total):
            break
    sold = sum(1 for r in rows if r["status"] == "sold")
    for r in rows:
        r["sale_sold_n"], r["sale_offered_n"] = sold, total or len(rows)
        yield r


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    build_id = _build_id(f)
    if not build_id:
        return
    done = set()
    for month in _months(since, until):
        for auc in _sales(f, build_id, month):
            aid = auc.get("id")
            end = (((auc.get("dates") or {}).get("end") or {}).get("datetime") or "")[:10]
            if aid in done or str(aid) in skip or not end or not (since.isoformat() <= end <= until.isoformat()):
                continue
            done.add(aid)
            try:
                yield from _sale_lots(f, build_id, auc)
            except (Blocked, FetchError, json.JSONDecodeError):
                continue
