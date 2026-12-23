"""Ketterer Kunst (kettererkunst.de): public result lists per sale.

Discovery: the `anr` <select> of https://www.kettererkunst.de/result.php lists the latest sales as
"609 - Online Sale - 15.11.2026" (number, name, date). Sales whose date falls in [since, until] are harvested.

Lots: `result.php?shw=1&anr=N&sortieren=katnr&seite=P` (30 lots per page, until a page is empty). The list shows only
SOLD lots: artist, title, year and "Ergebnis: EUR n". The sale's city comes from `katalog.php?a=N` ("am 12.06.2026 in
München"); online sales have no city there (location None).

Price basis: "premium". The lot detail page labels the same figure "Ergebnis: € 374.100 (inklusive Aufgeld)"
(EN site: "Sold: € 374,100 (incl. surcharge)") on https://www.kettererkunst.de/result.php?...&anr=606 lot 1 ->
details-e.php?obnr=123000169&anummer=606.

Host: the German site kettererkunst.de is used. On the .com host every result.php URL answers 403 to the declared bot
(and to curl) while the same public pages are served by .de; nothing is bypassed, .de is simply the only host that serves
the lists.

Known gaps: unsold lots are not listed (sale_offered_n None, status always "sold"); estimates and media are only on the
per-lot detail pages (one request per lot) and are left None; the dropdown only holds the most recent ~5 sales, so a
window older than that is not discoverable.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Ketterer Kunst"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.kettererkunst.de"
DETAIL = "https://www.kettererkunst.com/details-e.php?obnr=%s&anummer=%s"
MAX_PAGES = 60


def _eur(s):
    """'1.419.000' -> 1419000.0 (German thousands dots)."""
    digits = re.sub(r"[^\d]", "", s or "")
    return float(digits) if digits else None


def parse_sales(html: str) -> list:
    """[(sale_no, name, date)] from the `anr` dropdown of result.php."""
    sel = BeautifulSoup(html, "lxml").find("select", attrs={"name": "anr"})
    out = []
    for o in (sel.find_all("option") if sel else []):
        m = re.match(r"\s*(\d+)\s+-\s+(.*?)\s+-\s+(\d{2})\.(\d{2})\.(\d{4})\s*$", o.get_text())
        if m:
            out.append((m.group(1), m.group(2), dt.date(int(m.group(5)), int(m.group(4)), int(m.group(3)))))
    return out


def parse_location(html: str):
    m = re.search(r"am\s+\d{2}\.\d{2}\.\d{4}\s+in\s+([^<|]+?)\s*(?:<|$)", html)
    return BeautifulSoup(m.group(1), "lxml").get_text().strip() if m else None


def parse_result_page(html: str) -> list:
    """Sold lots of one result-list page: dicts lot_number, artist, title, price, obnr."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for obj in soup.select("div.result_objekt"):
        inner = obj.select_one(".result_otxt > div")
        if inner is None:
            continue
        m = re.search(r"Lot\s+(\S+)", inner.get_text(" ", strip=True))
        if not m:
            continue
        artist = inner.find("span").get_text(strip=True) if inner.find("span") else None
        divs = inner.find_all("div", recursive=False)
        title = divs[0].get_text(" ", strip=True) if divs else None
        year = divs[2].get_text(strip=True) if len(divs) >= 3 else None
        if title and year:
            title = "%s, %s" % (title, year)
        price = None
        for b in inner.find_all("b"):
            if b.get_text(strip=True).rstrip(":") == "Ergebnis":
                price = _eur(b.parent.get_text(" ", strip=True).split(":", 1)[1])
        img = obj.find("img")
        om = re.search(r"/pic\d+/\d+/(\d+)\.jpg", img.get("src", "")) if img else None
        out.append({"lot_number": m.group(1), "artist": artist or None, "title": title or None, "price": price,
                    "obnr": om.group(1) if om else None})
    return out


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = [s for s in parse_sales(f.get(BASE + "/result.php").text) if since <= s[2] <= until]
    for no, name, day in sorted(sales, key=lambda s: s[2]):
        if no in skip:
            continue
        lots, seen = [], set()
        for page in range(1, MAX_PAGES + 1):
            rows = parse_result_page(f.get(BASE + "/result.php", params={
                "shw": 1, "anr": no, "sortieren": "katnr", "seite": page}).text)
            fresh = [r for r in rows if r["lot_number"] not in seen]
            if not fresh:
                break
            seen.update(r["lot_number"] for r in fresh)
            lots.extend(fresh)
        if not lots:
            continue
        location = parse_location(f.get(BASE + "/katalog.php", params={"a": no}).text)
        for r in lots:
            yield lot(
                # the sale dropdown names no city; Ketterer sells from Munich
                house=HOUSE, sale_id=no, sale_name=name, location=location or "Munich", sale_date=day.isoformat(),
                lot_number=r["lot_number"], artist=r["artist"], title=r["title"], currency="EUR",
                price=r["price"], price_basis="premium", status="sold",
                url=DETAIL % (r["obnr"], no) if r["obnr"] else "%s/result.php?shw=1&anr=%s" % (BASE, no),
                sale_sold_n=len(lots), sale_offered_n=None)
