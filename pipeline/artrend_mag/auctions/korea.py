"""Korean auction houses: Seoul Auction (서울옥션), K Auction (케이옥션), I Auction (아이옥션).

Endpoints and gotchas: knowledge/06_price_data_sources_access_methods.md (sections 3, 4, 4b).

* Seoul Auction: sale list `POST /api/auction/results` (body {from, rows, sale_kind_cd, find_word}; the knowledge
  doc's {page,size} body silently returns the HTML app shell). main/plan sales: hammer from `live/list`
  (MAX_BID_PRICE, sold lots only) + full catalogue from `online/sales/{n}/lots` (unsold lots, offered count).
  online sales: the online endpoint alone (SOLD_YN / LAST_PRICE).
* K Auction: Premium (kind 2) and Weekly (kind 4) online sales expose the final bid as `price_max` (bid_cnt > 0)
  and only list sold lots. Major (kind 1, in-room) hammer prices (`price_hammer`) are returned as 0 without a
  member login, so Major sales are skipped rather than emitted without prices.
* I Auction: offline (현장) sales via server-rendered HTML. insaauction.com/robots.txt disallows this crawler's
  user agent, so the Fetcher raises Blocked and the house is recorded in SKIPPED; online I-Contact results are
  login-gated and never attempted.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Dict, Iterator, List, Optional

from bs4 import BeautifulSoup

from ..http import Blocked, FetchError
from . import lot

HOUSES = ("서울옥션", "케이옥션", "아이옥션")
HOUSE = "서울옥션"  # contract attribute; harvest() below yields all three houses

# (house, reason) for every house / sale skipped in the latest harvest() call.
SKIPPED: List[tuple] = []

KST_OFFSET = dt.timedelta(hours=9)
SA = "https://www.seoulauction.com/api/auction"
KA = "https://www.k-auction.com/api/Auction"
IA = "https://www.insaauction.com/auction"
PAGE_ROWS = 40


# ---------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------
def _json(resp):
    try:
        return resp.json()
    except ValueError:
        raise FetchError("non-JSON response (HTML app shell?): " + resp.url)


def _unwrap(v, key="ko"):
    """Seoul Auction i18n fields are dicts on some endpoints and JSON-encoded strings on others."""
    if isinstance(v, str) and v.strip().startswith("{"):
        try:
            v = json.loads(v)
        except ValueError:
            return v.strip()
    if isinstance(v, dict):
        return (v.get(key) or v.get("ko") or v.get("en") or "") if key else v
    return (v or "").strip() if isinstance(v, str) else (v or "")


def _krw(v) -> Optional[float]:
    v = _unwrap(v, None)
    if isinstance(v, dict):
        v = v.get("KRW")
    try:
        n = float(v) if v else 0.0
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _pos(v) -> Optional[float]:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _in_window(d: Optional[str], since: dt.date, until: dt.date) -> bool:
    if not d:
        return False
    try:
        day = dt.date.fromisoformat(d)
    except ValueError:
        return False
    return since <= day <= until


def _skip(house: str, reason: str) -> None:
    SKIPPED.append((house, reason))


# ---------------------------------------------------------------------------------------------------
# Seoul Auction
# ---------------------------------------------------------------------------------------------------
def _sa_sale_date(s: dict) -> Optional[str]:
    end = s.get("END_DT")
    if end:  # UTC timestamp -> KST day
        try:
            t = dt.datetime.fromisoformat(str(end).replace("Z", "+00:00")[:19]) + KST_OFFSET
            return t.date().isoformat()
        except ValueError:
            pass
    return None  # no END_DT -> sale not finished


def _sa_sales(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    start = 0
    while True:
        body = {"from": start, "rows": PAGE_ROWS, "sale_kind_cd": "", "find_word": ""}
        data = _json(f.post(SA + "/results", body)).get("data") or {}
        page = data.get("list") or []
        if not page:
            return
        dates = []
        for s in page:
            date = _sa_sale_date(s)
            if date:
                dates.append(date)
            if _in_window(date, since, until):
                s["_date"] = date
                yield s
        start += len(page)
        total = data.get("cnt") or 0
        # the list is ordered by end date descending: stop once a whole page ended before `since`
        if start >= total or (dates and max(dates) < since.isoformat()):
            return


def _sa_location(s: dict) -> str:
    if s.get("SALE_KIND_CD") == "hongkong":
        return "홍콩"
    place = _unwrap(s.get("PLACE_JSON"))
    if "홍콩" in place or "Hong Kong" in _unwrap(s.get("PLACE_JSON"), "en"):
        return "홍콩"
    if "부산" in place:
        return "부산"
    return "서울"


def _sa_rows(f, s: dict) -> Iterator[dict]:
    no = s["SALE_NO"]
    kind = s.get("SALE_KIND_CD")
    title = _unwrap(s.get("TITLE_JSON")) or _unwrap(s.get("TITLE_JSON"), "en")
    th = str(s.get("SALE_TH") or "").strip()
    name = ("제" + th + "회 " + title) if th else title
    base = dict(house="서울옥션", sale_id="SA-" + str(no), sale_name=name, location=_sa_location(s),
                sale_date=s["_date"], currency="KRW", price_basis="hammer",
                url="https://www.seoulauction.com/" + ("online" if kind == "online" else "live") + "/auction/" + str(no))
    live: Dict[int, float] = {}
    live_items: Dict[int, dict] = {}
    if kind in ("main", "plan"):
        d = _json(f.get(SA + "/live/list/" + str(no), params={"page": 1, "size": 1000, "sortBy": "LOTAS"}))
        for x in (d.get("data") or {}).get("list") or []:
            p = _pos(_unwrap(x.get("MAX_BID_PRICE"), None))
            if p:
                live[x["LOT_NO"]] = p
            live_items[x["LOT_NO"]] = x
    d = _json(f.get(SA + "/online/sales/" + str(no) + "/lots", params={"page": 1, "size": 1000, "sortBy": "LOTAS"}))
    catalogue = (d.get("data") or {}).get("list") or []
    rows = []
    if catalogue:
        for x in catalogue:
            n = x.get("LOT_NO")
            if kind in ("main", "plan"):
                price = live.get(n)
            else:
                price = _krw(x.get("LAST_PRICE")) if str(x.get("SOLD_YN", "")).upper() == "Y" else None
            rows.append((x, price, x.get("TITLE_JSON"), x.get("MATE_NM_EN") or x.get("MATE_NM")))
        if kind in ("main", "plan"):  # sold lots the catalogue lacks (should not happen) keep the live data
            seen = {x.get("LOT_NO") for x in catalogue}
            for n, x in live_items.items():
                if n not in seen and n in live:
                    rows.append((x, live[n], x.get("LOT_TITLE_JSON"), _unwrap(x.get("MATE_CD"), "en")))
    else:
        for n, x in live_items.items():
            rows.append((x, live.get(n), x.get("LOT_TITLE_JSON"), _unwrap(x.get("MATE_CD"), "en")))
    sold_n = sum(1 for r in rows if r[1])
    for x, price, ttl, medium in rows:
        yield lot(**base, lot_number=str(x.get("LOT_NO")),
                  artist=_unwrap(x.get("ARTIST_NAME_JSON")) or _unwrap(x.get("ARTIST_NAME_JSON"), "en") or None,
                  title=(_unwrap(ttl) or _unwrap(ttl, "en") or None),
                  medium=(str(medium).strip() or None) if medium else None,
                  est_low=_krw(x.get("EXPE_PRICE_FROM_JSON")), est_high=_krw(x.get("EXPE_PRICE_TO_JSON")),
                  price=price, status="sold" if price else "unsold",
                  sale_sold_n=sold_n, sale_offered_n=len(rows))


def seoul(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    for s in _sa_sales(f, since, until):
        try:
            yield from _sa_rows(f, s)
        except (Blocked, FetchError) as e:
            _skip("서울옥션", "sale " + str(s.get("SALE_NO")) + ": " + str(e))


# ---------------------------------------------------------------------------------------------------
# K Auction
# ---------------------------------------------------------------------------------------------------
# Major (kind 1) is deliberately absent: its hammer prices need a member login (price_hammer == 0 anonymously).
KA_KINDS = (("Premium", 2), ("Weekly", 4))


def _ka_sales(f, kind: str, since: dt.date, until: dt.date) -> Iterator[dict]:
    page = 1
    while True:
        data = _json(f.post(KA + "/Schedule/" + kind, {"page": page})).get("data") or []
        if not data:
            return
        ends = []
        for s in data:
            date = str(s.get("auc_end_date") or "")[:10]
            if date > "1900":
                ends.append(date)
            if _in_window(date, since, until):
                s["_date"] = date
                yield s
        total = data[0].get("total_count") or 0
        if (total and page * len(data) >= total) or (ends and max(ends) < since.isoformat()):
            return
        page += 1


def k_auction(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    for kind, code in KA_KINDS:
        for s in _ka_sales(f, kind, since, until):
            num = s["auc_num"]
            try:
                lots = _json(f.post(KA + "/" + str(code) + "/" + str(num), {"page_size": 1000})).get("data") or []
            except (Blocked, FetchError) as e:
                _skip("케이옥션", kind + " " + str(num) + ": " + str(e))
                continue
            for x in lots:
                price = _pos(x.get("price_max")) if (x.get("bid_cnt") or 0) > 0 else None
                if not price:
                    continue  # no public final bid
                yield lot(house="케이옥션", sale_id="KA-" + str(code) + "-" + str(num),
                          sale_name=s.get("auc_title_kr") or s.get("auc_title_en") or s.get("auc_title"),
                          location="서울", sale_date=s["_date"], lot_number=str(x.get("lot_num")),
                          artist=x.get("artist_name") or None, title=x.get("title") or None,
                          medium=x.get("material") or None,
                          est_low=_pos(x.get("price_estimated_low")), est_high=_pos(x.get("price_estimated_high")),
                          currency=x.get("currency") or "KRW", price=price, price_basis="hammer", status="sold",
                          url="https://www.k-auction.com/Auction/" + kind + "/" + str(num),
                          sale_sold_n=x.get("total_count"), sale_offered_n=x.get("total_lot_count"))


# ---------------------------------------------------------------------------------------------------
# I Auction (offline sales only)
# ---------------------------------------------------------------------------------------------------
_IA_SALE = re.compile(r'auction_code=([A-Za-z0-9]+)">([^<]+)</a></li>\s*<li><p>([^<]+)</p>(?:</li>\s*<li><p>([^<]*)</p>)?')
_IA_DATE = re.compile(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})")
_IA_NUM = re.compile(r"[\d,]+")


def _ia_sales(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    html = f.get(IA + "/offline_past_list_all.html").text
    for code, title, when, place in _IA_SALE.findall(html):
        m = _IA_DATE.search(when)
        if not m:
            continue
        date = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if since <= date <= until:
            yield {"code": code, "name": re.sub(r"\s+", " ", title).strip(), "date": date.isoformat(),
                   "place": (place or "").strip()}


def _ia_int(text: str) -> Optional[float]:
    m = _IA_NUM.search(text or "")
    return _pos(m.group(0).replace(",", "")) if m else None


_IA_LOT = re.compile(r'<div class="lot">\s*<strong>(\d+)</strong>')
_IA_EST = re.compile(r"추정가.*?<p>\s*([\d,]+)\s*~\s*([\d,]+)\s*</p>", re.S)
_IA_PRICE = re.compile(r'class="price">\s*([\d,]+)\s*<')


def _ia_tile(html: str) -> Dict[str, dict]:
    """Tile view: per lot the estimate and either the hammer price or the literal 유찰 (unsold)."""
    out: Dict[str, dict] = {}
    marks = list(_IA_LOT.finditer(html))
    for i, m in enumerate(marks):
        block = html[m.start(): marks[i + 1].start() if i + 1 < len(marks) else len(html)]
        est = _IA_EST.search(block)
        pr = _IA_PRICE.search(block)
        out[m.group(1)] = {"est_low": _ia_int(est.group(1)) if est else None,
                           "est_high": _ia_int(est.group(2)) if est else None,
                           "price": _ia_int(pr.group(1)) if pr else None}
    return out


def _ia_list(html: str) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    soup = BeautifulSoup(html, "html.parser")
    for sec in soup.select("div.section"):
        strong = sec.select_one(".lot strong")
        m = re.search(r"\d+", strong.get_text()) if strong is not None else None
        if not m:
            continue
        names = sec.select(".name")
        artist_el = names[0] if names else None
        artist = None
        if artist_el is not None:
            ko = artist_el.select_one(".k")
            en = artist_el.select_one(".e")
            artist = ((ko.get_text(" ", strip=True) if ko is not None else "")
                      or (en.get_text(" ", strip=True) if en is not None else "")
                      or artist_el.get_text(" ", strip=True)) or None
        title = names[1].get_text(" ", strip=True) if len(names) > 1 else None
        mat = sec.select_one(".imgInfo ul li")
        out[str(int(m.group(0)))] = {"artist": artist, "title": title or None,
                                     "medium": mat.get_text(" ", strip=True) if mat is not None else None}
    return out


def i_auction(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    try:
        sales = list(_ia_sales(f, since, until))
    except Blocked as e:
        _skip("아이옥션", str(e))
        return
    for s in sales:
        url = IA + "/offline_past_list.html"
        q = {"auction_code": s["code"], "list_scale": 999, "sort": "lot_a"}
        try:
            tile = _ia_tile(f.get(url, params=dict(q, view="tile")).text)
            full = _ia_list(f.get(url, params=dict(q, view="list")).text)
        except (Blocked, FetchError) as e:
            _skip("아이옥션", s["code"] + ": " + str(e))
            continue
        sold_n = sum(1 for t in tile.values() if t["price"])
        for num in sorted(tile, key=int):
            t = tile[num]
            info = full.get(str(int(num)), {})
            title = info.get("title")
            yield lot(house="아이옥션", sale_id="IA-" + s["code"], sale_name=s["name"], location="서울",
                      sale_date=s["date"], lot_number=num, artist=info.get("artist"), title=title,
                      medium=info.get("medium"), est_low=t["est_low"], est_high=t["est_high"], currency="KRW",
                      price=t["price"], price_basis="hammer", status="sold" if t["price"] else "unsold",
                      url=url + "?auction_code=" + s["code"], sale_sold_n=sold_n, sale_offered_n=len(tile))


# ---------------------------------------------------------------------------------------------------
def harvest(f, since: dt.date, until: dt.date) -> Iterator[dict]:
    """Rows of all three houses; a blocked/failed house is recorded in SKIPPED and does not stop the others."""
    del SKIPPED[:]
    for name, fn in zip(HOUSES, (seoul, k_auction, i_auction)):
        try:
            yield from fn(f, since, until)
        except (Blocked, FetchError) as e:
            _skip(name, str(e))
