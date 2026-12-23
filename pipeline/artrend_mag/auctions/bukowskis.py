"""Bukowskis (bukowskis.com, Stockholm/Helsinki): live-auction results from the public English catalogue pages.

Discovery: /en/auctions/live lists every live auction of the season ("Modern Art & Design", datetime range
2026-11-18/2026-11-19, links /en/auctions/<id>/lots). Sales whose last day falls in the window are fetched.
Lots: /en/auctions/<id>/lots/auction_day/<day-id>[/page/N] (100 lots per page, "N items" gives the page count). The
day headings of the filter sidebar ("Live auction Nov 18") give each lot's own sale day. Every lot card shows
catalogue number, artist, title, "Hammer price" with "<n> SEK" or "Unsold", and "Estimate a - b SEK".
Price basis: "hammer". The card caption literally reads "Hammer price" (the same label heads the /results tables).
Known gaps: online-only auctions (E.../F... ids, themed/timed sales) are not read -- their closed catalogues show no
result values; "Withdrawn" cards are mapped if the result value says so; no sale location per lot beyond "Stockholm"
(Helsinki sales, if any, cannot be told apart from the list page).
"""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Bukowskis"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.bukowskis.com"
LIVE = BASE + "/en/auctions/live"
PAGE_SIZE = 100
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def _amount(s):
    m = re.search(r"([\d ]+(?:[.,]\d+)?)\s*([A-Z]{3})\b", _clean(s))
    if not m:
        return None, None
    return float(m.group(1).replace(" ", "").replace(",", ".")), m.group(2)


def parse_live(page: str) -> list:
    """[{id, name, start, end}] for live auctions in the season list."""
    out = []
    for li in BeautifulSoup(page, "lxml").select("li.c-auctions"):
        a, t, n = li.find("a", href=re.compile(r"/auctions/[^/]+/lots")), li.find("time"), li.select_one(".c-auctions__name")
        if not (a and t and n and t.get("datetime")):
            continue
        parts = t["datetime"].split("/")
        try:
            start, end = dt.date.fromisoformat(parts[0]), dt.date.fromisoformat(parts[-1])
        except ValueError:
            continue
        out.append({"id": a["href"].split("/auctions/")[1].split("/")[0], "name": _clean(n.get_text()), "start": start, "end": end})
    return out


def parse_days(page: str, start: dt.date, end: dt.date) -> list:
    """[(day_id, date)] from the 'Live auction Nov 18' headings and their first department link."""
    out = []
    for h in BeautifulSoup(page, "lxml").select("li.c-filter-options__heading"):
        m = re.search(r"([A-Za-z]{3})[a-z]*\s+(\d{1,2})$", _clean(h.get_text()))
        a = h.find_next("a", href=re.compile(r"auction_day/(\d+)"))
        if not (m and a and m.group(1).lower() in MONTHS):
            continue
        mon = MONTHS.index(m.group(1).lower()) + 1
        for y in (start.year, end.year):
            try:
                d = dt.date(y, mon, int(m.group(2)))
            except ValueError:
                continue
            if start <= d <= end:
                day_id = re.search(r"auction_day/(\d+)", a["href"]).group(1)
                if day_id not in [x[0] for x in out]:
                    out.append((day_id, d))
                break
    return out


def parse_lots(page: str) -> tuple:
    """(lots, total_items) of one catalogue page."""
    s = BeautifulSoup(page, "lxml")
    m = re.search(r"([\d ]+)\s+items", _clean(s.get_text(" ")))
    total = int(m.group(1).replace(" ", "")) if m else None
    rows = []
    for x in s.select("div.c-lot-index-lot"):
        def t(cls):
            e = x.select_one(".c-lot-index-lot__" + cls)
            return _clean(e.get_text(" ")) if e else None
        a = x.find("a", href=True)
        res = t("result-value") or ""
        low = high = None
        cur = None
        est = t("estimate-value")
        if est:
            em = re.match(r"([\d ]+)\s*-\s*([\d ]+)\s*([A-Z]{3})", est)
            if em:
                low, high, cur = float(em.group(1).replace(" ", "")), float(em.group(2).replace(" ", "")), em.group(3)
            else:
                v, cur = _amount(est)
                low = high = v
        price, pcur = _amount(res)
        if price is not None:
            status = "sold"
        elif re.search(r"withdrawn|indragen|vedetty pois", res, re.I):
            status = "withdrawn"
        elif re.search(r"unsold|obj", res, re.I):
            status = "unsold"
        else:
            status = None
        rows.append({"lot": t("catalogue-number"), "artist": t("artist"), "title": t("title"), "est_low": low, "est_high": high,
                     "currency": pcur or cur, "price": price, "status": status, "caption": t("result-caption"),
                     "url": BASE + a["href"] if a else None})
    return rows, total


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    for sale in parse_live(f.get(LIVE, accept="text/html").text):
        if not (since <= sale["end"] <= until) or sale["id"] in skip:
            continue
        first_url = "%s/en/auctions/%s/lots" % (BASE, sale["id"])
        first = f.get(first_url, accept="text/html").text
        days = parse_days(first, sale["start"], sale["end"]) or [(None, sale["end"])]
        rows = []
        for day_id, day in days:
            base = first_url if day_id is None else "%s/auction_day/%s" % (first_url, day_id)
            page_no, total = 1, None
            while True:
                if day_id is None and page_no == 1:
                    html = first
                else:
                    html = f.get(base if page_no == 1 else "%s/page/%d" % (base, page_no), accept="text/html").text
                got, n = parse_lots(html)
                total = n if total is None else total
                rows.extend((day, r) for r in got if r["status"])
                if not got or not total or page_no >= math.ceil(total / PAGE_SIZE):
                    break
                page_no += 1
        sold_n = sum(1 for _, r in rows if r["status"] == "sold")
        for day, r in rows:
            yield lot(
                house=HOUSE, sale_id=sale["id"], sale_name=sale["name"], location="Stockholm", sale_date=day.isoformat(),
                lot_number=r["lot"], artist=r["artist"], title=r["title"], medium=None,
                est_low=r["est_low"], est_high=r["est_high"], currency=r["currency"] or "SEK",
                price=r["price"] if r["status"] == "sold" else None, price_basis="hammer", status=r["status"],
                url=r["url"] or first_url, sale_sold_n=sold_n, sale_offered_n=len(rows))
