"""Lempertz (lempertz.com): auction-catalogue index + the JSON endpoint behind the public "Sale Results" pages.

Discovery: https://www.lempertz.com/en/auction-catalogues.html lists every current and recent catalogue as
`<div class="catalogue-item" data-catalogue-id="722">` with auction number, title, "05.06.2026, 18:00" and city; the
detail link carries the catalogue part (`/1291-1-evening-sale-...`). One catalogue (= one session) is one sale:
sale_id "1291-1" (auction number - catalogue part). The sale-results index lags behind, so it is not used.

Lots: the result page `/en/auctions/sale-results/detail/<slug>.html` is a Vue app that POSTs
`{"catalogue_uid": N, "catalogue_type": "resultList"}` to `/en/?endpoint=catalogue` (no login, no token) and gets all lots
as JSON in one response: number, position, title (artist), subtitle (work title), description, estimate/estimate_to,
hammerprice, state, link. Artists come from the `artists` map (lot uid -> name).

Status: hammerprice > 0 -> sold (state "V" = "Knocked down under reserve", still sold); state "Z"/"N" with hammerprice 0 ->
unsold; any other state (e.g. "F", not yet auctioned) is skipped. A catalogue is only emitted when at least one lot has a
price, exactly like the site, which shows "No results" otherwise (results of the newest sale are published after it).

Price basis: "premium". The result page states "All results consist of the hammer price and the buyer's premium (subject to
correction)" (DE: "Alle Ergebnisse beinhalten den Zuschlagspreis und das Aufgeld (ohne Gewähr)"); the JSON field is called
`hammerprice` but its values are multiples of 6,350 (38,100, 44,450, 50,800 ...), i.e. a round hammer x 1.27.

Known gaps: medium is the first sentence of the description's third paragraph (None when the description has no such
paragraph); lots withdrawn before the sale are not distinguishable from lots that never reached the block; only catalogues
still listed on the auction-catalogues page are discoverable.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Lempertz"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.lempertz.com"
CATALOGUES = BASE + "/en/auction-catalogues.html"
ENDPOINT = BASE + "/en/?endpoint=catalogue"


def parse_catalogues(html: str) -> list:
    """[{uid, sale_id, name, date, location}] from the auction-catalogues page (duplicates and number-less promo tiles dropped)."""
    out, seen = [], set()
    for it in BeautifulSoup(html, "lxml").select("div.catalogue-item"):
        uid, no = it.get("data-catalogue-id"), it.get("data-auction-number")
        a = it.select_one(".catalogue-item-info-title a")
        d = it.select_one(".catalogue-item-info-date-date")
        if not (uid and no and a and d) or uid in seen:
            continue
        part = re.search(r"/catalogues/detail/%s-(\d+)-" % re.escape(no), a.get("href", ""))
        m = re.match(r"\s*(\d{2})\.(\d{2})\.(\d{4})", d.get_text())
        if not (part and m):
            continue
        loc = it.select_one(".catalogue-item-info-location")
        seen.add(uid)
        out.append({"uid": uid, "sale_id": "%s-%s" % (no, part.group(1)), "name": a.get_text(" ", strip=True),
                    "date": dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))),
                    "location": loc.get_text(strip=True) if loc else None})
    return out


def _medium(description):
    paras = [p.strip() for p in re.split(r"\r?\n\s*\r?\n", description or "") if p.strip()]
    if len(paras) < 3:
        return None
    m = re.match(r"([^.\d]{3,80}?)\.", paras[2])
    return m.group(1).strip() if m else None


def parse_lots(data: dict, sale: dict) -> list:
    """lot dicts of one catalogue from the resultList JSON; [] while no lot has a price yet."""
    lots = data.get("lots") or []
    if not any((l.get("hammerprice") or 0) > 0 for l in lots):
        return []
    artist_of = {}
    for a in (data.get("artists") or {}).values():
        name = (a.get("formatted_name") or " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x)
                or a.get("alias"))
        for uid in a.get("lots") or []:
            artist_of[int(uid)] = name
    rows = []
    for l in sorted(lots, key=lambda x: (x.get("number") or 0, x.get("position") or "")):
        price = float(l["hammerprice"]) if (l.get("hammerprice") or 0) > 0 else None
        if price:
            status = "sold"
        elif l.get("state") in ("Z", "N"):
            status = "unsold"
        else:
            continue
        artist = artist_of.get(int(l["uid"]))
        title = (l.get("subtitle") if artist and l.get("subtitle") else l.get("title")) or None
        rows.append(lot(
            house=HOUSE, sale_id=sale["sale_id"], sale_name=sale["name"], location=sale["location"],
            sale_date=sale["date"].isoformat(), lot_number="%s%s" % (l.get("number"), l.get("position") or ""),
            artist=artist, title=title, medium=_medium(l.get("description")),
            est_low=float(l["estimate"]) if l.get("estimate") else None,
            est_high=float(l["estimate_to"]) if l.get("estimate_to") else None,
            currency="EUR", price=price, price_basis="premium", status=status, url=l.get("link") or None))
    sold = sum(1 for r in rows if r["status"] == "sold")
    for r in rows:
        r["sale_sold_n"], r["sale_offered_n"] = sold, len(rows)
    return rows


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = [s for s in parse_catalogues(f.get(CATALOGUES).text) if since <= s["date"] <= until]
    for sale in sorted(sales, key=lambda s: (s["date"], s["sale_id"])):
        if sale["sale_id"] in skip:
            continue
        data = f.post(ENDPOINT, {"catalogue_uid": sale["uid"], "catalogue_type": "resultList"},
                      accept="application/json").json()
        yield from parse_lots(data, sale)
