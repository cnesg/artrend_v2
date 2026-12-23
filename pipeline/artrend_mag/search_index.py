"""search_index.json: everything the site's floating search box can answer, read in the browser (no server, no AI API).

    docs     one row per story, exhibition, gallery item, rookie, award, criticism, fair, auction sale and market item
             of the latest exported day: [type, title, sub, date, url, href, editions, extra]
    lots     sold auction lots: every Korean-house lot and foreign art lots of the last two years at or above
             MIN_USD, plus verified historical supplements regardless of age:
             [artist, title, house, date, price_native, currency, price_usd, basis, location]
    aliases  Korean name -> Latin names the lot tables use ('이우환' -> ['lee ufan', 'lee u-fan'])

Questions are parsed in the browser (components/Search.tsx); this file only gathers and compacts what is already
in the pages and the auction database.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Dict, List

from . import market

MIN_USD = 20000
LOT_DAYS = 730
HANGUL = re.compile(r"[가-힣]")
BASIS = {"hammer": "H", "hammer_plus_premium": "P", "premium": "P", "buyers_premium": "P"}


def _docs(pages: Dict[str, dict]) -> List[list]:
    out: Dict[tuple, list] = {}

    def add(kind, title, sub, date, url, href, ed, extra=""):
        if not title:
            return
        key = (kind, url or title)
        if key in out:
            if ed not in out[key][6].split(","):
                out[key][6] += "," + ed
            return
        out[key] = [kind, str(title)[:200], str(sub or "")[:200], (date or "")[:10], url or "", href, ed, str(extra or "")[:400]]

    for ed, p in pages.items():
        slug = p.get("slug") or ed.lower()
        for s in p.get("news_week") or []:
            add("뉴스", s.get("title_ko") or s["title"], s.get("topic"), s.get("date"), s.get("url"), f"/{slug}/news", ed,
                s["title"] if s.get("title_ko") else "")
        ex = p.get("exhibitions") or {}
        seen = []
        for k in ("open_now", "opened", "upcoming", "closing"):
            seen += (ex.get("all") or {}).get(k) or []
        for k in ("featured", "opened", "upcoming", "closing"):
            seen += ex.get(k) or []
        for e in seen + (p.get("early") or []):
            arts = ", ".join(a if isinstance(a, str) else a.get("name", "") for a in (e.get("artists") or [])[:12])
            add("전시", e.get("title"), " · ".join(x for x in (e.get("venue"), e.get("city"), _period(e)) if x), e.get("start"),
                e.get("url"), f"/{slug}/exhibitions", ed, arts)
        gal = (p.get("galleries") or {}).get("all") or p.get("galleries") or {}
        for o in gal.get("openings") or []:
            add("갤러리", o.get("title"), " · ".join(x for x in (o.get("venue"), _period(o)) if x), o.get("start"), o.get("url"),
                f"/{slug}/galleries", ed)
        for n in gal.get("news") or []:
            add("갤러리", n.get("title"), n.get("source"), n.get("date"), n.get("url"), f"/{slug}/galleries", ed)
        for o in p.get("official") or []:
            add("기관 소식", o.get("title_ko") or o.get("title"), o.get("org"), o.get("date"), o.get("url"), f"/{slug}", ed)
        rk = p.get("rookie") or {}
        for r in rk.get("people") or []:
            add("신진", r.get("name"), " · ".join(x for x in (r.get("status"), r.get("award")) if x), "", "", "/rookie", ed,
                " ".join(r.get("points") or []))
        for a in rk.get("awards") or []:
            w = a.get("weight") or {}
            add("상·선정", a.get("award"), " · ".join(x for x in (a.get("organizer"), w.get("tier") and f"{w['tier']}등급") if x),
                a.get("date"), a.get("url"), "/rookie", ed, "수상: " + ", ".join(a.get("winners") or []))
        for a in p.get("artists") or []:
            add("작가", a.get("name"), a.get("record"), "", a.get("story_url"), f"/{slug}/artists", ed, " ".join(a.get("summary") or [])[:300])
        for c in (p.get("critique") or {}).get("recent") or p.get("criticism") or []:
            add("비평", c.get("title_ko") or c.get("title"), " · ".join(x for x in (c.get("outlet"), c.get("author")) if x), c.get("date"),
                c.get("url"), f"/{slug}/criticism", ed)
        for f in p.get("fairs") or []:
            add("아트페어·비엔날레", f.get("title"), " · ".join(x for x in (f.get("venue"), _period(f)) if x), f.get("start"), f.get("url"),
                f"/{slug}/market", ed, ", ".join((f.get("artists") or [])[:20]))
        m = p.get("market") or {}
        for s in (m.get("kr_sales") or []) + (m.get("sales") or []):
            top = s.get("top") or {}
            total = f"낙찰총액 {s['total_krw']:,}원" if s.get("total_krw") else f"낙찰총액 ${s.get('total_usd', 0):,}"
            add("경매 결과", f"{s['house']} {s['sale']}", f"{s.get('sold')}/{s.get('offered')} 낙찰 · {total}", s.get("end"), "",
                f"/{slug}/market", ed, f"최고가 {top.get('artist', '')} {top.get('title', '')}")
        for r in m.get("reported") or []:
            add("경매 기사", r.get("title_ko") or r.get("title"), " · ".join(x for x in (r.get("kind"), r.get("house"), r.get("price")) if x),
                r.get("date"), r.get("url"), f"/{slug}/market", ed)
        for a in m.get("acquisition_news") or []:
            add("소장·구입", a.get("title_ko") or a.get("title"), "", a.get("date"), a.get("url"), f"/{slug}/market", ed)
        for a in m.get("acquisitions") or []:
            add("소장·구입", a.get("title"), a.get("source"), a.get("date"), a.get("url"), f"/{slug}/market", ed)
        for r in m.get("reports") or []:
            add("시장 보고서", r.get("title"), r.get("publisher"), r.get("date"), r.get("url"), f"/{slug}/market", ed)
    return list(out.values())


def _period(e: dict) -> str:
    s, t = e.get("start") or "", e.get("end") or ""
    return f"{s}~{t}" if s and t else s


def _lots(path: Path = market.AUCTION_DB) -> List[list]:
    if not path.exists():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out = []
    try:
        latest = con.execute("SELECT max(sale_date) FROM lots_all WHERE status='sold'").fetchone()[0]
        historical = ""
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='auction_record_registry'").fetchone():
            historical = (
                " OR EXISTS (SELECT 1 FROM auction_record_registry r WHERE r.house=lots_all.house "
                "AND replace(upper(r.lot_number),' ','')=replace(upper(lots_all.lot_number),' ','') "
                "AND json_extract(r.record_json,'$.sale_date')=lots_all.sale_date "
                "AND json_extract(r.record_json,'$.artist_key')=lots_all.artist_key "
                "AND json_extract(r.record_json,'$.title')=lots_all.title)"
            )
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='auction_enrichment_registry'").fetchone():
            historical += (
                " OR EXISTS (SELECT 1 FROM auction_enrichment_registry e WHERE e.house=lots_all.house "
                "AND e.sale_date=lots_all.sale_date AND e.lot_number=lots_all.lot_number "
                "AND e.artist_key=lots_all.artist_key AND e.title=lots_all.title "
                "AND e.currency_after=lots_all.currency AND e.price_native=lots_all.price_native)"
            )
        for a, t, h, d, pn, c, pu, b, loc, sale in con.execute(
                f"SELECT artist_raw, title, house, sale_date, price_native, currency, price_usd, price_basis, location, sale_name "
                f"FROM lots_all WHERE {market.AuctionRecords.SOLD_SQL} AND price_usd >= ? "
                f"AND (sale_date >= date(?, '-{LOT_DAYS} day'){historical})",
                (MIN_USD, latest)):
            if market.not_art_sale(sale):
                continue
            at = market.attribute(a, t)
            if not at:
                continue
            out.append([at[0], at[1][:90], h, d, round(pn or 0), c, round(pu), BASIS.get(b, "U"), loc or ""])
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='kr_lots'").fetchone():
            for a, t, h, d, p, sale in con.execute(
                    "SELECT artist, title, house, sale_date, price_krw, sale_name FROM kr_lots WHERE sold=1 AND price_krw >= 1000000"):
                if market.not_art_sale(sale) or market.JEWEL.search(f"{a or ''} {t or ''}"):
                    continue
                out.append([a or "작가 미상", (t or "")[:90], h, d, round(p), "KRW", None, "H", "서울"])
    finally:
        con.close()
    out.sort(key=lambda r: r[3], reverse=True)
    return out


def _aliases(con: sqlite3.Connection, lots: List[list]) -> Dict[str, List[str]]:
    """Korean person names whose Latin aliases appear as lot artists."""
    latin = {r[0].lower() for r in lots if r[0] and not HANGUL.search(r[0])}
    out: Dict[str, set] = {}
    rows = con.execute("SELECT a.entity_id, a.name FROM aliases a JOIN entities e USING(entity_id) WHERE e.entity_type='person'").fetchall()
    by: Dict[str, List[str]] = {}
    for eid, name in rows:
        by.setdefault(eid, []).append(name)
    for names in by.values():
        ko = [n for n in names if HANGUL.search(n) and len(n) <= 6]
        lat = sorted({n.lower() for n in names if n.lower() in latin})
        for k in ko:
            if lat:
                out.setdefault(k.replace(" ", ""), set()).update(lat)
    # Search spellings only, not a merge of source-local artist entities.
    curated = market.WATCH.get("KR", []) + market.WATCH.get("JP", []) + [
        ("호크니", "David Hockney"), ("데이비드 호크니", "David Hockney"),
        ("피카소", "Pablo Picasso"), ("파블로 피카소", "Pablo Picasso"),
        ("자코메티", "Alberto Giacometti"), ("알베르토 자코메티", "Alberto Giacometti"),
        ("베이컨", "Francis Bacon"), ("프랜시스 베이컨", "Francis Bacon"),
        ("로스코", "Mark Rothko"), ("마크 로스코", "Mark Rothko"),
        ("모네", "Claude Monet"), ("클로드 모네", "Claude Monet"),
        ("리히터", "Gerhard Richter"), ("게르하르트 리히터", "Gerhard Richter"),
        ("워홀", "Andy Warhol"), ("앤디 워홀", "Andy Warhol"),
        ("바스키아", "Jean-Michel Basquiat"), ("장미셸 바스키아", "Jean-Michel Basquiat"),
        ("바스키아", "Jeanmichel Basquiat"), ("장미셸 바스키아", "Jeanmichel Basquiat"),
        ("요시토모 나라", "Yoshitomo Nara"),
    ]
    for ko, la in curated:
        out.setdefault(ko.replace(" ", ""), set()).add(la.lower())
    return {k: sorted(v) for k, v in out.items()}


def build(con: sqlite3.Connection, pages: Dict[str, dict], asof: str) -> dict:
    lots = _lots()
    return dict(asof=asof, min_usd=MIN_USD, lot_days=LOT_DAYS, docs=_docs(pages), lots=lots, aliases=_aliases(con, lots))


def write(con: sqlite3.Connection, pages: Dict[str, dict], asof: str, out: Path) -> int:
    idx = build(con, pages, asof)
    out.write_text(json.dumps(idx, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(idx["docs"]) + len(idx["lots"])
