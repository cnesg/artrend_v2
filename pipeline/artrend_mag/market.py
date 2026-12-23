"""The Market board: what sold, what is coming up and for how much, who is buying for museums.

Only published figures are used, never estimates of our own:
- reported results: prices named in auction headlines (the week's market stories, every outlet the edition reads).
  Seoul Auction's and K Auction's sites forbid crawling, so their sales reach the board through the press.
- auction records: the project's normalised lot table (db/auction_normalized.sqlite), sold lots with a comparable
  price only for summaries, plus separately sampled public lot records with their stored status and price basis.
- museum acquisitions: collection records (MoMA) and acquisition headlines.
- market reports: official surveys (KAMS 미술시장조사, Art Basel/UBS, ...).
A price is a market signal, not a judgement of the work.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
import statistics
from pathlib import Path
from typing import Dict, List, Optional

AUCTION_DB = Path(__file__).resolve().parents[1] / "db" / "auction_normalized.sqlite"

HOUSES = [
    ("서울옥션", r"서울옥션|Seoul Auction"), ("케이옥션", r"케이옥션|\bK[ -]?Auction\b"), ("마이아트옥션", r"마이아트옥션"),
    ("소더비", r"소더비|Sotheby|サザビーズ"), ("크리스티", r"크리스티|Christie|クリスティーズ"), ("필립스", r"필립스옥션|필립스|Phillips|フィリップス"),
    ("본햄스", r"본햄스|Bonhams"), ("폴리옥션", r"폴리옥션|Poly Auction"), ("아르퀴리알", r"Artcurial"), ("도로테움", r"Dorotheum"),
    ("SBI 아트옥션", r"SBI ?アートオークション|SBI Art Auction"), ("毎日オークション", r"毎日オークション|Mainichi Auction"),
    ("シンワ", r"シンワ|Shinwa"), ("헤리티지", r"Heritage Auctions"),
    ("라베넬", r"라베넬|Ravenel|羅芙奧"), ("케테러", r"Ketterer"), ("렘페르츠", r"Lempertz"), ("그리제바흐", r"Grisebach"),
    ("부코스키", r"Bukowskis"), ("브룬 라스무센", r"Bruun Rasmussen"), ("피아사", r"Piasa\b|PIASA"), ("헤펠", r"Heffel"),
    ("라이트", r"Wright(?:20| auction)"), ("도이처앤해킷", r"Deutscher and Hackett|Deutscher & Hackett"),
]
AUCTION_WORD = re.compile(r"경매|낙찰|옥션|auction|sale|sold|lot\b|オークション|落札|enchères|vente|Auktion|versteiger|asta", re.I)
NOT_ART = re.compile(r"재건축|아파트|공사비|수주|분양|매출 기록|원데이 방송|부동산|압류재산|체납자|골드바|명품|롤렉스|시계 경매|watch|wine|whisky|"
                     r"handbag|bags\b|rolex|자동차|car auction|토지|주식|코인|다이아|diamond|jewel|보석|necklace|jadeite|bracelet|earring|Louis Vuitton|Birkin|에르메스 백", re.I)
SOLD = re.compile(r"낙찰|팔렸|판매됐|거래됐|sold|fetche[sd]|achieve[sd]?|realis|set a record|落札|adjugé|zugeschlagen|versteigert für", re.I)
COMING = re.compile(r"추정가|예상가|시작가|부터|출품|나온다|선보|estimate|could fetch|expected|to offer|headed to|heads to|will offer|"
                    r"予想|出品|estimation|Schätz", re.I)
TOTAL = re.compile(r"낙찰총액|낙찰률|규모|총액|매출|영업익|영업이익|실적|흑자|분기|week of sales|sales total|total of|turnover|totaled|売上|総額", re.I)

_KO_EOK = re.compile(r"(?:(\d+)\s*천\s*)?(\d[\d,]*(?:\.\d+)?)?\s*억(?:\s*(\d[\d,]*)\s*만)?\s*원?")
_KO_MAN = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*만\s*원")
_JA = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*億(?:\s*(\d[\d,]*)\s*万)?\s*円|(\d[\d,]*(?:\.\d+)?)\s*万\s*円")
_LATIN = re.compile(r"(HK\$|US\$|S\$|\$|£|€|¥)\s?(\d[\d,]*(?:\.\d+)?)\s?(bn|billion|m\b|million|mn|k\b)?", re.I)
_LATIN_SUFFIX = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s?(millions?|Millionen|Mio\.?|milioni|milliards?)\s?(?:d['’]euros|euros?|€|Euro|de dollars|dollars|\$)", re.I)


def _num(s: Optional[str]) -> float:
    return float(s.replace(",", "")) if s else 0.0


TARGET = re.compile(r"\s*(?:원\s*)?(?:돌파|목표|가시권|넘보|도전|기대|target)")


def parse_price(title: str, krw_per: Dict[str, float], first: bool = False) -> Optional[dict]:
    """The largest (or, with `first`, the leading) money figure in a headline, as written and in KRW (for ordering only)."""
    best = None

    def take(text, cur, amount):
        nonlocal best
        if amount <= 0 or cur not in krw_per:
            return
        krw = amount * krw_per[cur]
        pos = title.find(text)
        if TARGET.match(title, pos + len(text)):  # '연간 1000억 돌파 가시권': a goal, not a figure the sale made
            return
        if best is None or (pos < best["pos"] if first else krw > best["krw"]):
            best = dict(text=text.strip(), currency=cur, amount=amount, krw=krw, pos=pos)

    for m in _KO_EOK.finditer(title):
        if not (m.group(1) or m.group(2)):
            continue
        eok = _num(m.group(1)) * 1000 + _num(m.group(2))
        take(m.group(0), "KRW", eok * 1e8 + _num(m.group(3)) * 1e4)
    for m in _KO_MAN.finditer(title):
        if "억" not in title[max(0, m.start() - 4):m.start()]:
            take(m.group(0), "KRW", _num(m.group(1)) * 1e4)
    for m in _JA.finditer(title):
        if m.group(3):
            take(m.group(0), "JPY", _num(m.group(3)) * 1e4)
        else:
            take(m.group(0), "JPY", _num(m.group(1)) * 1e8 + _num(m.group(2)) * 1e4)
    sym = {"HK$": "HKD", "US$": "USD", "S$": "SGD", "$": "USD", "£": "GBP", "€": "EUR", "¥": "JPY"}
    mult = {"bn": 1e9, "billion": 1e9, "m": 1e6, "million": 1e6, "mn": 1e6, "k": 1e3}
    for m in _LATIN.finditer(title):
        take(m.group(0), sym[m.group(1).upper() if m.group(1).upper() in sym else m.group(1)],
             _num(m.group(2)) * mult.get((m.group(3) or "").lower(), 1))
    for m in _LATIN_SUFFIX.finditer(title):
        word = m.group(2).lower()
        cur = "USD" if "dollar" in m.group(0).lower() or "$" in m.group(0) else "EUR"
        take(m.group(0), cur, _num(m.group(1)) * (1e9 if word.startswith("milliard") else 1e6))
    if best and best["currency"] == "KRW" and best["amount"] < 1e7:  # under 10 million won is a ticket, not a lot
        return None
    if best:
        best.pop("pos")
    return best


def house_of(title: str) -> Optional[str]:
    return next((name for name, pat in HOUSES if re.search(pat, title or "", re.I)), None)


# Not a sale: company accounts, disputes and lawsuits about a lot, a house's annual target.
OFF_SALE = re.compile(r"영업이익|영업손실|매출|흑자|적자|실적|주가|주식|stolen|heist|도난", re.I)
# A lot under challenge (restitution, lawsuit, forgery claim) before or after its sale.
DISPUTE = re.compile(r"공방|소송|분쟁|위작|반환 청구|challeng|claim|restitution|lawsuit|sues|forgery|disputa|Streit|訴訟|返還", re.I)
COMING_WORD = re.compile(COMING.pattern + r"|연다|개최|열린다|앞두|예정|\d+월 ?\d+일|\d+일 [가-힣]+ 경매|규모|맞붙|나선다|선보인다|프리뷰|preview|upcoming|this week|will|to sell|開催|予定", re.I)
RESULT_WORD = re.compile(SOLD.pattern + r"|낙찰총액|낙찰률|sell-through|results?\b|総額", re.I)


def kind_of(title: str) -> Optional[str]:
    """'경매 예정' (a sale announced, with its estimates) or '낙찰 결과' (what a sale made); None when the headline is neither."""
    if OFF_SALE.search(title):
        return None
    if DISPUTE.search(title):
        return "경매 쟁점"
    if COMING_WORD.search(title) and not re.search(r"낙찰됐|낙찰돼|팔렸|sold for|fetched|realised", title, re.I):
        return "경매 예정"
    if RESULT_WORD.search(title):
        return "낙찰 결과"
    return None


def reported(rows: List[dict], krw_per: Dict[str, float], limit: int = 12) -> List[dict]:
    """Market headlines that name a house and a figure, one per story, largest figure first within each kind."""
    out = []
    for r in rows:
        titles = [r.get("title") or ""] + [s.get("title") or "" for s in r.get("sources") or []]
        text = " ".join(titles)
        if NOT_ART.search(text) or not AUCTION_WORD.search(text):
            continue
        house = next((h for h in (house_of(t) for t in titles) if h), None)
        priced = [(t, p) for t, p in ((t, parse_price(t, krw_per)) for t in titles) if p]
        # the story's own headline speaks for it; another outlet's wording can turn a goal into a result
        t = titles[0]
        p = parse_price(t, krw_per) or (max(priced, key=lambda x: x[1]["krw"])[1] if priced and kind_of(max(priced, key=lambda x: x[1]["krw"])[0]) == kind_of(t) else None)
        kind = kind_of(t)
        # a headline without a house still counts when it names the sale's money ('$2.4bn week of sales')
        if not kind or not (house or p):
            continue
        if kind == "경매 예정":  # '28억부터', '126억 규모': the sale's own figure leads the headline
            p = parse_price(t, krw_per, first=True)
        out.append(dict(title=t, title_ko=r.get("title_ko") if t == r.get("title") else None, url=r.get("url"), date=r.get("date"),
                        house=house, kind=kind, price=p["text"] if p else None, krw=round(p["krw"]) if p else None,
                        n_outlets=r.get("n_outlets") or 1))
    order = {"낙찰 결과": 0, "경매 예정": 1, "경매 쟁점": 2}
    out.sort(key=lambda x: (x["date"] or "", x["krw"] or 0), reverse=True)  # newest first within each kind
    out.sort(key=lambda x: order[x["kind"]])
    return out[:limit]


def krw_rates(con: sqlite3.Connection) -> Dict[str, float]:
    """KRW per unit from the latest ECB cross rates already in the DB."""
    rows = con.execute("SELECT quote, rate FROM fx_rates WHERE base='EUR' AND rate_date=(SELECT MAX(rate_date) FROM fx_rates "
                       "WHERE base='EUR' AND quote='KRW')").fetchall()
    eur = {q: r for q, r in rows}
    if "KRW" not in eur:
        return {"KRW": 1.0}
    k = eur["KRW"]
    out = {"KRW": 1.0, "EUR": k}
    for q in ("USD", "GBP", "JPY", "HKD", "SGD", "CNY", "CHF"):
        if eur.get(q):
            out[q] = k / eur[q]
    return out


# -- auction records ------------------------------------------------------------------------------------------------
REGION_LABEL = {"KR": "아시아 경매장(홍콩·상하이·베이징 등)", "JP": "아시아 경매장(홍콩·상하이·베이징 등)",
                "AMERICAS": "미주 경매장(뉴욕 등)", "EUROPE": "유럽 경매장(런던·파리 등)"}
REGION_LOC = {
    "KR": r"hong kong|seoul|korea|cn|china|beijing|shanghai|taipei|taiwan|singapore",
    "JP": r"hong kong|japan|tokyo|osaka|cn|china|beijing|shanghai|taipei|taiwan|singapore",
    "AMERICAS": r"new york|united states|us\b|usa|los angeles|chicago|toronto|vancouver|montreal|calgary|canada",
    "EUROPE": r"london|paris|united kingdom|gb|france|fr\b|geneva|zurich|cologne|köln|berlin|munich|münchen|hamburg|düsseldorf|"
              r"milan|vienna|amsterdam|brussels|bruxelles|monaco|stockholm|copenhagen|lyngby|helsinki|oslo",
}


# Art sales only: the lot table also holds wine, jewellery, watches, cars, carpets and furniture sales.
ART_SALE = re.compile(r"\bart\b|arts\b|painting|pictures|prints|multiples|photograph|contemporary|modern|impressionist|old master|"
                      r"drawings|sculpture|editions|surreal|post-war|20th|21st|書画|书画|油画|当代|現代|现代|艺术|藝術|绘画|繪畫|"
                      r"tableaux|peinture|dessins|Kunst|Gemälde|pittura|미술|근현대|컨템포러리", re.I)
NOT_ART_SALE = re.compile(r"wine|whisk|spirits|cellar|茅台|酒|jewel|watch|handbag|bags|carpet|rug|furniture|motor|\bcars?\b|coins?|stamps|"
                          r"books|manuscript|签名|簽名|文房|杂项|雜項|随心拍|義品|义品|cigar|茶|玉器|翡翠|珠宝|珠寶|钟表|鐘錶|名表|邮票|钱币|"
                          r"ceramics|porcelain|瓷|古董|antiquities|asian art|chinese works of art|americana|silver|clocks|arms|armour|"
                          r"natural history|collectibles|travel|exploration|contents of|house sale|history|documents|bordeaux|burgundy|domaine|romanée|château|cognac|champagne|swords|samurai|classics|국세청|압류|memorabilia|sports|toys|fashion|luxury|design|interiors|decorative", re.I)
# Where each edition's buyers look: its own salerooms, plus the artists of its own scene sold anywhere.
LOT_ARTISTS = {"KR": "KR", "JP": "JP"}

# 'Modern Art & Design' (Bukowskis), 'Art + Design' (Piasa): an art sale that also sells design, not a design sale
ART_AND_DESIGN = re.compile(r"\bart\s*(?:&|\+|and|och|og|et|und)\s*design|design\s*(?:&|\+|and)\s*art\b", re.I)


def not_art_sale(name: Optional[str]) -> bool:
    return bool(NOT_ART_SALE.search(ART_AND_DESIGN.sub(" art ", name or "")))


# Objects inside art sales that are not pictures or sculpture by a named hand (jade, jewellery, porcelain vessels).
NOT_ART_LOT = re.compile(r"翡翠|项链|項鍊|钻石|鑽石|宝石|寶石|手镯|手鐲|玉|青花|粉彩|釉|窑|窯|罐|碗|瓶|盘|盤|炉|爐|jar\b|vase|bowl|dish|"
                         r"porcelain|celadon|necklace|bracelet|ring\b|brooch", re.I)
# Chinese catalogues put the artist in the title: '张大千 1899-1983 五亭山色图'
CN_ARTIST = re.compile(r"^\s*([\u4e00-\u9fff]{2,4})\s*[（(]?\s*\d{4}\s*[-–～~]\s*\d{4}\s*[)）]?\s*(.*)$")


JEWEL = re.compile(r"翡翠|项链|項鍊|钻石|鑽石|宝石|寶石|手镯|手鐲|腕表|手表|名表|理查德米勒|百达翡丽|劳力士|watch|necklace|bracelet|\bring\b|"
                   r"brooch|earring|jadeite|diamond|목걸이|반지|귀걸이|팔찌|시계|다이아|롤렉스|까르띠에|에르메스|샤넬|Rolex|Cartier|Hermès|Patek", re.I)


# Catalogue titles often trail the measurements: 'Figures with Blossoms 64 3/4 x 23 3/4 in. (169.6 x 60.3 cm.)'
DIMENSIONS = re.compile(r"\s+(?:\d[\d\s/.,]*\s*(?:x|×)\s*\d[\d\s/.,]*\s*(?:in\.?|cm\.?)|\d[\d\s/.]*\s*in\. high|\(\d[\d\s.,]*\s*(?:x|×)).*$", re.I)


def attribute(artist: Optional[str], title: Optional[str]) -> Optional[tuple]:
    """(artist, title) of a picture or sculpture lot, or None for jewellery, watches, vessels and other objects."""
    a, t = artist, title
    if re.match(r"(?:An?|The|Pair|Two|Set)\s", a or ""):  # unattributed lots carry their description in the artist field
        a, t = None, a
    m = CN_ARTIST.match(t or "") if not a else None
    if m:
        a, t = m.group(1), m.group(2)
    text = f"{a or ''} {t or ''}"
    if NOT_ART.search(text) or JEWEL.search(text) or (not a and NOT_ART_LOT.search(t or "")):
        return None
    return (clean_artist(a) if a else "작가 미상", DIMENSIONS.sub("", t or "").strip())


def art_sale(name: str) -> bool:
    return bool(ART_SALE.search(name or "")) and not not_art_sale(name)


def _estimate(low: Optional[float], high: Optional[float]) -> Optional[list]:
    return [low, high] if low is not None or high is not None else None


def _public_sample(rows: List[dict], limit: int) -> List[dict]:
    """Recent examples, reserving half the bounded sample for records not explicitly marked sold."""
    if limit <= 0:
        return []
    recent = lambda r: r["date"] or ""
    sold = sorted((r for r in rows if r["status"] == "sold"), key=recent, reverse=True)
    other = sorted((r for r in rows if r["status"] != "sold"), key=recent, reverse=True)
    n_sold, n_other = (limit + 1) // 2, limit // 2
    out = sold[:n_sold] + other[:n_other]
    rest = sorted(sold[n_sold:] + other[n_other:], key=recent, reverse=True)
    return sorted(out + rest[:limit - len(out)], key=recent, reverse=True)


class AuctionRecords:
    def __init__(self, path: Path = AUCTION_DB):
        self.con = None
        if path.exists():
            self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            self.con.create_function("regexp", 2, lambda p, s: bool(re.search(p, s or "", re.I)))
            self.latest, self.latest_public = self.con.execute(
                "SELECT MAX(CASE WHEN status='sold' THEN sale_date END), MAX(sale_date) FROM lots_all").fetchone()

    SOLD_SQL = ("status='sold' AND price_usd > 0 AND price_comparability='comparable_within_basis'")

    def _art_sales(self, region: str, since: str) -> List[tuple]:
        """(house, sale_name, location) of art sales in the edition's salerooms since `since`: named as art, or a
        single-owner sale whose lots mostly carry an artist's name ('Masterpieces: The Private Collection of ...')."""
        rows = self.con.execute(
            "SELECT house, sale_name, location, avg(artist_raw IS NOT NULL AND artist_raw != '' AND artist_raw NOT REGEXP '^(An?|The|Pair|Two|Set) ') "
            "FROM lots_all WHERE sale_date >= ? AND location REGEXP ? GROUP BY house, sale_name, location",
            (since, REGION_LOC[region])).fetchall()
        return [r[:3] for r in rows if not not_art_sale(r[1]) and (ART_SALE.search(r[1] or "") or (r[3] or 0) >= 0.6)]

    def sales(self, region: str, days: int = 120, limit: int = 40) -> List[dict]:
        """Sale-by-sale results: lots offered and sold, sell-through, total sold (USD) and the top lot.
        A house reusing a sale name ('American Art') months apart is two sales: runs of dates more than a week apart split."""
        if not self.con or not self.latest:
            return []
        since = (dt.date.fromisoformat(self.latest) - dt.timedelta(days=days)).isoformat()
        out = []
        for house, sale, loc in self._art_sales(region, since):
            lots = sorted(self.con.execute(
                "SELECT status, price_usd, artist_raw, title, sale_date, price_basis FROM lots_all "
                "WHERE house=? AND sale_name=? AND location=? AND sale_date >= ?", (house, sale, loc, since)).fetchall(), key=lambda x: x[4])
            runs: List[list] = []
            for x in lots:
                if runs and (dt.date.fromisoformat(x[4]) - dt.date.fromisoformat(runs[-1][-1][4])).days <= 7:
                    runs[-1].append(x)
                else:
                    runs.append([x])
            for run in runs:
                offered = [x for x in run if x[0] in ("sold", "unsold", "bought_in")]
                sold = [x for x in offered if x[0] == "sold" and (x[1] or 0) > 0]
                art = [(x, attribute(x[2], x[3])) for x in sold]
                art = [(x, at) for x, at in art if at]
                if len(offered) < 10 or not art:
                    continue
                top, (top_artist, top_title) = max(art, key=lambda xa: xa[0][1])
                out.append(dict(house=house, sale=sale.strip(), location=loc, start=run[0][4], end=run[-1][4], offered=len(offered),
                                sold=len(sold), rate=round(100 * len(sold) / len(offered)), total_usd=round(sum(x[1] for x in sold)),
                                basis=BASIS_KO.get(top[5], top[5]), top=dict(artist=top_artist, title=top_title[:60], price_usd=round(top[1]))))
        out.sort(key=lambda x: (x["end"], x["total_usd"]), reverse=True)
        return out[:limit]

    def lots(self, region: str, days: int = 120, limit: int = 60, scene_only: bool = False) -> List[dict]:
        """The dearest sold lots of the edition's recent art sales, or (`scene_only`) of its own scene's artists sold anywhere."""
        return self._lots(region, days, limit, scene_only, public=False)

    def public_lots(self, region: str, days: int = 120, limit: int = 60, scene_only: bool = False) -> List[dict]:
        """Recent public examples, not a price-comparable sample or a complete list of results.

        Reserve half the sample for statuses other than sold; use spare places when either group is smaller.
        Scene examples cover 365 days. Missing prices, currency, basis and status remain missing.
        """
        return _public_sample(self._lots(region, days, limit, scene_only, public=True), limit)

    def _lots(self, region: str, days: int, limit: int, scene_only: bool, public: bool) -> List[dict]:
        if not self.con or limit <= 0:
            return []
        latest = self.latest_public if public else self.latest
        if not latest:
            return []
        since = (dt.date.fromisoformat(latest) - dt.timedelta(days=days if not scene_only else 365)).isoformat()
        columns = ("artist_raw, title, house, location, sale_date, price_native, currency, price_usd, price_basis, "
                   "sale_name, artist_key, lot_number, status")
        condition = "1" if public else self.SOLD_SQL
        rows = []
        for house, sale, loc in ([] if scene_only else self._art_sales(region, since)):
            rows += self.con.execute(
                f"SELECT {columns} FROM lots_all WHERE {condition} AND house=? AND sale_name=? AND location=? AND sale_date >= ?",
                (house, sale, loc, since)).fetchall()
        scene = [latin.lower() for _, latin in WATCH.get(LOT_ARTISTS.get(region, ""), [])] if scene_only else []
        if scene:
            q = ",".join("?" * len(scene))
            rows += self.con.execute(
                f"SELECT {columns} FROM lots_all WHERE {condition} AND artist_key IN ({q}) AND sale_date >= ?", (*scene, since)).fetchall()
        seen, selected, counts = set(), [], [0, 0]
        for r in sorted(rows, key=lambda r: r[4] if public else r[7], reverse=True):
            at = attribute(r[0], r[1])
            key = (r[2], r[9], r[3], r[4], r[11], r[10], r[1])
            group = int(r[12] != "sold")
            if not at or key in seen or counts[group] >= limit:
                continue
            seen.add(key)
            counts[group] += 1
            selected.append((r, at))
            if (not public and len(selected) >= limit) or min(counts) >= limit:
                break
        details = self._lot_details([r for r, _ in selected])
        out = []
        for (r, at), detail in zip(selected, details):
            out.append(dict(artist=at[0], title=at[1][:70], house=r[2], sale=r[9], location=r[3],
                            artist_raw=r[0], title_raw=r[1], date=r[4], price_native=r[5], currency=r[6] or None,
                            price_usd=round(r[7]) if r[7] is not None else None,
                            basis=BASIS_KO.get(r[8], r[8]) or None, price_basis=r[8] or None, status=r[12] or None,
                            source=r[2], lot_number=r[11] if r[11] != "" else None,
                            scene=r[10] in scene, **detail))
        return out

    def _lot_details(self, rows: List[tuple]) -> List[dict]:
        """Recover only uniquely identified original records; lots_all omits their catalogue fields."""
        details = [dict(made=None, medium=None, size=None, estimate=None, url=None) for _ in rows]
        identity = ("house", "sale_name", "location", "sale_date", "lot_number", "artist_key", "title", "artist_raw",
                    "status", "price_basis", "price_native")
        where = " AND ".join(f"{column} IS ?" for column in identity)
        targets: Dict[int, List[int]] = {}
        for i, r in enumerate(rows):
            values = (r[2], r[9], r[3], r[4], r[11], r[10], r[1], r[0], r[12], r[8], r[5])
            matches = self.con.execute(f"SELECT source_lot_id FROM normalized_lots WHERE {where} LIMIT 2", values).fetchall()
            if len(matches) == 1:
                targets.setdefault(matches[0][0], []).append(i)
            elif not matches:
                matches = self.con.execute(
                    f"SELECT medium, est_low, est_high, url FROM harvested_lots WHERE {where} AND currency IS ? LIMIT 2",
                    (*values, r[6])).fetchall()
                if len(matches) == 1:
                    medium, low, high, url = matches[0]
                    details[i].update(medium=medium or None, estimate=_estimate(low, high), url=url or None)
        if targets:
            q = ",".join("?" * len(targets))
            originals = {}
            for source_id, low, high, url in self.con.execute(
                    f"SELECT id, est_low, est_high, lot_url FROM raw_lots WHERE id IN ({q}) AND typeof(id)='integer'", tuple(targets)):
                originals[source_id] = None if source_id in originals else (low, high, url)
            for source_id, indices in targets.items():
                original = originals.get(source_id)
                if original is not None:
                    low, high, url = original
                    for i in indices:
                        details[i].update(estimate=_estimate(low, high), url=url or None)
        return details

    def artist(self, names: List[str]) -> Optional[dict]:
        """Sold-lot summary for an artist known by any of `names` (Latin names match the lot table's artist_key)."""
        if not self.con:
            return None
        keys = sorted({re.sub(r"\s+", " ", n.lower()).strip() for n in names if n and re.search(r"[a-z]", n.lower())})
        if not keys:
            return None
        q = ",".join("?" * len(keys))
        rows = self.con.execute(f"SELECT sale_date, price_usd, house, title, price_basis FROM lots_all WHERE {self.SOLD_SQL} "
                                f"AND artist_key IN ({q})", keys).fetchall()
        # Collector "premium" and normalized "hammer_plus_premium" denote the
        # same gross-price basis. Keep source spellings in storage, not separate
        # analytical samples that hide one another's results.
        rows = [(*r[:4], "hammer_plus_premium" if r[4] == "premium" else r[4]) for r in rows]
        # a median only means something within one price basis (hammer vs. with buyer's premium)
        basis = max(sorted({r[4] for r in rows}), key=lambda b: sum(r[4] == b for r in rows)) if rows else None
        rows = [r[:4] for r in rows if r[4] == basis]
        if len(rows) < 3:
            return None
        prices = [p for _, p, _, _ in rows]
        by_year: Dict[str, List[float]] = {}
        for d, p, _, _ in rows:
            by_year.setdefault(d[:4], []).append(p)
        years = sorted(by_year)[-5:]
        top = max(rows, key=lambda r: r[1])
        return dict(n=len(rows), basis=BASIS_KO.get(basis, basis), median_usd=round(statistics.median(prices)), max_usd=round(top[1]), max_date=top[0], max_house=top[2],
                    max_title=(top[3] or "").strip()[:60], last_date=max(d for d, _, _, _ in rows),
                    years=[dict(year=y, n=len(by_year[y]), median_usd=round(statistics.median(by_year[y]))) for y in years])


BASIS_KO = {"hammer": "낙찰가(수수료 제외)", "premium": "수수료 포함가", "buyers_premium": "수수료 포함가",
            "hammer_plus_premium": "수수료 포함가"}


def clean_artist(raw: Optional[str]) -> str:
    s = re.sub(r"\s*\((?:B\.|b\.|born|[^)]*\d{4})[^)]*\)", "", raw or "").strip()
    return s.title() if s.isupper() else s


# Market names for artists whose records the desk follows per edition (lot tables use Latin names).
WATCH = {
    "KR": [("이우환", "Lee Ufan"), ("백남준", "Nam June Paik"), ("박서보", "Park Seobo"), ("서도호", "Do Ho Suh"),
           ("김민정", "Minjung Kim"), ("윤형근", "Yun Hyongkeun"), ("김환기", "Kim Whanki"), ("정상화", "Chung Sanghwa")],
    "JP": [("무라카미 다카시", "Takashi Murakami"), ("쿠사마 야요이", "Yayoi Kusama"), ("나라 요시토모", "Yoshitomo Nara"),
           ("스기모토 히로시", "Hiroshi Sugimoto"), ("후지타 쓰구하루", "Leonard Tsuguharu Foujita"), ("시라가 가즈오", "Kazuo Shiraga"),
           ("나와 고헤이", "Kohei Nawa"), ("다나카 아쓰코", "Atsuko Tanaka")],
}


# -- acquisitions ---------------------------------------------------------------------------------------------------
ACQ = re.compile(r"작품 구입|구입했|매입|구입 선정|소장품으로|기증(?:받|했|한)|acquir|acquisition|gift of|donat|purchase|収蔵|購入|寄贈|acquisit|erwirbt|Ankauf", re.I)
MUSEUM = re.compile(r"미술관|박물관|미술은행|소장품|museum|musée|museo|gallery|tate|moma|met\b|美術館|Museum", re.I)


# How public collections are bought, given and kept: purchases, gifts, purchase-price disclosure, audits, missing works.
COLLECTION = re.compile(r"신규 소장|소장품으로|미술은행|작품 구입|구입가|구입 가격|구입했|매입|기증(?:받|했|한|작|품)|소장품.{0,12}(?:소재|행방|감사|관리|가격)|"
                        r"acquir|acquisition|gift of|donat|purchase|収蔵|購入|寄贈|erwirbt|Ankauf|Schenkung", re.I)
EXHIBIT = re.compile(r"소장품전|소장품으로\s?(?:돌아|본|보는|읽)|만남|기증전|특별전|소장품.{0,3}(?:첫 )?공개|展|exhibition|展覧会", re.I)


def _key(t: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9]", "", t)[:14]


def _anchor(t: str) -> Optional[tuple]:
    """('남원', '5점'): whose works and how many. Two headlines a week apart with the same pair are one story
    ("남원 작가 작품 5점, '미술은행' 입점" and "남원 작가 작품, 국가가 인정했다…신규 소장품에 5점")."""
    place = re.search(r"([가-힣]{2,4}?)(?:시|군|구|도)?\s?(?:출신\s?|지역\s?)?작가", t)
    count = re.search(r"(\d+)\s?점", t)
    return (place.group(1), count.group(1)) if place and count else None


def acquisitions_news(rows: List[dict], limit: int = 10) -> List[dict]:
    """Headlines (`title`, `date`, `url`, optional `title_ko`) about public collections, one per story, widest first."""
    groups: Dict[str, dict] = {}
    for r in rows:
        t = r.get("title") or ""
        if not (COLLECTION.search(t) and MUSEUM.search(t)) or EXHIBIT.search(t) or NOT_ART.search(t) or re.search(r"경매|auction", t, re.I):
            continue
        flat = re.sub(r"[^가-힣A-Za-z0-9]", "", t)
        words = {flat[i:i + 2] for i in range(len(flat) - 1)}
        # same story, other outlet: a third of the title's character pairs shared, within three days
        anchor = _anchor(t)

        def gap(g):
            return abs((dt.date.fromisoformat(g["date"][:10]) - dt.date.fromisoformat((r.get("date") or g["date"])[:10])).days)
        same = next((k for k, g in groups.items()
                     if (len(words & g["words"]) >= 0.3 * min(len(words), len(g["words"])) and gap(g) <= 3)
                     or (anchor and anchor == g["anchor"] and gap(g) <= 10)), None)
        g = groups.setdefault(same or _key(t), dict(words=words, anchor=anchor, title=t, title_ko=r.get("title_ko"), url=r.get("url"),
                                                    date=r.get("date"), n_outlets=0))
        g["n_outlets"] += r.get("n_outlets") or 1
        g["date"] = max(g["date"] or "", r.get("date") or "")
    out = sorted(({k: v for k, v in g.items() if k not in ("words", "anchor")} for g in groups.values()),
                 key=lambda x: (x["date"] or "", x["n_outlets"]), reverse=True)
    return out[:limit]


def _vs(price: float, lo: Optional[float], hi: Optional[float]) -> Optional[str]:
    if not lo or not hi or hi < lo:  # a broken estimate band (K Auction sometimes lists 1 won as the top) says nothing
        return None
    return "추정가 상단 초과" if price > hi else "추정가 하단 미만" if price < lo else "추정가 안"


# -- Korean houses (kr_lots, see auction_kr.py) -----------------------------------------------------------------------
class KoreanRecords:
    def __init__(self, path: Path = AUCTION_DB):
        self.con = None
        if path.exists():
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='kr_lots'").fetchone():
                self.con = con
                self.latest = con.execute("SELECT MAX(sale_date) FROM kr_lots").fetchone()[0]

    def sales(self, limit: int = 30) -> List[dict]:
        if not self.con:
            return []
        out = []
        for house, sale, date, n, sold, total, s_sold, s_off in self.con.execute(
                "SELECT house, sale_name, sale_date, count(*), sum(sold), sum(CASE WHEN sold=1 THEN price_krw END), "
                "max(sale_sold_n), max(sale_offered_n) FROM kr_lots GROUP BY house, sale_name, sale_date ORDER BY sale_date DESC LIMIT ?", (limit * 2,)):
            if not_art_sale(sale):
                continue
            offered, sold_n = (s_off, s_sold) if s_off else (n, sold)  # K Auction lists sold lots only, with the sale's counts
            top = next((x for x in self.con.execute(
                "SELECT artist, title, price_krw FROM kr_lots WHERE house=? AND sale_name=? AND sale_date=? AND sold=1 ORDER BY price_krw DESC",
                (house, sale, date)) if not JEWEL.search(f"{x[0] or ''} {x[1] or ''}")), None)
            out.append(dict(house=house, sale=sale, location="서울", start=date, end=date, offered=offered, sold=sold_n,
                            rate=round(100 * sold_n / offered) if offered else None, total_krw=round(total or 0),
                            total_partial=bool(s_sold and s_sold > sold),
                            top=dict(artist=top[0] or "작가 미상", title=(top[1] or "")[:60], price_krw=round(top[2] or 0)) if top else None))
        return out[:limit]

    def lots(self, limit: int = 60) -> List[dict]:
        return self._lots(limit, public=False)

    def public_lots(self, limit: int = 60) -> List[dict]:
        """Recent 120-day examples including records not confirmed sold; the stored false flag is not proof of an unsold lot."""
        return _public_sample(self._lots(limit, public=True), limit)

    def _lots(self, limit: int, public: bool) -> List[dict]:
        if not self.con or limit <= 0:
            return []
        condition = "1" if public else "sold=1 AND price_krw > 0"
        order = "sale_date DESC, house, sale_name, lot_number" if public else "price_krw DESC"
        out, counts = [], [0, 0]
        for a, t, h, s, d, p, lo, hi, made, medium, size, number, url, sold in self.con.execute(
                "SELECT artist, title, house, sale_name, sale_date, price_krw, estimate_low_krw, estimate_high_krw, "
                "made, medium, size, lot_number, house_url, sold FROM kr_lots "
                f"WHERE {condition} AND sale_date >= date((SELECT MAX(sale_date) FROM kr_lots), '-120 day') ORDER BY {order}"):
            group = int(sold != 1)
            if JEWEL.search(f"{a or ''} {t or ''}") or (public and not_art_sale(s)) or counts[group] >= limit:
                continue
            counts[group] += 1
            out.append(dict(artist=a or "작가 미상", title=(t or "")[:70], house=h, sale=s, location=None, date=d,
                            artist_raw=a, title_raw=t, price_krw=round(p) if p is not None else None, price_native=p,
                            estimate=_estimate(lo, hi), currency="KRW", basis="낙찰가(수수료 제외)", price_basis="hammer",
                            status="sold" if sold == 1 else "not_sold" if sold == 0 else None,
                            made=made or None, medium=medium or None, size=size or None, url=url or None, source=h,
                            lot_number=number if number != "" else None,
                            vs_estimate=_vs(p, lo, hi) if sold == 1 and p is not None and p > 0 else None))
            if (not public and len(out) >= limit) or min(counts) >= limit:
                break
        return out
