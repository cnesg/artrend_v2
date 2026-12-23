"""Piasa (piasa.fr, Paris/Brussels): sale results from the public French catalogue pages, EUR.

Discovery: /fr/ventes-passees lists past sales under month headings ("novembre 2026") as cards with title, city and
"jeudi 12 nov." + time; the year comes from the heading. Cards without a day (date ranges "Du 15 oct. au 23 oct.", online
exhibitions) are skipped. sale_id is the URL slug of /fr/auctions/<slug>.
Lots: the sale page lists every lot WITH a result as a card (number, artist line, description, "Estimation a / b EUR",
"Resultat x EUR") in one page (no pagination). Unsold and withdrawn lots are not listed at all, so only sold lots are yielded
and sale_offered_n is None.
Price basis: "premium". The lot page labels the figure "Resultat (Frais de vente inclus)" (fees included); the module reads that
label on the first lot page of every sale and yields "premium" only when it says so ("hors frais"/"marteau" -> "hammer");
a sale whose label cannot be read is skipped rather than guessed. The CGV (/fr/conditions-generales-de-vente) confirm a
buyer premium (27 % HT up to 1 000 000 EUR) on top of the "prix d'adjudication".
Known gaps: unsold lots invisible; medium not separate (left None, the description line is the title); sale page of
very large sales may hide lots behind lazy loading (not observed).
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Piasa"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.piasa.fr"
PAST = BASE + "/fr/ventes-passees"
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
SHORT = {"janv": 1, "févr": 2, "fevr": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "août": 8, "aout": 8,
         "sept": 9, "oct": 10, "nov": 11, "déc": 12, "dec": 12}


def _clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ").replace("\u202f", " ")).strip()


def _eur(s):
    m = re.search(r"([\d ]+(?:,\d+)?)\s*€", _clean(s))
    return float(m.group(1).replace(" ", "").replace(",", ".")) if m else None


def parse_past(page: str) -> list:
    """[{slug, name, city, date}] of dated sales."""
    s = BeautifulSoup(page, "lxml")
    for sc in s("script"):
        sc.decompose()
    out, year = [], None
    for e in s.select("h2, div.auction-card"):
        if e.name == "h2":
            m = re.match(r"([a-zéûè]+)\s+(20\d\d)$", _clean(e.get_text()).lower())
            year = int(m.group(2)) if m and m.group(1) in MONTHS else None
            continue
        a, h = e.select_one("a.btn-line-black[href]"), e.select_one("h3")
        spans = [_clean(x.get_text()) for x in e.select("span.flex span")]
        if not (year and a and h and len(spans) >= 2):
            continue
        m = re.search(r"(\d{1,2})\s+([a-zéû]+)\.?$", spans[1].lower())
        mon = SHORT.get(m.group(2)[:4]) or SHORT.get(m.group(2)[:3]) if m else None
        if not mon:
            continue
        slug = a["href"].rstrip("/").rsplit("/", 1)[-1]
        out.append({"slug": slug, "name": _clean(h.get_text(" ")), "city": spans[0], "date": dt.date(year, mon, int(m.group(1)))})
    return out


def parse_sale(page: str) -> list:
    """Lot cards that carry a result."""
    s = BeautifulSoup(page, "lxml")
    for sc in s("script"):
        sc.decompose()
    rows = []
    for c in s.select("div.product-card"):
        for e in c.find_all(attrs={"wire:snapshot": True}):
            e.decompose()
        a = c.find("a", href=re.compile(r"/products/"))
        lines = [_clean(x) for x in c.get_text("\n").split("\n") if _clean(x)]
        if a is None or "Résultat" not in lines:
            continue
        i_est, i_res = (lines.index(k) if k in lines else None for k in ("Estimation", "Résultat"))
        price = _eur(lines[i_res + 1]) if i_res + 1 < len(lines) else None
        if price is None:
            continue
        head = lines[1:i_est] if i_est else lines[1:i_res]
        low = high = None
        if i_est is not None and i_est + 1 < len(lines):
            m = re.match(r"([\d ]+)\s*/\s*([\d ]+)\s*€", lines[i_est + 1])
            if m:
                low, high = float(m.group(1).replace(" ", "")), float(m.group(2).replace(" ", ""))
        rows.append({"lot": lines[0], "artist": head[0] if head else None, "title": " ".join(head[1:]) or None,
                     "est_low": low, "est_high": high, "price": price, "url": BASE + a["href"]})
    return rows


def lot_basis(page: str):
    """'premium' / 'hammer' from the result label of a lot page, None when unreadable."""
    m = re.search(r"Résultat\s*\(([^)]*)\)", _clean(BeautifulSoup(page, "lxml").get_text(" ")))
    if not m:
        return None
    label = m.group(1).lower()
    if "inclus" in label and "hors" not in label:
        return "premium"
    if "hors frais" in label or "marteau" in label or "adjudication" in label:
        return "hammer"
    return None


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    for sale in parse_past(f.get(PAST, accept="text/html").text):
        if not (since <= sale["date"] <= until) or sale["slug"] in skip:
            continue
        rows = parse_sale(f.get("%s/fr/auctions/%s" % (BASE, sale["slug"]), accept="text/html").text)
        if not rows:
            continue
        basis = lot_basis(f.get(rows[0]["url"], accept="text/html").text)
        if basis is None:
            continue
        for r in rows:
            yield lot(
                house=HOUSE, sale_id=sale["slug"], sale_name=sale["name"], location=sale["city"],
                sale_date=sale["date"].isoformat(), lot_number=r["lot"], artist=r["artist"], title=r["title"], medium=None,
                est_low=r["est_low"], est_high=r["est_high"], currency="EUR", price=r["price"], price_basis=basis,
                status="sold", url=r["url"], sale_sold_n=len(rows), sale_offered_n=None)
