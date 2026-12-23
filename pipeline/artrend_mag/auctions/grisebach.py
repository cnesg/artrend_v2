"""Grisebach (grisebach.com, Berlin): results page + catalogue lot lists + object archive.

Discovery: https://www.grisebach.com/en/auctions/auction-results carries (a) a Livewire snapshot (`wire:snapshot`, JSON in
the HTML) whose `select_catalogs` lists the catalogues currently online with id, auction number (`external_id`), sale
`date` and title, and (b) an "Auctions year by year" list ("Auction 765, 11 October (Photography Online Only)", "Auctions
375-377, 4 & 5 June (Summer Auctions)") under year headers, each linked to a result PDF. A sale is in scope when its
(last) day lies in [since, until]. Sale ids are the auction numbers ("766", "765"; a group like 375-377 gives "375", "376",
"377" with the first day as sale_date).

Lots, catalogues still online: `/en/auctions/catalogues/catalogue-list?catalog=<id>&page=N` (48 lots per page, empty page
ends) shows every lot with lot number, artist, title, "Estimate: EUR a - b" and, when hammered, "Sold for: EUR n"; lots
without "Sold for" are "unsold" (status "withdrawn" cannot be told apart). The "R" superscript after a lot number is the
artist's-resale-right mark and is dropped.
Lots, sales no longer online (e.g. the 11 Oct photography sale): `/en/auctions/archive-collection?sortBy=auction_number&
sortDirection=desc&page=N` (50 rows per page, sold lots only: artist, auction no, lot no, title, "Sold for n EUR
(incl. premium)"), paged until the auction number drops below the wanted sales. These rows have no estimates and no unsold
lots (sale_offered_n None).

Price basis: "premium". Archive rows and lot pages label every price "Sold for 12,900 EUR (incl. premium)", the result PDFs
say "Alle Ergebnisse inkl. Aufgeld ohne Umsatzsteuer / Results incl. buyer's premium without VAT" and the results page
"Results including premium without VAT"; archive rows whose label lacks "incl. premium" are left without a price.
robots.txt asks for Crawl-delay 2 (the fetcher's 3 s interval already satisfies it).

Known gaps: the catalogue list also shows lots sold in the post-auction sale after the timed auction closed (766: 123 priced
rows vs 119 in the result PDF) - they cannot be told apart without the PDF; the archive misses a few lots (765: 50 rows vs 56
in the PDF); archived group sales (e.g. 375-377) carry the first day for every sale of the group; medium is never read
(it is only on the lot pages).
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import re
from typing import Iterator

from lxml import html as LH

from . import lot

HOUSE = "Grisebach"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.grisebach.com"
RESULTS = BASE + "/en/auctions/auction-results"
CATALOGUE_LIST = BASE + "/en/auctions/catalogues/catalogue-list"
ARCHIVE = BASE + "/en/auctions/archive-collection"
MAX_PAGES = 40
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _txt(el) -> str:
    return re.sub(r"\s+", " ", el.text_content().replace("\xa0", " ")).strip()


def _num(s):
    digits = re.sub(r"[^\d]", "", s or "")
    return float(digits) if digits else None


def parse_catalogues(page: str) -> list:
    """Catalogues online per the Livewire snapshot of the results page: [{id, sale_id, name, date}]."""
    out = []
    for m in re.finditer(r'wire:snapshot="([^"]*)"', page):
        snap = htmllib.unescape(m.group(1))
        if "select_catalogs" not in snap:
            continue
        try:
            data = json.loads(snap)
        except ValueError:
            continue

        def walk(o):
            if isinstance(o, dict):
                if "external_id" in o and "date" in o and "id" in o:
                    yield o
                for v in o.values():
                    yield from walk(v)
            elif isinstance(o, list):
                for v in o:
                    yield from walk(v)
        for c in walk(data):
            try:
                day = dt.date.fromisoformat(str(c["date"])[:10])
            except ValueError:
                continue
            out.append({"id": c["id"], "sale_id": str(c["external_id"]), "name": c.get("title"), "date": day})
    return out


def parse_year_list(page: str) -> list:
    """[{numbers, first, last, name}] from "Auctions year by year" (entries sit under their year button)."""
    doc = LH.fromstring(page)
    year, out = None, []
    for el in doc.iter("button", "a"):
        text = _txt(el)
        if el.tag == "button":
            if re.fullmatch(r"20\d\d|19\d\d", text):
                year = int(text)
            continue
        if year is None or "auktionsergebnisse" not in (el.get("href") or ""):
            continue
        m = re.match(r"Auctions? (\d+)(?:-(\d+))?, (\d+)(?:\s*(?:-|&)\s*(\d+))?\s+([A-Za-z]+)\s*(?:\((.*)\))?$", text)
        if not m or m.group(5)[:3].lower() not in MONTHS:
            continue
        mon = MONTHS[m.group(5)[:3].lower()]
        d1, d2 = int(m.group(3)), int(m.group(4) or m.group(3))
        out.append({"numbers": list(range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1)),
                    "first": dt.date(year, mon, d1), "last": dt.date(year, mon, d2), "name": (m.group(6) or "").strip() or text})
    return out


def parse_catalogue_lots(page: str) -> list:
    """Lots of one catalogue-list page: dicts lot_number, artist, title, est_low, est_high, price, url."""
    out = []
    for a in LH.fromstring(page).xpath("//a[@x-lot-url-with-params]"):
        ps = a.xpath(".//p")
        txt = [_txt(p) for p in ps]
        if "Lot" not in txt or len(txt) < 3:
            continue
        i = txt.index("Lot")
        # the paragraph's own text nodes ('2604'; the resale mark 'R' is a child element). Livewire puts a comment before
        # the number, so `.text` alone is only the whitespace ahead of it.
        number = re.sub(r"\s+", "", "".join(ps[i + 1].xpath("text()")))
        rest = txt[i + 2:]
        stop = rest.index("Estimate:") if "Estimate:" in rest else len(rest)
        head = rest[:stop]
        artist, title = (head[0], head[1]) if len(head) >= 2 else (None, head[0] if head else None)
        est = rest[stop + 1: rest.index("Sold for:") if "Sold for:" in rest else len(rest)] if stop < len(rest) else []
        price = _num(rest[rest.index("Sold for:") + 1]) if "Sold for:" in rest and rest.index("Sold for:") + 1 < len(rest) else None
        out.append({"lot_number": number, "artist": artist, "title": title,
                    "est_low": _num(est[0]) if est else None, "est_high": _num(est[1]) if len(est) > 1 else None,
                    "price": price, "url": (a.get("href") or "").split("?")[0]})
    return out


def parse_archive(page: str) -> list:
    """Sold lots of one archive page: dicts sale_no (int), lot_number, artist, title, price, url."""
    out = []
    for a in LH.fromstring(page).xpath('//a[contains(@href,"/en/object-archive/")]'):
        ps = [_txt(p) for p in a.xpath(".//p")]
        if len(ps) < 6 or not ps[1].isdigit():
            continue
        m = re.match(r"Sold for ([\d.,]+) (EUR) \(incl\. premium\)$", ps[-1])
        out.append({"sale_no": int(ps[1]), "lot_number": re.sub(r"\s+", "", ps[3]), "artist": ps[0] or None, "title": ps[4] or None,
                    "price": _num(m.group(1)) if m else None, "url": a.get("href")})
    return out


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    page = f.get(RESULTS).text
    online = {c["sale_id"]: c for c in parse_catalogues(page)}
    sales = [dict(c, kind="catalogue") for c in online.values() if since <= c["date"] <= until]
    for y in parse_year_list(page):
        if not (since <= y["last"] <= until):
            continue
        for n in y["numbers"]:
            if str(n) not in online:
                sales.append({"sale_id": str(n), "name": y["name"], "date": y["first"], "kind": "archive"})
    sales = [s for s in sales if s["sale_id"] not in skip]

    for s in sorted((s for s in sales if s["kind"] == "catalogue"), key=lambda s: s["date"]):
        rows = []
        for p in range(1, MAX_PAGES + 1):
            got = parse_catalogue_lots(f.get(CATALOGUE_LIST, params={"artist": "", "catalog": s["id"], "page": p}).text)
            if not got:
                break
            rows.extend(got)
        sold = sum(1 for r in rows if r["price"])
        if not sold:
            continue
        for r in rows:
            yield lot(house=HOUSE, sale_id=s["sale_id"], sale_name=s["name"], location="Berlin", sale_date=s["date"].isoformat(),
                      lot_number=r["lot_number"], artist=r["artist"], title=r["title"], est_low=r["est_low"], est_high=r["est_high"],
                      currency="EUR", price=r["price"], price_basis="premium", status="sold" if r["price"] else "unsold",
                      url=r["url"], sale_sold_n=sold, sale_offered_n=len(rows))

    wanted = {int(s["sale_id"]): s for s in sales if s["kind"] == "archive"}
    if not wanted:
        return
    found = {n: [] for n in wanted}
    for p in range(1, MAX_PAGES + 1):
        rows = parse_archive(f.get(ARCHIVE, params={"sortBy": "auction_number", "sortDirection": "desc", "page": p}).text)
        if not rows:
            break
        for r in rows:
            if r["sale_no"] in found:
                found[r["sale_no"]].append(r)
        if max(r["sale_no"] for r in rows) < min(wanted):
            break
    for n in sorted(wanted):
        s, rows = wanted[n], found[n]
        for r in rows:
            yield lot(house=HOUSE, sale_id=s["sale_id"], sale_name=s["name"], location="Berlin", sale_date=s["date"].isoformat(),
                      lot_number=r["lot_number"], artist=r["artist"], title=r["title"], currency="EUR", price=r["price"],
                      price_basis="premium", status="sold" if r["price"] else "unsold", url=r["url"],
                      sale_sold_n=len(rows), sale_offered_n=None)
