"""Collect new auction results into db/auction_normalized.sqlite (internal use, publishable=0).

    python -m artrend_mag.auction_harvest                 # every house, from the day after its latest stored sale
    python -m artrend_mag.auction_harvest --house Bonhams --since 2026-08-01
    python -m artrend_mag.auction_harvest --fx-only       # convert stored lots that still lack a USD price

Foreign houses go to `harvested_lots`; Seoul Auction, K Auction and I Auction to `kr_lots` (see auction_kr.py).
`lots_all` is the one table the Market board reads: the original import (`normalized_lots`) plus every harvested lot
newer than that house's last imported sale and explicitly registered historical supplements. Prices use the ECB rates in the main DB
(`fx_rates`, EUR base) of the sale day or the previous 7 days. One writer at a time.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .auction_enrichments import ENRICHMENT_SCHEMA, PROJECTION_JOIN_SQL
from .auction_records import RECORD_SCHEMA, SEMANTIC_MATCH_SQL, apply_records, guard_harvested_update
from .config import DB_PATH, iso_now
from .http import Blocked, FetchError, Fetcher
from .market import AUCTION_DB

TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS harvested_lots (
  house TEXT NOT NULL, sale_id TEXT NOT NULL, lot_number TEXT NOT NULL, sale_name TEXT, location TEXT, sale_date TEXT,
  artist_raw TEXT, artist_key TEXT, title TEXT, medium TEXT, est_low REAL, est_high REAL, currency TEXT,
  status TEXT NOT NULL, price_basis TEXT, price_native REAL, price_usd REAL, fx_rate_date TEXT,
  price_comparability TEXT NOT NULL, url TEXT, sale_sold_n INTEGER, sale_offered_n INTEGER, fetched_at TEXT NOT NULL,
  PRIMARY KEY (house, sale_id, lot_number));
CREATE TABLE IF NOT EXISTS harvest_runs (run_id TEXT PRIMARY KEY, house TEXT, since TEXT, until TEXT, sales INTEGER, lots INTEGER,
  sold INTEGER, outcome TEXT, detail TEXT, started_at TEXT, finished_at TEXT);
CREATE INDEX IF NOT EXISTS normalized_lots_house_date ON normalized_lots(house, sale_date);
CREATE INDEX IF NOT EXISTS normalized_lots_date ON normalized_lots(sale_date);
CREATE INDEX IF NOT EXISTS normalized_lots_artist ON normalized_lots(artist_key);
CREATE INDEX IF NOT EXISTS normalized_lots_record_identity ON normalized_lots(house, sale_date, lot_number, artist_key, title);
CREATE INDEX IF NOT EXISTS harvested_lots_date ON harvested_lots(sale_date);
CREATE INDEX IF NOT EXISTS harvested_lots_artist ON harvested_lots(artist_key);
"""
LOTS_ALL_SQL = """CREATE VIEW lots_all AS
  SELECT n.house, n.artist_raw, n.artist_key, n.sale_name, n.location, n.title, n.lot_number, n.sale_date,
         CASE WHEN e.record_id IS NOT NULL THEN e.currency_after ELSE n.currency END AS currency,
         n.status, n.price_basis, n.price_native,
         CASE WHEN e.record_id IS NOT NULL THEN f.price_usd ELSE n.price_usd END AS price_usd,
         CASE WHEN e.record_id IS NULL THEN n.price_comparability
              WHEN n.sale_date > date('now') THEN 'non_comparable_future_date'
              WHEN f.price_usd IS NOT NULL THEN 'comparable_within_basis'
              ELSE 'non_comparable_missing_fx' END AS price_comparability
  FROM normalized_lots n """ + PROJECTION_JOIN_SQL + """
  UNION ALL
  SELECT h.house, h.artist_raw, h.artist_key, h.sale_name, h.location, h.title, h.lot_number, h.sale_date, h.currency, h.status,
         h.price_basis, h.price_native, h.price_usd, h.price_comparability FROM harvested_lots h
  WHERE (h.sale_date > coalesce((SELECT max(n.sale_date) FROM normalized_lots n WHERE n.house = h.house), '')
    OR EXISTS (SELECT 1 FROM auction_record_registry r
               WHERE r.house=h.house AND r.sale_id=h.sale_id AND r.lot_number=h.lot_number
                 AND r.duplicate_normalized_id IS NULL AND r.duplicate_of_record_id IS NULL))
    AND NOT EXISTS (SELECT 1 FROM normalized_lots n WHERE """ + SEMANTIC_MATCH_SQL + ");"
SCHEMA = TABLE_SCHEMA + RECORD_SCHEMA + ENRICHMENT_SCHEMA + LOTS_ALL_SQL.replace("CREATE VIEW ", "CREATE VIEW IF NOT EXISTS ", 1)


def prepare_schema(con: sqlite3.Connection) -> bool:
    """Create tables and transactionally refresh lots_all only when its definition changed."""
    con.execute("SAVEPOINT auction_harvest_schema")
    try:
        for statement in (TABLE_SCHEMA + RECORD_SCHEMA + ENRICHMENT_SCHEMA).split(";"):
            if statement.strip():
                con.execute(statement)
        current = con.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='lots_all'").fetchone()
        canonical = lambda sql: re.sub(r"\s+", " ", sql.replace("IF NOT EXISTS ", "")).strip().rstrip(";")
        changed = current is None or canonical(current[0]) != canonical(LOTS_ALL_SQL)
        if changed:
            if current is not None:
                con.execute("DROP VIEW lots_all")
            con.execute(LOTS_ALL_SQL)
        con.execute("RELEASE SAVEPOINT auction_harvest_schema")
        return changed
    except Exception:
        con.execute("ROLLBACK TO SAVEPOINT auction_harvest_schema")
        con.execute("RELEASE SAVEPOINT auction_harvest_schema")
        raise


def _collectors() -> Dict[str, object]:
    """House name -> module. Imported lazily so one broken collector does not stop the others."""
    out = {}
    for name in ("korea", "christies", "phillips", "poly", "bonhams", "artcurial",
                 # added 2026-11-20: Japan, Taiwan, Australia, Canada, US, Nordic, French and German houses
                 "sbi_art", "shinwa", "ravenel", "deutscher_hackett", "heffel", "wright", "bukowskis", "bruun_rasmussen",
                 "piasa", "ketterer", "lempertz", "grisebach"):
        try:
            mod = __import__(f"artrend_mag.auctions.{name}", fromlist=["harvest"])
        except Exception as e:  # noqa: BLE001 - reported, the run continues with the other houses
            print(f"[auction] {name}: import failed: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        out[name] = mod
    return out


KOREAN = ("서울옥션", "케이옥션", "아이옥션")


class Fx:
    """USD per unit of a currency on a day, from ECB EUR-based rates (latest day on or before the sale)."""

    def __init__(self, con: sqlite3.Connection):
        self.rate: Dict[Tuple[str, str], float] = {}
        for d, q, r in con.execute("SELECT rate_date, quote, rate FROM fx_rates "
                                   "WHERE base='EUR' AND source_id='ecb_fx' ORDER BY rate_date"):
            try:
                valid = dt.date.fromisoformat(d).isoformat() == d and math.isfinite(r) and r > 0
            except (TypeError, ValueError, OverflowError):
                valid = False
            if not valid:
                continue
            self.rate[(q, d)] = r

    def usd(self, amount: Optional[float], ccy: Optional[str], day: Optional[str]) -> Tuple[Optional[float], Optional[str]]:
        if not amount or not ccy or not day:
            return None, None
        sale_day = dt.date.fromisoformat(day)
        for offset in range(8):
            rate_day = (sale_day - dt.timedelta(days=offset)).isoformat()
            native = 1.0 if ccy.upper() == "EUR" else self.rate.get((ccy.upper(), rate_day))
            usd = self.rate.get(("USD", rate_day))
            if native and usd:
                converted = amount / native * usd
                if math.isfinite(converted):
                    return converted, rate_day
        return None, None


def artist_key(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    s = re.sub(r"\s*\((?:b\.|born|[^)]*\d{4})[^)]*\)", "", name, flags=re.I)
    return re.sub(r"\s+", " ", s).strip().lower() or None


LOOKBACK_DAYS = 4


def latest(con: sqlite3.Connection, house: str) -> Optional[str]:
    if house in KOREAN:
        r = con.execute("SELECT max(sale_date) FROM kr_lots WHERE house=?", (house,)).fetchone()
    else:
        r = con.execute("SELECT max(d) FROM (SELECT max(sale_date) d FROM normalized_lots WHERE house=? "
                        "UNION ALL SELECT max(sale_date) FROM harvested_lots WHERE house=?)", (house, house)).fetchone()
    return r[0] if r else None


def store_foreign(con: sqlite3.Connection, fx: Fx, rows: Iterable[dict], stamp: str) -> Tuple[int, int, set]:
    n = sold = 0
    sales = set()
    for r in rows:
        if guard_harvested_update(con, r):
            n += 1
            sold += r["status"] == "sold"
            sales.add(r["sale_id"])
            continue
        usd, fx_day = fx.usd(r["price"], r["currency"], r["sale_date"]) if r["status"] == "sold" else (None, None)
        comp = ("comparable_within_basis" if usd else "non_comparable_missing_fx") if r["status"] == "sold" and (r["price"] or 0) > 0 \
            else ("non_comparable_missing_price" if r["status"] == "sold" else "non_comparable_not_sold")
        con.execute("INSERT OR REPLACE INTO harvested_lots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["house"], str(r["sale_id"]), str(r["lot_number"]), r["sale_name"], r["location"], r["sale_date"], r["artist"],
                     artist_key(r["artist"]), r["title"], r["medium"], r["est_low"], r["est_high"], r["currency"], r["status"],
                     r["price_basis"], r["price"], usd, fx_day, comp, r["url"], r["sale_sold_n"], r["sale_offered_n"], stamp))
        n += 1
        sold += r["status"] == "sold"
        sales.add(r["sale_id"])
    return n, sold, sales


def store_korean(con: sqlite3.Connection, rows: Iterable[dict]) -> Tuple[int, int, set]:
    n = sold = 0
    sales = set()
    for r in rows:
        sha = hashlib.sha256(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        con.execute("INSERT OR REPLACE INTO kr_lots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["house"], r["sale_name"], r["sale_date"], None, str(r["lot_number"]), r["artist"], r["title"], r["medium"],
                     None, None, r["est_low"], r["est_high"], r["price"] if r["status"] == "sold" else None, int(r["status"] == "sold"),
                     None, r["sale_sold_n"], r["sale_offered_n"], r["url"], f"api:{r['sale_id']}", sha))
        n += 1
        sold += r["status"] == "sold"
        sales.add(r["sale_id"])
    return n, sold, sales


def backfill_fx(con: sqlite3.Connection, fx: Fx) -> int:
    """Imported lots that sold in a currency the original import had no rate for (GBP, EUR, HKD ...)."""
    from .auction_enrichments import revalidate_registered

    # Enrichment FX belongs in its own derived ledger, never in the original pair.
    enrichment_count = revalidate_registered(con, fx)["fx_backfilled"]
    rows = con.execute("SELECT normalized_id, price_native, currency, sale_date, price_basis FROM normalized_lots "
                       "WHERE price_comparability='non_comparable_missing_fx' AND price_native > 0").fetchall()
    n = 0
    for nid, amount, ccy, day, basis in rows:
        usd, fx_day = fx.usd(amount, ccy, day)
        if not usd:
            continue
        con.execute("UPDATE normalized_lots SET price_usd=?, fx_rate_date=?, fx_rate_source='ecb_fx (artrend backfill)', "
                    "price_comparability='comparable_within_basis', comparison_group=? WHERE normalized_id=?",
                    (usd, fx_day, f"{basis}:USD", nid))
        n += 1
    # harvested lots in a currency added to the ECB list later (CHF, AUD ...)
    rows = con.execute("SELECT house, sale_id, lot_number, price_native, currency, sale_date FROM harvested_lots "
                       "WHERE price_comparability='non_comparable_missing_fx' AND price_native > 0").fetchall()
    for house, sale, no, amount, ccy, day in rows:
        usd, fx_day = fx.usd(amount, ccy, day)
        if not usd:
            continue
        con.execute("UPDATE harvested_lots SET price_usd=?, fx_rate_date=?, price_comparability='comparable_within_basis' "
                    "WHERE house=? AND sale_id=? AND lot_number=?", (usd, fx_day, house, sale, no))
        n += 1
    return n + enrichment_count


def connect_writer(path=AUCTION_DB):
    """Keep read-only site/export readers from blocking auction commits."""
    con = sqlite3.connect(path, timeout=120)
    try:
        mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode != "wal":
            raise RuntimeError(f"Auction DB requires WAL mode; received {mode}")
        return con
    except Exception:
        con.close()
        raise


def run(houses: Optional[List[str]] = None, since: Optional[dt.date] = None, until: Optional[dt.date] = None) -> dict:
    from .auction_enrichments import apply_default_registry

    until = until or (dt.date.today() - dt.timedelta(days=1))
    main = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    fx = Fx(main)
    main.close()
    con = connect_writer()
    from .auction_kr import SCHEMA as KR_SCHEMA
    try:
        con.executescript(KR_SCHEMA)
        prepare_schema(con)
        report = {"auction_records": apply_records(con, fx), "fx_backfilled": backfill_fx(con, fx)}
        enrichment_result = apply_default_registry(con, fx)
        if enrichment_result is not None:
            report["auction_enrichments"] = enrichment_result
        con.commit()
    except Exception:
        con.close()
        raise
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    for name, mod in _collectors().items():
        names = getattr(mod, "HOUSES", None) or (mod.HOUSE,)
        if houses and not any(h in houses for h in names) and name not in houses:
            continue
        last = min((latest(con, h) or "2026-01-01") for h in names)
        start = since or (dt.date.fromisoformat(last) + dt.timedelta(days=1))
        skip: frozenset = frozenset()
        if name != "korea":
            # Results go up hours after a sale, and a New York evening sale is still 'yesterday' there when the 07:00 run
            # in Seoul starts: look back a few days and skip only the sales already stored (Christie's 19 Nov evening
            # sale was lost this way).
            start = min(start, until - dt.timedelta(days=LOOKBACK_DAYS))
            skip = frozenset(r[0] for r in con.execute(
                "SELECT DISTINCT sale_id FROM harvested_lots WHERE house IN (%s) AND sale_date>=?" % ",".join("?" * len(names)),
                (*names, start.isoformat())))
        if start > until:
            report[name] = "up to date"
            continue
        stats: dict = {}
        ua = getattr(mod, "UA", None)
        f = Fetcher(f"auction_{name}", stamp, store_raw=False, stats=stats, max_requests=20000,
                    extra_headers={"User-Agent": ua} if ua else None)
        started = iso_now()
        outcome, detail, n, sold, sales = "ok", "", 0, 0, set()
        store = (lambda b: store_korean(con, b)) if name == "korea" else (lambda b: store_foreign(con, fx, b, stamp))
        try:
            batch: List[dict] = []
            for r in (mod.harvest(f, start, until, skip=skip) if skip else mod.harvest(f, start, until)):
                batch.append(r)
                if len(batch) >= 200:
                    a, b2, c = store(batch)
                    n, sold, sales, batch = n + a, sold + b2, sales | c, []
                    con.commit()
            if batch:
                a, b2, c = store(batch)
                n, sold, sales = n + a, sold + b2, sales | c
                con.commit()
        except (Blocked, FetchError) as e:
            outcome, detail = "partial", f"{type(e).__name__}: {e}"
            con.commit()
        except Exception as e:  # noqa: BLE001 - a parser break in one house must not lose the others' rows
            outcome, detail = "error", f"{type(e).__name__}: {e}"
            con.commit()
        con.execute("INSERT OR REPLACE INTO harvest_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (f"{stamp}_{name}", name, start.isoformat(), until.isoformat(), len(sales), n, sold, outcome, detail[:500],
                     started, iso_now()))
        con.commit()
        report[name] = dict(since=start.isoformat(), sales=len(sales), lots=n, sold=sold, outcome=outcome, detail=detail[:200],
                            requests=stats.get("http_requests", 0))
        print(f"[auction] {name}: {report[name]}", flush=True)
    con.close()
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--house", action="append", help="module or house name (repeatable)")
    ap.add_argument("--since", type=dt.date.fromisoformat)
    ap.add_argument("--until", type=dt.date.fromisoformat)
    ap.add_argument("--fx-only", action="store_true")
    a = ap.parse_args(argv)
    if a.fx_only:
        con = connect_writer()
        rates = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        try:
            n = backfill_fx(con, Fx(rates))
            con.commit()
        finally:
            rates.close()
            con.close()
        print(json.dumps({"fx_backfilled": n}))
        return
    print(json.dumps(run(a.house, a.since, a.until), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
