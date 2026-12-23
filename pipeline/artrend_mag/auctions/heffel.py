"""Heffel Fine Art Auction House (heffel.com): live and online sale results with prices realized.

Discovery: /Links/Results_Choose_E.aspx lists every results page (Fall 2026, Spring 2026, October 2026, HBC Online
Auction n, ...). The names are mapped to a stable sale_id slug and pre-filtered by season/month so only plausible
pages are fetched; the fetched page's own "Sale date" is then checked against the window.
Lots: the results page (/Links/Results_E.aspx?Request=...) holds a table of SOLD lots only (lot, title/artist, price);
each session link on it opens the lot tiles (artist, title, medium, estimate, "Sold for"/"Final bid"/"Price"/BUY NOW),
whose "All" link shows the whole session on one page (2 requests per session). Lots in tiles but not in the sold table
are unsold.
Price basis: "premium". The results page states "Prices include Buyer's Premium." and "Overall ... sale total: $...
(including buyer's premium)"; live tiles say "Sold for: $x (including Buyer's Premium)". Online tiles show the hammer as
"Final bid" (e.g. 22,500 -> table 28,125); the table price is used, never the final bid.
Known gaps: withdrawn lots cannot be told from passed lots (both absent from the sold table -> "unsold"); a BUY NOW
"Price" on an unsold lot is an after-sale offer, not a result, and is ignored; sale location is only "Canada".
"""
from __future__ import annotations

import datetime as dt
import html
import re
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Heffel"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.heffel.com"
CHOOSE = BASE + "/Links/Results_Choose_E.aspx"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
SEASONS = {"spring": (3, 6), "fall": (9, 12), "winter": (1, 3), "summer": (6, 9)}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _money(s):
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


def _month_span(name: str):
    """(year, first_month, last_month) when the list label encodes a date, else None."""
    low = name.lower()
    m = re.match(r"(\w+)\s+(20\d\d)$", low)
    if not m:
        return None
    if m.group(1) in MONTHS:
        n = MONTHS.index(m.group(1)) + 1
        return int(m.group(2)), n, n
    if m.group(1) in SEASONS:
        return (int(m.group(2)),) + SEASONS[m.group(1)]
    return None


def parse_choose(page: str) -> list:
    """[(label, absolute results url)] in page order."""
    out = []
    for m in re.finditer(r'href="(/Links/Results_E\.aspx\?Request=[^"]+)"[^>]*>\s*([^<]*?)\s*<', page):
        out.append((html.unescape(m.group(2)), BASE + html.unescape(m.group(1))))
    return out


def _sale_day(text: str):
    m = re.search(r"([A-Z][a-z]+)\s+(\d{1,2})\s+(20\d\d)", text or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    return dt.date(int(m.group(3)), MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))


def parse_results(page: str, url: str) -> dict:
    """Sale header, sold table rows and session links of a results page."""
    s = BeautifulSoup(page, "lxml")

    def txt(i):
        e = s.find(id=i)
        return e.get_text(" ", strip=True) if e else None

    sold = {}
    for tr in s.select("tr.fixed_height_1"):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        no = tds[0].get_text(" ", strip=True).split(" ")[0]
        a = tds[1].find("a")
        artist = None
        if a is not None:
            i = a.find("i")
            artist = i.get_text(" ", strip=True) if i else None
            if i:
                i.extract()
            title = a.get_text(" ", strip=True) or None
            href = a.get("href")
        else:
            title, href = tds[1].get_text(" ", strip=True) or None, None
        sold[no] = {"title": title, "artist": artist, "price": _money(tds[2].get_text()),
                    "url": urljoin(url, html.unescape(href)) if href else None}
    sessions = []
    for a in s.select("div.auction-item a[href]"):
        u = urljoin(url, html.unescape(a["href"]))
        if u not in sessions:
            sessions.append(u)
    body = s.get_text(" ", strip=True)
    return {"name": txt("MainContent_lblSaleName"), "date": _sale_day(txt("MainContent_lblAuctionDate")),
            "sold": sold, "sessions": sessions, "premium_note": "Prices include Buyer's Premium" in body}


def all_link(page: str, url: str):
    for a in BeautifulSoup(page, "lxml").find_all("a", href=True):
        if a.get_text(strip=True) == "All" and "Lots_E" in a["href"]:
            return urljoin(url, html.unescape(a["href"]))
    return None


def parse_tiles(page: str, url: str) -> list:
    out = []
    for tile in BeautifulSoup(page, "lxml").select("div.tile-size"):
        info = tile.find_next_sibling("div", class_="tile-align-text")
        if info is None:
            continue
        divs = [d for d in info.find_all("div", recursive=False)]
        txts = [d.get_text(" ", strip=True) for d in divs]
        m = re.match(r"LOT\s+(\S+)", txts[0] if txts else "")
        if not m:
            continue
        head = info.find("div", class_="headings")
        artist = head.get_text(" ", strip=True) if head else None
        plain = [d.get_text(" ", strip=True) for d in divs[1:]
                 if d is not head and "headings" not in (d.get("class") or [])
                 and not re.search(r"Estimate:|Sold for|Final bid|Price:|Details|^False|^True", d.get_text(" ", strip=True))
                 and d.find("div") is None]
        plain = [p for p in plain if p]
        est = info.get_text(" ", strip=True)
        em = re.search(r"Estimate:\s*\$\s*([\d,]+)\s*-\s*\$\s*([\d,]+)\s*([A-Z]{3})?", est)
        sf = re.search(r"Sold for:\s*\$\s*([\d,]+(?:\.\d+)?)\s*\(including Buyer's Premium\)", est)
        a = tile.find("a", href=True)
        out.append({
            "lot": m.group(1), "artist": artist or None, "title": plain[0] if plain else None,
            "medium": plain[1] if len(plain) > 1 and " cm" not in plain[1] else None,
            "est_low": float(em.group(1).replace(",", "")) if em else None,
            "est_high": float(em.group(2).replace(",", "")) if em else None,
            "currency": (em.group(3) if em and em.group(3) else "CAD"),
            "sold_for": float(sf.group(1).replace(",", "")) if sf else None,
            "url": urljoin(url, html.unescape(a["href"])) if a else None})
    return out


def _plausible(label: str, since: dt.date, until: dt.date) -> bool:
    span = _month_span(label)
    if not span:
        return True
    y, a, b = span
    return (y, a) <= (until.year, until.month) and (y, b) >= (since.year, since.month)


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    undated_stop = False
    for label, url in parse_choose(f.get(CHOOSE, accept="text/html").text):
        sid = _slug(label)
        if sid in skip or not _plausible(label, since, until):
            continue
        if _month_span(label) is None:
            if undated_stop:
                continue  # numbered online auctions are listed newest first; one old page ends the scan
        res = parse_results(f.get(url, accept="text/html").text, url)
        day = res["date"]
        if day is None:
            continue
        if _month_span(label) is None and day < since:
            undated_stop = True
        if not (since <= day <= until):
            continue
        tiles, seen = [], set()
        for sess in res["sessions"]:
            first = f.get(sess, accept="text/html").text
            link = all_link(first, sess)
            page, purl = (f.get(link, accept="text/html").text, link) if link else (first, sess)
            for t in parse_tiles(page, purl):
                if t["lot"] not in seen:
                    seen.add(t["lot"])
                    tiles.append(t)
        sold = res["sold"]
        by_lot = {t["lot"]: t for t in tiles}
        order = [t["lot"] for t in tiles] + [n for n in sold if n not in by_lot]
        for no in order:
            t, row = by_lot.get(no, {}), sold.get(no)
            price = (row or {}).get("price") or (t.get("sold_for") if t else None)
            status = "sold" if price else "unsold"
            yield lot(
                house=HOUSE, sale_id=sid, sale_name=res["name"] or label, location="Canada", sale_date=day.isoformat(),
                lot_number=no, artist=t.get("artist") or (row or {}).get("artist"),
                title=t.get("title") or (row or {}).get("title"), medium=t.get("medium"),
                est_low=t.get("est_low"), est_high=t.get("est_high"), currency=t.get("currency") or "CAD",
                price=price if status == "sold" else None, price_basis="premium", status=status,
                url=t.get("url") or (row or {}).get("url") or url,
                sale_sold_n=len(sold), sale_offered_n=len(order))
