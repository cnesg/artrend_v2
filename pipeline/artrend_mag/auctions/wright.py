"""Wright (wright20.com, Chicago; design, art, jewelry, decorative arts), USD.

Discovery: /auctions/archive/ lists past sales as cards (title, "17 November 2026", links ending /auctions/<yyyy>/<mm>/<slug>);
sale_id is "<yyyy>-<mm>/<slug>". Only cards dated inside since..until are fetched (the archive list is one request).
Lots: the sale page /auctions/<yyyy>/<mm>/<slug> lists EVERY lot of the sale in one page (e.g. 241 tiles) with lot number,
maker/artist, title, "$low-high" estimate and, for sold lots, "result: $x". Lots without a result line are passed/unsold
(withdrawn lots cannot be told apart and are reported "unsold"). Lot URLs are the tile links (/auctions/.../<lot>).
Price basis: "premium". Wright publishes the Buyer's Premium as 28 % of the hammer price up to $2,000,000 and 22 % above
(/buying/bidding FAQ, /terms-of-sale section 12 "Purchase Price ... Hammer Price; Buyer's Premium"), and the page's
"Sale total $735,409" equals the sum of the lot "result:" values (735,414 for Objet, 17 Nov 2026) while the lot values are
1.28 x round hammer steps (e.g. $3,584 = $2,800 x 1.28), i.e. results include the premium; the site prints no explicit label
beside "result:". A few lots differ from 1.28 x hammer (additional third-party-platform premium).
Known gaps: sale city is not on the sale page (location "Chicago" is the house's base; lots ship from Chicago, Lambertville or
Los Angeles); medium/dimensions are only on lot pages (not fetched); robots.txt asks Crawl-delay 10, which the fetcher honours.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Wright"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.wright20.com"
ARCHIVE = BASE + "/auctions/archive/"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def _clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def _usd(s):
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


def parse_archive(page: str) -> list:
    """[{id, path, name, date}] of the dated sale cards."""
    out, seen = [], set()
    for c in BeautifulSoup(page, "lxml").select("div.entry.info-card"):
        t, d = c.select_one("p.title"), c.select_one("p.date")
        a = next((x for x in c.select("a[href]") if re.match(r"^/auctions/\d{4}/\d{2}/[^/]+/?$", x["href"])), None)
        m = re.match(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})$", _clean(d.get_text()) if d else "")
        if not (t and a and m and m.group(2).lower() in MONTHS):
            continue
        path = a["href"].rstrip("/")
        if path in seen:
            continue
        seen.add(path)
        _, _, y, mo, slug = path.split("/")
        out.append({"id": "%s-%s/%s" % (y, mo, slug), "path": path, "name": _clean(t.get_text()),
                    "date": dt.date(int(m.group(3)), MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))})
    return out


def parse_sale(page: str) -> list:
    """Every lot tile of a sale page."""
    s = BeautifulSoup(page, "lxml")
    for sc in s("script"):
        sc.decompose()
    rows, seen = [], set()
    for tile in s.select("div.inline.tile"):
        no, name = tile.select_one(".lot_no"), tile.select_one(".artist .name")
        a = tile.select_one("a[href]")
        # a sale page repeats lots (highlight rows above the full grid): one row per lot number
        if not (no and a) or _clean(no.get_text()) in seen:
            continue
        seen.add(_clean(no.get_text()))
        title, est, res = (tile.select_one(".title"), tile.select_one(".estimate"), tile.select_one(".result"))
        et = _clean(est.get_text()) if est else ""
        em = re.match(r"\$([\d,]+)\s*[–-]\s*\$?([\d,]+)", et)
        price = _usd(_clean(res.get_text())) if res and "result" in res.get_text() else None
        rows.append({"lot": _clean(no.get_text()), "artist": _clean(name.get_text()) if name else None,
                     "title": _clean(title.get_text()) if title else None,
                     "est_low": float(em.group(1).replace(",", "")) if em else None,
                     "est_high": float(em.group(2).replace(",", "")) if em else None,
                     "price": price, "url": BASE + a["href"]})
    return rows


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    for sale in parse_archive(f.get(ARCHIVE, accept="text/html").text):
        if not (since <= sale["date"] <= until) or sale["id"] in skip:
            continue
        rows = parse_sale(f.get(BASE + sale["path"], accept="text/html").text)
        if not any(r["price"] for r in rows):
            continue  # results not posted yet
        sold_n = sum(1 for r in rows if r["price"])
        for r in rows:
            yield lot(
                house=HOUSE, sale_id=sale["id"], sale_name=sale["name"], location="Chicago",
                sale_date=sale["date"].isoformat(), lot_number=r["lot"], artist=r["artist"] or None, title=r["title"],
                medium=None, est_low=r["est_low"], est_high=r["est_high"], currency="USD", price=r["price"],
                price_basis="premium", status="sold" if r["price"] else "unsold", url=r["url"],
                sale_sold_n=sold_n, sale_offered_n=len(rows))
