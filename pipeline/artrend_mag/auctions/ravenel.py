"""Ravenel (ravenel.com, Taipei / Hong Kong): past sales from the "歷屆目錄" pages + the site's own lot JSON.

Discovery: /cata/hisCata/<categoryUid> (public HTML; one request per category: 藝術品, 藏酒, 書畫及古文物, 手袋及精品)
embeds `var transactionList = [{auctionName, auctionUidStr, themeName, transactionUrl: '/file/transaction/<id>/zh-TW/
YYYYMMDDtw'}, ...]` -- one entry per sale whose result list is published, so every entry is a sale that has ended; the
sale day is the YYYYMMDD in transactionUrl.
Lots: GET /rest/auc/lots/<auctionUid>?pageIndex=&pageSize=&language=zh-TW&orderBy=lotNumberASC (the JSON the public sale
page's Vue list calls without login; `orderBy` and the other query keys must be present or the server answers 500).
Per lot: sn (lot number), name, artistList[].name, material, estimateCurrencyValue / finalCurrencyValue (TWD, HKD, USD,
CNY; each already converted by Ravenel, we keep only the sale's own currency: HKD for sales named 香港, TWD otherwise --
the native currency is the one with round values).

Price basis: premium. Ravenel's glossary (https://www.ravenel.com/BS/glossary) defines 成交價 as "指拍賣會上拍賣官落槌售
予某一買受人的價格，加上羅芙奧公司所收取服務費用之總額" (hammer plus the buyer's service fee) and 落槌價 separately; the
site only publishes the 成交價. Buyer fee schedule: https://www.ravenel.com/BS/howBuy.
Status: a lot with a positive final price is sold; no final price (empty / 0) -> unsold. The site does not distinguish
withdrawn lots from passed ones, so withdrawn lots appear as unsold.
Known gaps: location is derived from the sale name (香港 -> Hong Kong, else Taipei); sale time is not read; lots without
an estimate ("估價待詢") have est_low/est_high None.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from . import lot

HOUSE = "Ravenel"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.ravenel.com"
CATEGORIES = ("882f4163-b8e5-458a-9e35-662911d540b8",  # 藝術品
              "b929984f-21fb-4d23-b190-bc02adbd5136",  # 書畫及古文物
              "7df4db07-4041-49b5-b9ea-08d6b80977fc",  # 藏酒
              "5b7d1c1d-b31a-4a63-a2ac-43f72a21f604")  # 手袋及精品
PAGE = 500


def _u(s: str) -> str:
    """Decode the \\uXXXX escapes of the inline JS literals."""
    return re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)


def parse_sales(html: str) -> list:
    """[(sale_uid, name, theme, date)] from a hisCata page's transactionList."""
    i = html.find("var transactionList")
    if i < 0:
        return []
    j = html.find("];", i)
    out = []
    for e in re.split(r"\},\{'auction'", html[i:j]):
        g = lambda k: (re.search(r"'%s':'(.*?)'" % k, e) or [None, None])[1]
        uid, url = g("auctionUidStr"), g("transactionUrl") or ""
        m = re.search(r"/(\d{8})tw$", url)
        if not (uid and m):
            continue
        try:
            d = dt.datetime.strptime(m.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        out.append((uid, _u(g("auctionName") or ""), _u(g("themeName") or ""), d))
    return out


def _range(v):
    m = re.match(r"^\s*([\d.]+)\s*-\s*([\d.]+)\s*$", v or "")
    return (float(m.group(1)), float(m.group(2))) if m else (None, None)


def _cur(item: dict, key: str, code: str):
    for c in item.get(key) or []:
        if c.get("displayName") == code:
            return c.get("value")
    return None


def parse_lot(item: dict, *, sale_id: str, sale_name: str, sale_date: str, location: str, currency: str,
              sold_n: int, offered_n: int) -> dict:
    lo, hi = _range(_cur(item, "estimateCurrencyValue", currency))
    raw = _cur(item, "finalCurrencyValue", currency)
    try:
        final = float(raw) if raw not in (None, "") else 0.0
    except ValueError:
        final = 0.0
    sold = final > 0
    artists = [a.get("name") for a in item.get("artistList") or [] if a.get("name")]
    return lot(
        house=HOUSE, sale_id=sale_id, sale_name=sale_name, location=location, sale_date=sale_date,
        lot_number=str(item.get("sn") or ""), artist=" / ".join(artists) or None, title=item.get("name") or None,
        medium=item.get("material") or None, est_low=lo, est_high=hi, currency=currency,
        price=final if sold else None, price_basis="premium", status="sold" if sold else "unsold",
        url="%s/cata/lotsIn/%s" % (BASE, item.get("uidStr") or item.get("uid")),
        sale_sold_n=sold_n, sale_offered_n=offered_n)


def _is_sold(item: dict, currency: str) -> bool:
    try:
        return float(_cur(item, "finalCurrencyValue", currency) or 0) > 0
    except ValueError:
        return False


def _lots(f, uid: str) -> list:
    items, idx, total = [], 0, None
    while total is None or len(items) < total:
        d = f.get("%s/rest/auc/lots/%s" % (BASE, uid), accept="application/json",
                  params={"fuzzyKeyword": "", "artistName": "", "orderBy": "lotNumberASC", "auctionYear": "",
                          "pageIndex": idx, "pageSize": PAGE, "language": "zh-TW"}).json()
        total = int(d.get("total") or 0)
        if not d.get("data"):
            break
        items.extend(d["data"])
        idx += 1
    return items


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = {}
    for cat in CATEGORIES:
        for uid, name, theme, d in parse_sales(f.get("%s/cata/hisCata/%s" % (BASE, cat)).text):
            if since <= d <= until and uid not in skip:
                sales[uid] = (d, name, theme)
    for uid, (d, name, theme) in sorted(sales.items(), key=lambda kv: kv[1][0]):
        hk = "香港" in name
        currency, location = ("HKD", "Hong Kong") if hk else ("TWD", "Taipei")
        items = _lots(f, uid)
        sold_n = sum(1 for it in items if _is_sold(it, currency))
        sale_name = "%s %s" % (name, theme) if theme else name
        for it in items:
            yield parse_lot(it, sale_id=uid, sale_name=sale_name, sale_date=d.isoformat(), location=location,
                            currency=currency, sold_n=sold_n, offered_n=len(items))
