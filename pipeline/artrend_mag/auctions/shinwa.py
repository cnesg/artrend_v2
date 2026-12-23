"""Shinwa Auction (shinwa-auction.com, Tokyo): results index page + one 「詳細版（ハンマープライス）」PDF per sale.

Discovery: GET https://www.shinwa-auction.com/course/result2/ holds a table per year; each row is `M/D | sale title | PDF links`.
The `…_s.pdf` link ("詳細版（ハンマープライス）") is the lot-level result; its file name (`20261017js_s.pdf`) gives the sale day
(YYYYMMDD) and the sale_id (`20261017js`). robots.txt allows everything.
Lots: the PDF (landscape table, read with PyMuPDF text positions) lists Lot | 作家名 | 作品名 | 落札価額（ハンマープライス） |
落札価格（落札手数料のみ含む）. Wine sales add a `bottle` column (artist = producer, title = wine/vintage).
Price basis: HAMMER. The column header says 落札価額（ハンマープライス）; the second column is the price with buyer's premium
("落札手数料のみ含む", 15% on the hammer: ¥80,000 -> ¥92,000); the sale total 「計」 is the premium-inclusive sum. We emit the hammer.
Status: a lot printed ¥0 / ¥0 is unsold (the PDF has no withdrawn marker), everything else is sold.
Known gaps: no estimates, no medium (not in the PDF); lots withdrawn before the sale are not listed at all; sales older than the
index page keep only what the index lists; a sale whose PDF is not yet linked is picked up on a later run.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterator, List, Optional, Tuple

from bs4 import BeautifulSoup

from . import lot

HOUSE = "Shinwa Auction"
UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
INDEX = "https://www.shinwa-auction.com/course/result2/"
Line = Tuple[float, float, str]  # x0, y-centre, text


def parse_index(html: str) -> List[dict]:
    """[{sale_id, date, name, pdf, page}] for every row that links a `_s.pdf` detail PDF."""
    out = []
    for tr in BeautifulSoup(html, "lxml").select("table.tablepress tr"):
        pdf = tr.select_one('a[href$="_s.pdf"]')
        if not pdf:
            continue
        m = re.search(r"/(\d{8})([a-z]*)_s\.pdf$", pdf["href"])
        if not m:
            continue
        tds = tr.find_all("td")
        link = tds[1].find("a") if len(tds) > 1 else None
        out.append({"sale_id": m.group(1) + m.group(2), "date": dt.datetime.strptime(m.group(1), "%Y%m%d").date(),
                    "name": tds[1].get_text(" ", strip=True) if len(tds) > 1 else None, "pdf": pdf["href"],
                    "page": link["href"] if link and link.get("href") else INDEX})
    return out


def _yen(s: str) -> Optional[float]:
    m = re.fullmatch(r"\s*[¥￥]\s*([\d,]+)\s*", s)
    return float(m.group(1).replace(",", "")) if m else None


def _join(parts: List[str]) -> Optional[str]:
    """Join wrapped PDF lines: no space where the break falls between two non-ASCII characters or after a slash."""
    out = ""
    for t in parts:
        if out and not (out[-1] == "/" or (ord(out[-1]) > 127 and ord(t[0]) > 127)):
            out += " "
        out += t
    return out or None


def parse_rows(pages: List[Tuple[float, List[Line]]]) -> List[dict]:
    """pages: [(page_height, [(x, y, text)])] -> [{lot_number, artist, title, hammer, premium}]."""
    rows: List[dict] = []
    for height, lines in pages:
        head_y = next((y for x, y, t in lines if x < 60 and t.strip().lower() == "lot"), None)
        body = [(x, y, t.strip()) for x, y, t in lines if head_y is not None and y > head_y + 3 and y < height - 40 and t.strip()]
        anchors = [(y, {"lot_number": t, "a": [], "t": [], "yen": []}) for x, y, t in body if x < 60 and t.isdigit()]
        if not anchors:
            continue
        for x, y, t in body:
            if x < 60 and t.isdigit():
                continue
            row = min(anchors, key=lambda a: abs(a[0] - y))[1]
            if _yen(t) is not None:
                row["yen"].append((x, _yen(t)))
            elif x < 225:
                row["a"].append((y, t))
            elif x < 440:
                row["t"].append((y, t))
            # x >= 440: wine bottle-count column
        for _, r in anchors:
            yen = [v for _, v in sorted(r["yen"])]
            if len(yen) < 2:
                continue
            join = lambda parts: _join([t for _, t in sorted(parts)])
            rows.append({"lot_number": str(int(r["lot_number"])), "artist": join(r["a"]), "title": join(r["t"]),
                         "hammer": yen[0], "premium": yen[1]})
    return rows


def pdf_pages(content: bytes) -> List[Tuple[float, List[Line]]]:
    import fitz  # PyMuPDF (requirements.txt)
    pages = []
    with fitz.open(stream=content, filetype="pdf") as doc:
        for p in doc:
            lines = [(l["bbox"][0], (l["bbox"][1] + l["bbox"][3]) / 2, "".join(s["text"] for s in l["spans"]))
                     for b in p.get_text("dict")["blocks"] for l in b.get("lines", [])]
            pages.append((p.rect.height, lines))
    return pages


def harvest(f, since: dt.date, until: dt.date, skip: frozenset = frozenset()) -> Iterator[dict]:
    sales = [s for s in parse_index(f.get(INDEX).text) if since <= s["date"] <= until]
    for s in sorted(sales, key=lambda x: x["date"]):
        if s["sale_id"] in skip:
            continue
        rows = parse_rows(pdf_pages(f.get(s["pdf"], accept="application/pdf,*/*").content))
        sold_n = sum(1 for r in rows if r["hammer"] > 0)
        for r in rows:
            sold = r["hammer"] > 0
            yield lot(house=HOUSE, sale_id=s["sale_id"], sale_name=s["name"], location="Tokyo", sale_date=s["date"].isoformat(),
                      lot_number=r["lot_number"], artist=r["artist"], title=r["title"], medium=None, est_low=None, est_high=None,
                      currency="JPY", price=r["hammer"] if sold else None, price_basis="hammer",
                      status="sold" if sold else "unsold", url=s["page"], sale_sold_n=sold_n, sale_offered_n=len(rows))
