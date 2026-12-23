"""Bruun Rasmussen (bruun-rasmussen.dk, Denmark): live (Lyngby) and online auction results, DKK.

Discovery: /m/auctions?tab=past lists the most recent auction days (about the last three weeks) as dated blocks
(<time datetime=...>) with one link per auction day (/m/auctions/<auctionDayId>?status=sold), its title and
"Live Auction in Lyngby" / "Online Auction". sale_id is the auctionDayId; days outside since..until or in `skip` are
not fetched.
Lots: /m/auctions/<id>?status=sold[&page=N] (about 60 lots per page, "Page 1/4") lists every knocked-down lot AND the
unsold ones ("Not sold"). Each card carries lot number (e.g. 936/962), description ("Artist: Title. details"), estimate
(<currency-range from to currency>) and "Price realised: <currency-amount amount currency>" or "Not sold".
Price basis: "hammer". The same lot page reads "Price realised 14,000 DKK" in English and "Hammerslag 14.000 DKK" in Danish
(?locale=da), the list header is "Hammerslag"/"Knockdowns" ("200 lots knocked down"), and /m/about/buy says "a buyer's
premium is added to the hammer price".
Pages overlap slightly (lots are de-duplicated by lot URL); the header count ("200 lots sold") equals all listed
lots incl. unsold ones, so sale_sold_n is counted from the cards.
Known gaps: the past list reaches back only ~3 weeks (older sales cannot be discovered from it); medium is not a
separate field (left None, it stays in the title text); the artist is the text before the first ": " of the description
when that prefix is short, otherwise None; withdrawn lots are not shown on the sold list.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Bruun Rasmussen"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://bruun-rasmussen.dk"
PAST = BASE + "/m/auctions?tab=past"


def _clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ").replace("\u200b", "")).strip()


def parse_past(page: str) -> list:
    """[{id, date, name, kind, location, sold_n}] for every auction day on the past list."""
    s = BeautifulSoup(page, "lxml")
    out, seen = [], set()
    for sec in s.select("section.pattern"):
        t = sec.find("time")
        try:
            day = dt.date.fromisoformat(t["datetime"])
        except (TypeError, KeyError, ValueError):
            continue
        for a in sec.select('a[href^="/m/auctions/"]'):
            m = re.match(r"/m/auctions/(\d+)", a["href"])
            name = _clean(a.get_text(" "))
            if not m or not name or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            meta = a.find_next("div", class_="content")
            info = _clean(meta.get_text(" ")) if meta else ""
            kind = re.match(r"(Live Auction(?: in [^∙]+)?|Online Auction)", info)
            n = re.search(r"(\d[\d,]*)\s+lots sold", info)
            loc = kind.group(1).split(" in ", 1)[1].strip() if kind and " in " in kind.group(1) else "Online"
            out.append({"id": m.group(1), "date": day, "name": name, "kind": kind.group(1) if kind else None,
                        "location": loc, "sold_n": int(n.group(1).replace(",", "")) if n else None})
    return out


def _split_artist(desc: str):
    m = re.match(r"([^:]{2,60}?):\s+(.*)", desc, re.S)
    if m and not re.search(r"\d{3,}", m.group(1)):
        return m.group(1).strip(), m.group(2).strip()
    return None, desc


def parse_lots(page: str) -> tuple:
    """(lots, page_count) of one ?status=sold list page."""
    s = BeautifulSoup(page, "lxml")
    for sc in s("script"):
        sc.decompose()
    m = re.search(r"Page\s+\d+\s*/\s*(\d+)", _clean(s.get_text(" ")))
    pages = int(m.group(1)) if m else 1
    rows = []
    for li in s.select("li[id^=lot_]"):
        a = li.find("a", href=re.compile(r"/m/lots/"))
        det = li.select_one(".lot-details")
        if a is None or det is None:
            continue
        no = _clean(det.find("header").get_text(" ")) if det.find("header") else None
        desc = det.find("p")
        est = det.find("currency-range")
        pr = li.select_one('[data-update-key="lot-price"]')
        amt = pr.find("currency-amount") if pr else None
        ptxt = _clean(pr.get_text(" ")) if pr else ""
        if amt is not None:
            status, price = "sold", float(amt["amount"])
        elif re.search(r"not sold|ikke solgt", ptxt, re.I):
            status, price = "unsold", None
        elif re.search(r"withdrawn|trukket", ptxt, re.I):
            status, price = "withdrawn", None
        else:
            continue
        artist, title = _split_artist(_clean(desc.get_text(" ")) if desc else "")
        rows.append({
            "lot": no, "artist": artist, "title": title or None, "status": status, "price": price,
            "est_low": float(est["from"]) if est is not None and est.get("from") else None,
            "est_high": float(est["to"]) if est is not None and est.get("to") else None,
            "currency": (amt["currency"] if amt is not None else est.get("currency") if est is not None else None) or "DKK",
            "url": BASE + a["href"]})
    return rows, pages


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    for sale in parse_past(f.get(PAST, accept="text/html").text):
        if not (since <= sale["date"] <= until) or sale["id"] in skip:
            continue
        base = "%s/m/auctions/%s" % (BASE, sale["id"])
        rows, page_no, seen = [], 1, set()
        while True:
            params = {"status": "sold"} if page_no == 1 else {"page": page_no, "status": "sold"}
            got, pages = parse_lots(f.get(base, params=params, accept="text/html").text)
            rows.extend(r for r in got if r["url"] not in seen)
            seen.update(r["url"] for r in got)
            if not got or page_no >= min(pages, 60):
                break
            page_no += 1
        sold_n = sum(1 for r in rows if r["status"] == "sold")
        for r in rows:
            yield lot(
                # online sales run from Copenhagen; the board places a sale by its city
                house=HOUSE, sale_id=sale["id"], sale_name=sale["name"],
                location="Copenhagen (online)" if (sale["location"] or "").lower() == "online" else sale["location"],
                sale_date=sale["date"].isoformat(), lot_number=r["lot"], artist=r["artist"], title=r["title"], medium=None,
                est_low=r["est_low"], est_high=r["est_high"], currency=r["currency"], price=r["price"],
                price_basis="hammer", status=r["status"], url=r["url"], sale_sold_n=sold_n, sale_offered_n=len(rows))
