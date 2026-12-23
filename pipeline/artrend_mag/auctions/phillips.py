"""Phillips (phillips.com): past-sale list embedded in /auctions/past + Remix `.data` lot loader per sale."""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Iterator

from . import lot

HOUSE = "Phillips"
BASE = "https://www.phillips.com"
MARKER = "PhillipsReact.PastAuctions,"
ROUTE_PREFIX = "routes/($lang).(auctions).auction.($seoName).$auctionCode"
STATUS = {"sold": "sold", "boughtin": "unsold", "returntoowner": "withdrawn", "withdrawn": "withdrawn"}


def devalue_load(raw: str):
    """Decode Remix single-fetch turbo-stream/devalue flat array format."""
    arr = json.loads(raw)
    memo: dict = {}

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
            out: list = []
            memo[i] = out
            for e in v:
                out.append(hy(e))
            return out
        res: dict = {}
        memo[i] = res
        for k, val in v.items():
            key = hy(int(k[1:])) if k.startswith("_") and k[1:].lstrip("-").isdigit() else k
            res[key] = hy(val)
        return res

    return hy(0)


def _num(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _end_date(s: dict):
    d = (s.get("endDateTimeOffset") or s.get("startDateTimeOffset") or "")[:10]
    try:
        return dt.date.fromisoformat(d)
    except ValueError:
        return None


def _sales(f) -> list:
    html = f.get(BASE + "/auctions/past").text
    i = html.find(MARKER)
    if i < 0:
        return []
    obj, _ = json.JSONDecoder().raw_decode(html[i + len(MARKER):].lstrip())
    return obj.get("data") or []


def _auction(f, no: str) -> dict:
    decoded = devalue_load(f.get("%s/auction/%s.data" % (BASE, no), accept="*/*").text)
    for k, v in (decoded or {}).items():
        if isinstance(k, str) and k.startswith(ROUTE_PREFIX):
            return ((v or {}).get("data") or {}).get("auction") or {}
    return {}


def _auction_day(auc: dict):
    d = (auc.get("auctionEndDateTime") or auc.get("auctionStartDateTime") or "")[:10]
    try:
        return dt.date.fromisoformat(d)
    except ValueError:
        return None


def _recent_codes(f) -> list:
    """Sale codes on the current-auctions and calendar pages: a sale that ended this week is not on /auctions/past yet
    (the New York evening sale of 17 Nov was missing for days)."""
    codes = []
    for path in ("/auctions", "/calendar"):
        try:
            html = f.get(BASE + path).text
        except Exception:  # one page down still leaves the other and the past list
            continue
        for c in re.findall(r"/auction/([A-Z]{2}\d{6})", html):
            if c not in codes:
                codes.append(c)
    return codes


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales, listed = [], set()
    for s in _sales(f):
        d = _end_date(s)
        if s.get("saleNumber"):
            listed.add(s["saleNumber"])
        if s.get("saleNumber") and d and since <= d <= until:
            sales.append((d, s, None))
    # sales already over but not yet listed as past: found on the current pages and through each sale's related sales
    queue, seen = _recent_codes(f), set(listed) | set(skip)
    while queue:
        no = queue.pop(0)
        if no in seen:
            continue
        seen.add(no)
        try:
            auc = _auction(f, no)
        except Exception:
            continue
        for r in auc.get("relatedAuctions") or []:
            m = re.search(r"/auction/([A-Z]{2}\d{6})", (r or {}).get("auctionUrl") or "")
            if m and m.group(1) not in seen:
                queue.append(m.group(1))
        d = _auction_day(auc)
        if auc.get("auctionStatus") == "PAST" and d and since <= d <= until:
            sales.append((d, {"saleNumber": no, "auctionTitle": auc.get("auctionName"),
                              "locationName": auc.get("auctionLocation"), "currencyCode": auc.get("auctionCurrency")}, auc))
    sales.sort(key=lambda x: x[0])
    for d, s, auc in sales:
        no = s["saleNumber"]
        if no in skip:
            continue
        if auc is None:
            auc = _auction(f, no)
        lots = auc.get("lots") or []
        if not lots:
            continue
        sale_name = s.get("auctionTitle") or auc.get("auctionName")
        location = s.get("locationName") or auc.get("auctionLocation")
        sale_date = d.isoformat()
        sold_n = sum(1 for l in lots if STATUS.get(str(l.get("lotStatus") or "").lower()) == "sold")
        for l in lots:
            est = (l.get("estimate") or {}).get("mainEstimate") or {}
            status = STATUS.get(str(l.get("lotStatus") or "").lower())
            if status is None:
                continue
            price, basis = None, "hammer"
            if status == "sold":
                h = _num(l.get("hammerPrice"))
                if h:
                    price = h
                else:
                    price = _num(l.get("soldPrice")) or _num(l.get("hammerPricePlusBP"))
                    basis = "premium"
            link = l.get("detailLink") or ""
            if link.startswith("/"):
                link = BASE + link
            yield lot(
                house=HOUSE, sale_id=no, sale_name=sale_name, location=location, sale_date=sale_date,
                lot_number=str(l.get("lotNumberFull") or l.get("lotNumber") or ""),
                artist=l.get("makerName") or None, title=l.get("description") or None,
                medium=l.get("medium") or None,
                est_low=_num(est.get("lowEstimate")), est_high=_num(est.get("highEstimate")),
                currency=est.get("currencyCode") or auc.get("currencyCode") or s.get("currencyCode"),
                price=price, price_basis=basis, status=status, url=link or "%s/auction/%s" % (BASE, no),
                sale_sold_n=sold_n, sale_offered_n=len(lots))
