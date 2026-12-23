"""Deutscher and Hackett (deutscherandhackett.com, Melbourne / Sydney / online; AUD): server-rendered Next.js pages.

Discovery: one request to /auctions/ lists every sale as a `featured-art-banner__card` (label "Past Live Auction" /
"Past Online Auction" vs a bare "live Auction" for forthcoming ones, location, date, title, slug). Online sales show a
range ("22 - 27 October 2026"); the last day is the sale end date. Only "Past ..." cards inside since..until are fetched.
Lots: /auctions/<slug>/ renders every lot of the sale in `.lot-listing__item` (older markup:
`.auction-lot-listing-carousel__item`): lot number, artist, title + year, "Estimate $a - $b" and, for sold lots,
"Sold $x (inc. BP)". No pagination was observed (all 28..85 lots are in the one page).

Price basis: premium. Each sold price carries the site's own label "(inc. BP)" (buyer's premium included); the
sale pages also state "Sold for $... (inc. BP)" in image captions. Hammer is not published.
Status: "Sold" line present -> sold; otherwise unsold. The site does not distinguish passed-in from withdrawn lots, so
withdrawn lots appear as unsold. A past sale in which no lot has a "Sold" line yet (results not posted) is skipped.
Known gaps: medium/dimensions live only on per-lot pages (not fetched, to keep the request count at sale-count + 1), so
`medium` is None; the sale day of a multi-day online sale is its last day; sale_id is the URL slug.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Deutscher and Hackett"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.deutscherandhackett.com"
CURRENCY = "AUD"
ITEM = re.compile(r"lot-listing(-carousel)?__item$")


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ")).strip() if el else ""


def _money(s: str):
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


def _date(s: str):
    """'14 October 2026' or '22 - 27 October 2026' (-> the last day)."""
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s*$", s.strip())
    if not m:
        return None
    try:
        return dt.datetime.strptime("%s %s %s" % m.groups(), "%d %B %Y").date()
    except ValueError:
        return None


def parse_sales(html: str) -> list:
    """[(slug, title, location, end_date)] of the past sales on /auctions/."""
    out = []
    for card in BeautifulSoup(html, "lxml").select(".featured-art-banner__card"):
        a = card.select_one("a.featured-art-banner__title-link")
        label = _text(card.select_one(".featured-art-banner__label"))
        d = _date(_text(card.select_one(".featured-art-banner__date")))
        m = re.fullmatch(r"/auctions/([^/]+)/", (a or {}).get("href", "") if a else "")
        if not (m and d and label.lower().startswith("past")):
            continue
        loc = _text(card.select_one(".featured-art-banner__location")) or ("Online" if "online" in label.lower() else "")
        out.append((m.group(1), _text(a), loc, d))
    return out


def parse_lots(html: str) -> list:
    """[{number, artist, title, est_low, est_high, price, href}] from a sale page; price None unless a Sold line exists."""
    out = []
    for it in BeautifulSoup(html, "lxml").find_all(class_=ITEM):
        num = re.search(r"(\d+\w*)\s*$", _text(it.find(class_=re.compile(r"lot-name"))))
        if not num:
            continue
        title_el = it.find(class_=re.compile(r"artwork-title"))
        year = title_el.find(class_=re.compile(r"__year")) if title_el else None
        title = _text(title_el)
        if year:
            title = re.sub(r"\s*,\s*%s$" % re.escape(_text(year)), "", title)
        est = price = None
        low = high = None
        for p in it.find_all("p", class_=re.compile(r"estimate$")):
            label = _text(p.find("span"))
            vals = [float(v.replace(",", "")) for v in re.findall(r"\$\s*([\d,]+(?:\.\d+)?)", _text(p))]
            if label == "Estimate" and vals:
                low, high = vals[0], vals[-1]
            elif label == "Sold" and vals:
                price = vals[0]
        a = it.find("a", href=True)
        out.append({"number": num.group(1), "artist": _text(it.find(class_=re.compile(r"artist-name"))) or None,
                    "title": title or None, "year": _text(year) or None, "est_low": low, "est_high": high,
                    "price": price, "href": a["href"] if a else None})
    return out


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = [s for s in parse_sales(f.get(BASE + "/auctions/").text) if since <= s[3] <= until and s[0] not in skip]
    for slug, name, location, d in sorted(sales, key=lambda s: s[3]):
        lots = parse_lots(f.get("%s/auctions/%s/" % (BASE, slug)).text)
        sold_n = sum(1 for l in lots if l["price"])
        if not sold_n:  # results not posted yet: do not record every lot as unsold
            continue
        for l in lots:
            yield lot(
                house=HOUSE, sale_id=slug, sale_name=name, location=location or None,
                sale_date=d.isoformat(), lot_number=l["number"], artist=l["artist"],
                title=l["title"] + (", " + l["year"] if l["year"] else "") if l["title"] else None, medium=None,
                est_low=l["est_low"], est_high=l["est_high"], currency=CURRENCY, price=l["price"] or None,
                price_basis="premium", status="sold" if l["price"] else "unsold",
                url=BASE + l["href"] if l["href"] else "%s/auctions/%s/" % (BASE, slug),
                sale_sold_n=sold_n, sale_offered_n=len(lots))
