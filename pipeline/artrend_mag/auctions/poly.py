"""Poly Auction (en.polypm.com.cn): public JSON AJAX endpoints; prices are hammer, CNY."""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from . import lot

HOUSE = "Poly Auction"
BASE = "https://en.polypm.com.cn"
PAGE = 50
MAX_LOT_PAGES = 80
# '贯休（832-912）瞪目罗汉' -> artist before a full/half-width parenthetical that holds the life dates
MAKER_RE = re.compile(r"^\s*([^\s（(]{1,20}?)\s*[（(][^）)]*\d[^）)]*[）)]")


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def _date(s):
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def _notices(f, since: dt.date) -> Iterator[dict]:
    page = 1
    while True:
        d = f.get(BASE + "/notice/list", params={"pageSize": PAGE, "isShow": "T", "pageNum": page},
                  accept="application/json").json()
        rows = d.get("rows") or []
        if not rows:
            return
        yield from rows
        ends = [_date(r.get("endTime")) for r in rows]
        if all(e and e < since for e in ends) or page * PAGE >= (d.get("total") or 0):
            return
        page += 1


def _artist(it: dict, title: str):
    a = (it.get("authorCh") or it.get("authorEn") or "").strip()
    if a:
        return a
    m = MAKER_RE.match(title or "")
    return m.group(1) if m else None


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = []
    for n in _notices(f, since):
        d = _date(n.get("endTime"))
        if str(n.get("status")) == "2" and d and since <= d <= until:
            sales.append((d, n))
    sales.sort(key=lambda x: x[0])
    for d, n in sales:
        nid = str(n.get("infoId"))
        if nid in skip:
            continue
        items, total, page = [], None, 1
        while True:
            r = f.get(BASE + "/item/list", params={"oldData": "false", "pageNum": page, "pageSize": PAGE,
                                                   "noticeId": nid}, accept="application/json").json()
            rows = r.get("rows") or []
            if total is None:
                total = r.get("total") or 0
            items.extend(rows)
            if not rows or len(items) >= total or len(rows) < PAGE or page >= MAX_LOT_PAGES:
                break
            page += 1
        if not items:
            continue
        sold_n = sum(1 for it in items if str(it.get("dealStatus")) == "2" and _num(it.get("dealPrice")))
        currency = n.get("currency") or "CNY"
        for it in items:
            title = (it.get("itemNamePpch") or it.get("itemNamePpen") or "").replace("\u2003", " ").strip()
            ds = str(it.get("dealStatus"))
            price = _num(it.get("dealPrice")) if ds == "2" else None
            if ds == "2" and price is None:
                continue
            yield lot(
                house=HOUSE, sale_id=nid, sale_name=n.get("noticeName"), location="CN", sale_date=d.isoformat(),
                lot_number=str(it.get("lotNo") if it.get("lotNo") is not None else ""),
                artist=_artist(it, title), title=title or None,
                medium=it.get("textureCh") or it.get("material") or None,
                est_low=_num(it.get("valLow")), est_high=_num(it.get("valHigh")),
                currency=currency, price=price, price_basis="hammer",
                status="sold" if ds == "2" else "unsold",
                url="%s/notice/detail?id=%s" % (BASE, nid), sale_sold_n=sold_n, sale_offered_n=len(items))
