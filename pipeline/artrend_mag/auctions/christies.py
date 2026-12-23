"""Christie's auction results (christies.com). Public, no login.

Sales: auctioncalendar/auctionresults JSON per month. Lots: the sale page server-renders
`window.chrComponents.lots = {...}` (capped at 84 lots per request; the lot-search API is bot-gated
and is NOT used). For larger sales the default order plus ?sortby=realisedprice_desc/asc are unioned
(~86% coverage of >84-lot sales; sales <=84 lots are complete). onlineonly.christies.com sales are
a separate platform without that blob and are skipped. price_realised includes buyer's premium.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Iterator

from ..http import Blocked, FetchError
from . import lot

HOUSE = "Christie's"
# christies.com times out requests whose UA reads "ARTREND-research-bot ... python-requests"; this one still names us as a bot.
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
CALENDAR = "https://www.christies.com/api/discoverywebsite/auctioncalendar/auctionresults"
SORTS = ("", "?sortby=realisedprice_desc", "?sortby=realisedprice_asc")
CURRENCIES = {"USD", "GBP", "EUR", "HKD", "CNY", "CHF", "JPY", "AUD", "SGD", "AED", "KRW"}
SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR"}
CITY_CURRENCY = (("hong kong", "HKD"), ("london", "GBP"), ("paris", "EUR"), ("new york", "USD"),
                 ("geneva", "CHF"), ("shanghai", "CNY"), ("amsterdam", "EUR"), ("milan", "EUR"),
                 ("dubai", "AED"), ("zurich", "CHF"))


def _date(s) -> dt.date | None:
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def _months(since: dt.date, until: dt.date) -> Iterator[tuple]:
    y, m = since.year, since.month
    while (y, m) <= (until.year, until.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _num(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _currency(*texts, location: str = "") -> str | None:
    for t in texts:
        if not t:
            continue
        m = re.search(r"\b([A-Z]{3})\b", t)
        if m and m.group(1) in CURRENCIES:
            return m.group(1)
        for sym, code in SYMBOLS.items():
            if sym in t:
                return code
    loc = (location or "").lower()
    for city, code in CITY_CURRENCY:
        if city in loc:
            return code
    return None


def _extract(html: str):
    i = html.find("window.chrComponents.lots")
    if i < 0:
        return None, None
    j = html.find("=", i) + 1
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[j:].lstrip())
    except ValueError:
        return None, None
    d = obj.get("data") or {}
    return d.get("lots") or [], d.get("total_hits_filtered")


def _sale_lots(f, url: str):
    merged, total = {}, None
    for sort in SORTS:
        try:
            r = f.get(url.rstrip("/") + "/" + sort if sort else url, accept="text/html")
        except FetchError:
            continue
        lots, tot = _extract(r.text)
        if lots is None:
            if not sort:
                return None, None
            continue
        if tot:
            total = tot
        for l in lots:
            merged[l.get("object_id") or "%s|%s" % (l.get("lot_id_txt"), l.get("title_secondary_txt"))] = l
        if not total or len(merged) >= total or total <= len(lots):
            break
    return list(merged.values()), total


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    seen = set()
    for y, m in _months(since, until):
        try:
            events = f.get(CALENDAR, params={"language": "en", "month": m, "year": y},
                           accept="application/json").json().get("events") or []
        except (FetchError, ValueError):
            continue
        for ev in events:
            eid = str(ev.get("event_id"))
            end = _date(ev.get("end_date")) or _date(ev.get("start_date"))
            url = ev.get("landing_url") or ""
            if eid in seen or eid in skip or end is None or not (since <= end <= until):
                continue
            seen.add(eid)
            if "onlineonly.christies.com" in url or "/auction/" not in url:
                continue  # separate platform, no lots blob
            try:
                lots, total = _sale_lots(f, url)
            except Blocked:
                raise
            if not lots:
                continue
            loc = ev.get("location_txt")
            sale_cur = _currency(ev.get("sale_total_value_txt"), location=loc or "")
            rows = []
            for l in lots:
                withdrawn = bool(l.get("lot_withdrawn"))
                realised = _num(l.get("price_realised"))
                if withdrawn:
                    status = "withdrawn"
                elif realised and realised > 0:
                    status = "sold"
                else:
                    status = "unsold"
                cur = _currency(l.get("price_realised_txt"), l.get("estimate_txt"), location="") or sale_cur
                lurl = l.get("url") or url
                if lurl.startswith("/"):
                    lurl = "https://www.christies.com" + lurl
                rows.append(lot(
                    house=HOUSE, sale_id=eid, sale_name=ev.get("title_txt"), location=l.get("location_txt") or loc,
                    sale_date=end.isoformat(), lot_number=str(l.get("lot_id_txt") or "").strip(),
                    artist=(l.get("title_primary_txt") or None), title=(l.get("title_secondary_txt") or None),
                    medium=None, est_low=_num(l.get("estimate_low")), est_high=_num(l.get("estimate_high")),
                    currency=cur, price=realised if status == "sold" else None, price_basis="premium",
                    status=status, url=lurl, sale_offered_n=total or len(lots)))
            sold_n = sum(1 for r in rows if r["status"] == "sold")
            for r in rows:
                r["sale_sold_n"] = sold_n  # of the lots retrieved (page cap may hide some)
                yield r
