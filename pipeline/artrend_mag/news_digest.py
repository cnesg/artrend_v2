"""Daily news digest: group headlines that report the same story, sort stories by an explainable score, file them by topic.

Adapted from the original v2v pipeline (`pipeline/importance.py`, read-only copy in work/tmp/v2v_src): stories are
title-similarity clusters, and the score is a sum of named reasons so the page can say why a story is on top. It is a
reading order for editors, not a judgement of importance, and it never feeds cards, signals or `publishable`.

Score (higher first), every point carries a reason label:
  + 2 per additional outlet that ran the same story (max 4 outlets counted)
  + 2 art-specialist outlet or official institution feed (general-news feeds and search results get 0)
  + 2 headline names an observed institution or an artist in this edition's current programme
  + 2 award, prize or selection news
  + 2 price or auction-result words in the headline, + 1 record words
  + 1 published on the report date
  - 1 Korean press-release-type headline (체험·축제·공모·협약·후원 …) with no observed name
"""
from __future__ import annotations

import collections
import re
from typing import Dict, Iterable, List, Optional, Sequence

_STRIP = re.compile(r"[^0-9a-z가-힣぀-ヿ一-鿿]+")
_EN_STOP = {"the", "a", "an", "of", "and", "to", "in", "at", "for", "on", "with", "by", "is", "as", "from", "its", "his",
            "her", "le", "la", "les", "de", "des", "du", "et", "un", "une", "à", "en", "au"}
LATIN_LANGS = {"en", "fr", "de", "es", "it", "pt", "nl"}

MONEY = re.compile(r"\d[\d,.]*\s*(억|만\s*(달러|파운드|유로|원)|조\s*원)|(?:US|HK)?[$£€]\s?\d[\d,.]*|"
                   r"\d+(\.\d+)?\s*(million|billion|mn|bn)\b|億円|万円", re.I)
RESULTS = re.compile(r"낙찰|sold for|sells for|fetche[sd]|hammer|auction results|sale total|realiz|realis|落札", re.I)
RECORD = re.compile(r"최고가|신기록|기록 경신|역대 최고|record|most expensive|priciest|最高額|史上最高", re.I)
AWARD = re.compile(r"수상|미술상|작가상|선정|수상자|award|prize|winner|shortlist|laureate|fellowship|受賞|大賞", re.I)
PR_KO = re.compile(r"체험|축제|공모|협약|위촉|기부|후원|봉사|꿈나무|어린이|교구|캠프|강좌|모집")

# Topic buckets, first match wins. Order matters: an auction story that mentions an exhibition is market news.
TOPICS = (
    ("market", "시장·경매·아트페어", re.compile(
        r"경매|옥션|낙찰|아트페어|키아프|kiaf|프리즈|컬렉터|미술시장|미술품 (감정|거래|시장)|auction|sotheby|christie|phillips|"
        r"art fair|frieze|art basel|collector|art market|sale|dealer|オークション|落札|アートフェア|コレクター|美術市場", re.I)),
    ("people", "수상·인물", re.compile(
        r"수상|미술상|작가상|선정|별세|타계|임명|취임|관장|감독|인터뷰|award|prize|winner|shortlist|dies|died|obituary|"
        r"appointed|named director|interview|est mort|meurt|décès|gestorben|murió|falleció|artiste|künstler|"
        r"受賞|大賞|死去|館長|就任|インタビュー", re.I)),
    ("policy", "기관·정책·제도", re.compile(
        r"문체부|정책|예산|법안|제도|인증|평가|표준|감정서|위작|반환|소송|노조|개관|재개관|휴관|이전|건립|"
        r"policy|funding|budget|lawsuit|restitution|repatriat|union|layoff|closes|reopen|new museum|opens|"
        r"文化庁|予算|開館|休館|返還|訴訟", re.I)),
    ("criticism", "비평·리뷰", re.compile(r"리뷰|비평|평론|review|critic|essay|in conversation|レビュー|批評|評論", re.I)),
    ("exhibition", "전시·프로그램", re.compile(
        r"전시|개인전|기획전|초대전|단체전|특별전|展|비엔날레|트리엔날레|개막|회고전|exhibition|show|retrospective|biennale|biennial|"
        r"triennial|survey|on view|installation|expo|exposition|ausstellung|exposición|muestra|mostra|展覧会|個展|企画展|芸術祭|回顧展", re.I)),
    # last resort: programme news of a museum/gallery with no stronger word ('아트 프로그램', '씨네토크')
    ("exhibition", "전시·프로그램", re.compile(r"미술관|갤러리|아트센터|museum|musée|museo|gallery|galerie|galería|美術館|ギャラリー|博物館", re.I)),
)
OTHER_TOPIC = ("other", "그 밖의 소식")
# Stage, concert and festival news that shares words ('아트센터', 'arts') with the art pages; it stays out of art rankings
# unless the title also names something on a wall ('공연장 개관' out, '공연장 로비 전시' in).
STAGE = re.compile(r"공연|연극|뮤지컬|오페라|발레|콘서트|음악회|오케스트라|교향악|국악|창극|무용|클래식|버스킹|영화제|"
                   r"concert|opera|ballet|musical|orchestra|symphony|theatre|theater|film festival|"
                   r"コンサート|演奏会|オペラ|バレエ|ミュージカル|演劇", re.I)
VISUAL = re.compile(r"미술|전시|작가|화가|조각|회화|사진전|갤러리|비엔날레|작품|"
                    r"art(?!s? cent)|exhibition|museum|gallery|painting|sculpt|artist|美術|展|作家|画家", re.I)


def stage_only(title: Optional[str]) -> bool:
    t = title or ""
    return bool(STAGE.search(t)) and not VISUAL.search(STAGE.sub(" ", t))
# Display order on the daily page.
TOPICS_ORDERED = tuple((k, l) for k, l, _ in (TOPICS[4], TOPICS[1], TOPICS[0], TOPICS[2], TOPICS[3])) + (OTHER_TOPIC,)
CRITICISM_TYPES = {"criticism", "review", "interview"}


def grams(title: Optional[str], lang: Optional[str]) -> set:
    """English-like titles: words + word bigrams; Korean/Japanese/other: character bigrams of letters only."""
    t = (title or "").lower()
    if (lang or "") in LATIN_LANGS:
        words = [w for w in re.findall(r"[0-9a-zà-ÿ']+", t) if w not in _EN_STOP]
        return set(words) | {f"{a}_{b}" for a, b in zip(words, words[1:])}
    s = _STRIP.sub("", t)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / max(len(a | b), 1)


def cluster(articles: Sequence[dict], threshold_latin: float = 0.34, threshold_cjk: float = 0.42) -> List[List[dict]]:
    """Single-link clustering within one language: an article joins the story whose closest member title is at least
    `threshold` similar. Inverted index on grams keeps it near-linear."""
    stories: List[List[dict]] = []
    member_grams: List[List[set]] = []
    index: Dict[tuple, set] = collections.defaultdict(set)
    for a in sorted(articles, key=lambda x: (x.get("published_at") or "", x.get("article_id") or "")):
        lang = a.get("lang") or ""
        g = grams(a.get("title"), lang)
        if not g:
            stories.append([a]); member_grams.append([g])
            continue
        thr = threshold_latin if lang in LATIN_LANGS else threshold_cjk
        candidates = set()
        for x in g:
            candidates |= index.get((lang, x), set())
        best, best_score = None, 0.0
        for ci in candidates:
            for h in member_grams[ci]:
                s = jaccard(g, h)
                if s > best_score:
                    best, best_score = ci, s
        if best is not None and best_score >= thr:
            ci = best
            stories[ci].append(a); member_grams[ci].append(g)
        else:
            ci = len(stories)
            stories.append([a]); member_grams.append([g])
        for x in g:
            index[(lang, x)].add(ci)
    return merge_entities(merge_named(stories))


# International press retells one story in its own words ("Kandinsky Painting Sells for $85.8 M. at Christie's" /
# "Christie's sets Kandinsky record with $85.8 million sale"): word overlap is low, but the names and the figure are
# the same. Proper names (capitalised words) and money figures are the anchors; two stories within four days that share
# two anchors, at least one of them rare in the window, are one story. Korean/Japanese titles keep the
# title-similarity rule above (their press-release headlines already match).
_CAP = re.compile(r"(?<![\w'’])([A-ZÀ-Þ][\w'’\-]+(?:\s+(?:(?:de|van|von|da|di|del|la|le|af|der|den)\s+)?[A-ZÀ-Þ][\w'’\-]+)*)")
_PARTICLE = {"de", "van", "von", "da", "di", "del", "la", "le", "af", "der", "den"}
_FIG = re.compile(r"([$£€¥]|US\$|HK\$)\s?(\d+(?:[.,]\d+)?)\s*(m|mn|million|millions|milioni|millones|milhões|millionen|mio|b|bn|billion|k)?\b|"
                  r"(\d+(?:[.,]\d+)?)\s*(million|millions|milioni|millones|milhões|millionen|billion|mn|bn|m)\s*(dollars|pounds|euros|di dollari|de dólares|\$|£|€)?", re.I)
_CAP_STOP = {"the", "a", "an", "in", "on", "at", "for", "of", "and", "with", "how", "why", "what", "who", "new", "this", "after",
             "art", "artist", "artists", "museum", "gallery", "show", "exhibition", "review", "news", "first", "best", "top",
             "le", "la", "les", "un", "une", "des", "der", "die", "das", "el", "los", "il", "lo", "una", "ein", "eine", "een", "het",
             "week", "today", "inside", "meet", "here", "where", "when", "watch", "read", "see", "sale", "sales", "auction",
             "record", "fair", "prize", "award", "november", "october", "december", "london", "paris", "new york", "york",
             # houses and their sale weeks run every auction story: only the lot, the artist or the figure tells them apart
             "sotheby", "sothebys", "christie", "christies", "phillips", "bonhams", "marquee", "evening", "week"}


def _norm_word(w: str) -> str:
    import unicodedata
    w = re.sub(r"['’]s$", "", w)  # before ASCII folding drops the curly apostrophe
    w = unicodedata.normalize("NFKD", w).encode("ascii", "ignore").decode().lower()
    return re.sub(r"['\-]", "", w)


def anchors(title: str, common: frozenset = frozenset()) -> set:
    """Proper names (as whole names: 'yayoi kusama') and money figures of a Latin-script headline. Words that are
    ordinary vocabulary elsewhere ('Painting', 'Sells' in Title Case) split a capitalised run instead of joining it."""
    t = title or ""
    out = set()
    for m in _CAP.finditer(t):
        run = []
        words = [w for w in m.group(1).split() if w.lower() not in _PARTICLE]
        for n, w in enumerate(words + [""]):
            k = _norm_word(w) if w else ""
            ok = k and len(k) >= 2 and k not in _CAP_STOP and k not in common and not k.isdigit()
            if ok:
                run.append(k)
            if ok and not re.search(r"['’]s$", w):
                continue  # a possessive ('Christie’s') ends a name
            for x in run:
                if len(x) >= 4:
                    out.add(x)
            # 'Withdraws Frida Kahlo' (a Title Case verb glued to the name): every adjacent pair, so 'frida kahlo' is kept
            out.update(f"{x} {y}" for x, y in zip(run, run[1:]))
            run = []
    for m in _FIG.finditer(t):
        num = (m.group(2) or m.group(4) or "").replace(",", ".")
        unit = (m.group(3) or m.group(5) or "").lower()[:1]
        if num:
            out.add(f"${num}{unit}")
            # '$15m' in one headline is '$15.1 million' in another: the whole part, as its own anchor
            out.add(f"${num.split('.')[0]}~{unit}")
    return out


def merge_entities(stories: List[List[dict]], days: int = 4) -> List[List[dict]]:
    import datetime as _dt
    # Title Case headlines capitalise every word: a word some other headline writes in lower case is not a name
    common = {"million", "billion", "records", "record", "painting", "paintings", "sells", "sold", "selling", "sets", "caps"}
    for st in stories:
        for a in st:
            for w in re.findall(r"(?<=\s)([a-zà-ÿ][\w'’\-]+)", a.get("title") or ""):
                common.add(_norm_word(w))
    keyed = []
    for i, st in enumerate(stories):
        ks = set()
        for a in st:
            if (a.get("lang") or "") in LATIN_LANGS or not re.search(r"[가-힣぀-ヿ一-鿿]", a.get("title") or ""):
                ks |= anchors(a.get("title") or "", frozenset(common))
        dates = [(a.get("published_at") or "")[:10] for a in st if a.get("published_at")]
        keyed.append((i, ks, min(dates) if dates else "", max(dates) if dates else ""))
    df = collections.Counter(k for _, ks, _, _ in keyed for k in ks)
    rare = {k for k, n in df.items() if n <= 8}
    by_anchor: Dict[str, List[int]] = collections.defaultdict(list)
    for i, ks, _, _ in keyed:
        for k in ks & rare:
            by_anchor[k].append(i)
    parent = list(range(len(stories)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def near(x, y, days=days):
        try:
            a0, a1 = _dt.date.fromisoformat(x[2]), _dt.date.fromisoformat(x[3])
            b0, b1 = _dt.date.fromisoformat(y[2]), _dt.date.fromisoformat(y[3])
        except ValueError:
            return False
        return (b0 - a1).days <= days and (a0 - b1).days <= days

    for k, idx in by_anchor.items():
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                i, j = idx[x], idx[y]
                if root(i) == root(j):
                    continue
                shared = keyed[i][1] & keyed[j][1]
                # the exact and the rounded figure are one figure
                shared = {x for x in shared if not (x.endswith(("~m", "~b", "~k", "~")) and any(y.startswith("$") and "~" not in y for y in shared))}
                pairs = {x for x in shared if " " in x}
                # 'frida', 'kahlo' and 'frida kahlo' are one name, not three
                entities = pairs | {x for x in shared if " " not in x and not any(x in p.split() for p in pairs)}
                same_name_same_day = any(df[x] <= 4 for x in pairs) and near(keyed[i], keyed[j], 1)
                if (len(entities) >= 2 and near(keyed[i], keyed[j])) or same_name_same_day:
                    parent[root(j)] = root(i)
    groups: Dict[int, List[dict]] = collections.defaultdict(list)
    for i, st in enumerate(stories):
        groups[root(i)].extend(st)
    return list(groups.values())


# One event told with different headlines ("서울옥션, 1000점 '옥션쇼' 연다" / "김환기 미공개 점화…서울옥션 '2026 옥션쇼'")
# shares its own name in quotes and its organiser's name: those headlines are one story, not twenty small ones.
QUOTED = re.compile(r"[‘'\"“《「『<〈]([^‘’'\"“”《》「」『』<>〈〉]{2,24})[’'\"”》」』>〉]")
GENERIC_NAME = re.compile(r"^(?:전시|개인전|기획전|특별전|초대전|단체전|展|수상|대상|선정|공모|축제|개막|성료|작품|작가|신작|기획|"
                          r"exhibition|solo|show|award|prize)$", re.I)
ANCHOR = re.compile(r"[가-힣]{3,}|[A-Za-z]{5,}")
ANCHOR_STOP = {"미술관", "갤러리", "전시회", "개인전", "기획전", "특별전", "작가들", "관람객", "선보인다", "개최한다", "열린다",
               "까지", "부터", "exhibition", "gallery", "museum"}


def _name_key(s: str) -> str:
    k = re.sub(r"\b(?:19|20)\d\d\b|\s+", "", s).lower().strip(".,·…-")
    if GENERIC_NAME.match(k) or len(k) < 3 or (not re.search(r"[가-힣぀-ヿ一-鿿]", k) and len(k) < 5):
        return ""
    return k


def merge_named(stories: List[List[dict]]) -> List[List[dict]]:
    quoted = collections.Counter()
    for st in stories:
        for a in st:
            for q in {_name_key(m) for m in QUOTED.findall(a.get("title") or "")} - {""}:
                quoted[q] += 1
    names = [k for k, n in quoted.items() if n >= 2]  # a name only one headline uses is not a shared event yet
    if not names:
        return stories
    parent = list(range(len(stories)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: Dict[tuple, int] = {}
    for i, st in enumerate(stories):
        for a in st:
            t = a.get("title") or ""
            flat = re.sub(r"\s+", "", t).lower()
            anchors = {re.sub(r"(?<=[가-힣]{3})(?:에서|으로|의|은|는|이|가|을|를|에|와|과|로)$", "", w.lower())
                       for w in ANCHOR.findall(t)} - ANCHOR_STOP
            for k in names:
                if k not in flat:
                    continue
                for w in anchors:
                    if k in w.lower():
                        continue
                    key = (k, w)
                    if key in owner:
                        parent[root(i)] = root(owner[key])
                    else:
                        owner[key] = i
    groups: Dict[int, List[dict]] = collections.defaultdict(list)
    for i, st in enumerate(stories):
        groups[root(i)].extend(st)
    return list(groups.values())


def outlet_of(a: dict) -> str:
    return (a.get("publisher") or a.get("source_id") or "?").strip().lower()


def topic_of(a: dict) -> tuple:
    if (a.get("article_type") or "") in CRITICISM_TYPES:
        return TOPICS[3][:2]
    text = f"{a.get('title') or ''} {a.get('categories') or ''}"
    for key, label, pattern in TOPICS:
        if pattern.search(text):
            return key, label
    return OTHER_TOPIC


class NameMatcher:
    """Finds observed names in headlines. Hangul/kana/kanji names (>= 3 chars) match as substrings; Latin names
    (>= 6 chars, at least two words or one long word) match on word boundaries, case-insensitive."""

    def __init__(self, names: Dict[str, str]):
        self.cjk: Dict[str, str] = {}
        latin: Dict[str, str] = {}
        for name, eid in names.items():
            n = (name or "").strip()
            if re.search(r"[가-힣぀-ヿ一-鿿]", n):
                if len(n) >= 3:
                    self.cjk[n] = eid
            elif len(n) >= 6 and (" " in n or len(n) >= 8):
                latin[n.lower()] = eid
        self.latin = latin
        self.latin_re = (re.compile(r"(?<![\w])(" + "|".join(re.escape(x) for x in sorted(latin, key=len, reverse=True)) + r")(?![\w])", re.I)
                         if latin else None)

    def find(self, title: Optional[str]) -> List[tuple]:
        t = title or ""
        out, seen = [], set()
        for name, eid in self.cjk.items():
            if name in t and eid not in seen:
                out.append((name, eid)); seen.add(eid)
        if self.latin_re:
            for m in self.latin_re.finditer(t):
                eid = self.latin[m.group(1).lower()]
                if eid not in seen:
                    out.append((m.group(1), eid)); seen.add(eid)
        return out


def score(a: dict, n_outlets: int, specialist: bool, names: Sequence[tuple], report_day: str) -> tuple:
    title = a.get("title") or ""
    reasons, points = [], 0
    if n_outlets > 1:
        extra = min(n_outlets, 4) - 1
        points += 2 * extra
        reasons.append(f"{n_outlets}개 매체 보도")
    if specialist:
        points += 2
        reasons.append("미술 전문 매체·기관")
    if names:
        points += 2
        reasons.append("관찰 대상 언급: " + ", ".join(n for n, _ in names[:2]))
    if AWARD.search(title):
        points += 2
        reasons.append("수상·선정")
    if MONEY.search(title) or RESULTS.search(title):
        points += 2
        reasons.append("가격·경매 결과")
    if RECORD.search(title):
        points += 1
        reasons.append("기록")
    if (a.get("published_at") or "")[:10] == report_day:
        points += 1
        reasons.append("당일 기사")
    if (a.get("lang") == "ko") and not names and PR_KO.search(title):
        points -= 1
        reasons.append("보도자료성(−1)")
    return points, reasons


def build_stories(articles: Iterable[dict], is_specialist, matcher: Optional[NameMatcher], report_day: str) -> List[dict]:
    """-> stories sorted by (score, outlets, newest). Each story: lead article, members, outlets, score, reasons, topic."""
    out = []
    for members in cluster(list(articles)):
        outlets = sorted({outlet_of(a) for a in members})
        best = None
        for a in members:
            names = matcher.find(a.get("title")) if matcher else []
            pts, why = score(a, len(outlets), is_specialist(a), names, report_day)
            key = (pts, is_specialist(a), not (a.get("title") or "").rstrip().endswith(("...", "…")), a.get("published_at") or "")
            if best is None or key > best[0]:
                best = (key, pts, why, a, names)
        _, pts, why, lead, names = best
        key, label = topic_of(lead)
        out.append(dict(lead=lead, members=members, outlets=outlets, score=pts, reasons=why, names=names,
                        topic=key, topic_label=label))
    out.sort(key=lambda s: (s["lead"].get("published_at") or "", s["lead"].get("article_id") or ""), reverse=True)
    out.sort(key=lambda s: (-s["score"], -len(s["outlets"])))
    return out
