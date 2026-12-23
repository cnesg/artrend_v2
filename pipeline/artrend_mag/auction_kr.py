"""Korean auction results the project already holds (the original ARTRENData collection, read-only) -> `kr_lots`.

Seoul Auction, K Auction and I Auction lots from `/Users/rainierai/Desktop/ARTRENData/data/*/..._recent10_combined.csv`
are copied as published (KRW, estimate band, hammer price, sold flag). Nothing is fetched: both Seoul Auction and
K Auction forbid crawling, so this table only grows when the original collection does. Each row keeps the source
file's sha256.

    python -m artrend_mag.auction_kr            # (re)import into db/auction_normalized.sqlite
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterator, Optional

from .market import AUCTION_DB

ORIGINALS = Path("/Users/rainierai/Desktop/ARTRENData/data")
FILES = {
    "서울옥션": ("seoul_auction/seoul_auction_recent10_combined.csv", "https://www.seoulauction.com"),
    "케이옥션": ("k_auction/k_auction_recent10_combined.csv", "https://www.k-auction.com"),
    "아이옥션": ("i_auction/i_auction_recent10_combined.csv", "https://www.iauction.co.kr"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS kr_lots (
  house TEXT NOT NULL, sale_name TEXT NOT NULL, sale_date TEXT NOT NULL, sale_kind TEXT, lot_number TEXT,
  artist TEXT, title TEXT, medium TEXT, size TEXT, made TEXT,
  estimate_low_krw REAL, estimate_high_krw REAL, price_krw REAL, sold INTEGER NOT NULL, bids INTEGER,
  sale_sold_n INTEGER, sale_offered_n INTEGER, house_url TEXT, source_file TEXT NOT NULL, source_sha256 TEXT NOT NULL,
  PRIMARY KEY (house, sale_name, sale_date, lot_number));
CREATE TABLE IF NOT EXISTS kr_lots_import (house TEXT PRIMARY KEY, source_file TEXT, source_sha256 TEXT, rows INTEGER, imported_at TEXT);
"""


def _f(v: Optional[str]) -> Optional[float]:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def _i(v: Optional[str]) -> Optional[int]:
    x = _f(v)
    return int(x) if x is not None else None


def rows(house: str, rec: Dict[str, str]) -> dict:
    """One CSV record in the shared shape (the three houses label their columns differently)."""
    g = rec.get
    return dict(
        sale_name=g("경매명(국문)") or g("경매명") or "", sale_date=(g("낙찰일") or g("경매일") or "")[:10],
        sale_kind=g("경매종류"), lot_number=g("LOT번호"),
        artist=(g("작가명(국문)") or g("작가명") or g("작가명(영문)") or "").strip() or None,
        title=(g("작품명(국문)") or g("작품명") or g("작품명(영문)") or "").strip() or None,
        medium=g("재료"), size=g("사이즈"), made=g("제작연도"),
        estimate_low_krw=_f(g("추정가하한(KRW)")), estimate_high_krw=_f(g("추정가상한(KRW)")), price_krw=_f(g("낙찰가(KRW)")),
        sold=1 if (g("낙찰여부") or "").strip().upper() == "Y" else 0, bids=_i(g("응찰수")),
        sale_sold_n=_i(g("회차낙찰수")), sale_offered_n=_i(g("회차출품수")))


def read(path: Path) -> Iterator[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        yield from csv.DictReader(fh)


def run(db: Path = AUCTION_DB, originals: Path = ORIGINALS) -> dict:
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    stats = {}
    with con:
        for house, (rel, url) in FILES.items():
            path = originals / rel
            if not path.exists():
                stats[house] = "missing"
                continue
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            con.execute("DELETE FROM kr_lots WHERE house=?", (house,))
            n = 0
            for rec in read(path):
                r = rows(house, rec)
                if not r["sale_date"] or not r["sale_name"]:
                    continue
                con.execute("INSERT OR REPLACE INTO kr_lots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (house, r["sale_name"], r["sale_date"], r["sale_kind"], r["lot_number"], r["artist"], r["title"],
                             r["medium"], r["size"], r["made"], r["estimate_low_krw"], r["estimate_high_krw"], r["price_krw"],
                             r["sold"], r["bids"], r["sale_sold_n"], r["sale_offered_n"], url, str(path), sha))
                n += 1
            con.execute("INSERT OR REPLACE INTO kr_lots_import VALUES (?,?,?,?,?)",
                        (house, str(path), sha, n, dt.datetime.now().astimezone().isoformat(timespec="seconds")))
            stats[house] = n
    con.close()
    return stats


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
