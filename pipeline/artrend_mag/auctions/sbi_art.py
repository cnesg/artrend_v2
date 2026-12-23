"""SBI Art Auction (sbiartauction.co.jp, Tokyo): past-sale list + server-rendered online-catalogue results.

Discovery: GET /results/ lists every past sale (year-grouped `.rac-li-body` blocks: day span, month, year, sale title and a
`/results/catalogue/<n>` link). The sale ended on the LAST day of the printed range; <n> is the stable sale_id.
Lots: GET /results/catalogue/<n> returns all lots of the sale in ONE page (no pagination; `.lal-list_body_display` blocks):
LOT number, artist (hidden input `auth_nm_en`, romanised, falling back to `auth_nm`), title (`.lal-info_Wname`) and
落札価格 (`.lal-price-num`/`.lal-price-currency`). An empty price means not sold (the sale PDF prints 0); the list does not
distinguish unsold from withdrawn, so empty -> "unsold".
Price basis: PREMIUM. The results page states「落札価格には手数料（消費税別）が含まれています」and the sale PDF header
reads「落札金額（Premium込）※税抜」; e.g. lot 143/45 hammer 570,000 -> 655,500 (= +15% buyer's premium, ex consumption tax).
Terms: /pdf/agreement/auction-agreement-ja.pdf (落札価格 = winning bid; 手数料 = 15% of it).
Known gaps: the list page carries no estimate or medium (those only exist on the per-lot detail page, ~400 requests per sale,
so est_low/est_high/medium stay None); two-day sales have no per-lot day, so sale_date is the final day of the sale;
withdrawn lots are not separable from unsold ones.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator, List, Optional

from bs4 import BeautifulSoup

from . import lot

HOUSE = "SBI Art Auction"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
BASE = "https://www.sbiartauction.co.jp"
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
     "December"], 1)}


def parse_sales(html: str) -> List[dict]:
    """[{sale_id, name, date (last day), url}] from the /results/ page."""
    out = []
    for body in BeautifulSoup(html, "lxml").select(".rac-li-body"):
        a = body.select_one('a[href*="/results/catalogue/"]')
        md, y = body.select_one(".rac-li-date-md"), body.select_one(".rac-li-date-y")
        if not (a and md and y):
            continue
        spans = [s.get_text(" ", strip=True) for s in md.find_all("span")]
        days = re.findall(r"\d+", spans[0]) if spans else []
        month = MONTHS.get(spans[-1].strip()) if len(spans) > 1 else None
        year = re.search(r"\d{4}", y.get_text())
        if not (days and month and year):
            continue
        try:
            date = dt.date(int(year.group()), month, int(days[-1]))
        except ValueError:
            continue
        h3 = body.select_one(".rac-li-info-head h3")
        out.append({"sale_id": a["href"].rstrip("/").rsplit("/", 1)[-1], "name": h3.get_text(" ", strip=True) if h3 else None,
                    "date": date, "url": a["href"]})
    return out


def _int(s: str) -> Optional[float]:
    d = re.sub(r"[^\d]", "", s or "")
    return float(d) if d else None


def parse_lots(html: str) -> List[dict]:
    """[{lot_number, artist, title, price, currency, url}] from a catalogue page (all lots, price None if not sold)."""
    out = []
    for d in BeautifulSoup(html, "lxml").select("div.lal-list_body_display"):
        num = d.select_one(".lal-head-num")
        n = re.search(r"\d+", num.get_text()) if num else None
        if not n:
            continue

        def hidden(name):
            el = d.find("input", attrs={"name": name})
            return (el.get("value") or "").strip() if el else ""

        w, cur = d.select_one(".lal-info_Wname"), d.select_one(".lal-price-currency")
        out.append({"lot_number": str(int(n.group())), "artist": hidden("auth_nm_en") or hidden("auth_nm") or None,
                    "title": re.sub(r"\s+", " ", w.get_text()).strip() or None if w else None,
                    "price": _int(d.select_one(".lal-price-num").get_text()) if d.select_one(".lal-price-num") else None,
                    "currency": (cur.get_text(strip=True) if cur else "") or "JPY", "url": d.get("href") or None})
    return out


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = [s for s in parse_sales(f.get(BASE + "/results/").text) if since <= s["date"] <= until]
    for s in sorted(sales, key=lambda x: x["date"]):
        if s["sale_id"] in skip:
            continue
        lots = parse_lots(f.get(s["url"]).text)
        sold_n = sum(1 for l in lots if l["price"])
        for l in lots:
            sold = bool(l["price"])
            yield lot(house=HOUSE, sale_id=s["sale_id"], sale_name=s["name"], location="Tokyo", sale_date=s["date"].isoformat(),
                      lot_number=l["lot_number"], artist=l["artist"], title=l["title"], medium=None, est_low=None,
                      est_high=None, currency=l["currency"] if sold else "JPY", price=l["price"] if sold else None,
                      price_basis="premium", status="sold" if sold else "unsold", url=l["url"] or s["url"],
                      sale_sold_n=sold_n, sale_offered_n=len(lots))
