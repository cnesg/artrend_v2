"""Reader-facing handling of machine translations: prepare titles for the pivot, polish Korean, reject broken output.

The local models drop clauses after the first sentence, mangle katakana names and Japanese art terms, and answer in
the polite '합니다' register. Titles are therefore split into segments before translation, known art terms and names
are put in English for the pivot, and Korean output is normalized to headline style. A translation that lost the
original's numbers, Latin names or most of its length is not shown; the reader gets the original title instead.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Optional, Tuple

# -- pivot preparation (Japanese/European titles -> segments the models translate whole)

JA_TERMS = [  # longest first; English the pivot keeps, Korean the reader expects
    ("アートウィーク東京", "Art Week Tokyo"), ("アートコラボレーション京都", "Art Collaboration Kyoto"),
    ("釜山ビエンナーレ", "Busan Biennale"), ("光州ビエンナーレ", "Gwangju Biennale"), ("ヴェネチア・ビエンナーレ", "Venice Biennale"),
    ("ヴェネツィア・ビエンナーレ", "Venice Biennale"), ("ビエンナーレ", " Biennale"), ("トリエンナーレ", " Triennale"),
    ("アートフェア", "art fair"), ("アートフェスティバル", "art festival"), ("芸術祭", "art festival"),
    ("回顧展", "retrospective"), ("個展", "solo exhibition"), ("二科展", "Nika Exhibition"), ("美術手帖", "Bijutsu Techo"),
    ("森美術館", "Mori Art Museum"), ("国立新美術館", "The National Art Center, Tokyo"), ("東京都現代美術館", "Museum of Contemporary Art Tokyo"),
    ("金沢21世紀美術館", "21st Century Museum of Contemporary Art, Kanazawa"), ("国立西洋美術館", "National Museum of Western Art"),
    ("東京国立近代美術館", "National Museum of Modern Art, Tokyo"), ("東京国立博物館", "Tokyo National Museum"),
    ("アーティゾン美術館", "Artizon Museum"), ("国際芸術祭", "international art festival"), ("現代美術", "contemporary art"),
    ("ホイットニー美術館", "Whitney Museum"), ("メトロポリタン美術館", "Metropolitan Museum"), ("ニューヨーク近代美術館", "MoMA"),
    ("ルーヴル美術館", "Louvre"), ("テート・モダン", "Tate Modern"), ("サザビーズ", "Sotheby's"), ("クリスティーズ", "Christie's"),
    ("フィリップス", "Phillips"), ("アート・バーゼル", "Art Basel"), ("アートバーゼル", "Art Basel"), ("フリーズ", "Frieze"),
    ("デ・クーニング", "de Kooning"), ("ゴッホ", "Van Gogh"), ("ピカソ", "Picasso"), ("モネ", "Monet"), ("ウォーホル", "Warhol"),
    ("バスキア", "Basquiat"), ("ホックニー", "Hockney"), ("カンディンスキー", "Kandinsky"), ("クリムト", "Klimt"),
    ("リヒター", "Richter"), ("モディリアーニ", "Modigliani"), ("ジャコメッティ", "Giacometti"), ("ロスコ", "Rothko"),
    ("草間彌生", "Yayoi Kusama"), ("草間弥生", "Yayoi Kusama"), ("奈良美智", "Yoshitomo Nara"), ("村上隆", "Takashi Murakami"),
    ("李禹煥", "Lee Ufan"), ("杉本博司", "Hiroshi Sugimoto"), ("森万里子", "Mariko Mori"), ("塩田千春", "Chiharu Shiota"),
    ("落札", " sold at auction "), ("競売", "auction"),
]

KANA = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o", "カ": "ka", "キ": "ki", "ク": "ku", "ケ": "ke", "コ": "ko",
    "サ": "sa", "シ": "shi", "ス": "su", "セ": "se", "ソ": "so", "タ": "ta", "チ": "chi", "ツ": "tsu", "テ": "te", "ト": "to",
    "ナ": "na", "ニ": "ni", "ヌ": "nu", "ネ": "ne", "ノ": "no", "ハ": "ha", "ヒ": "hi", "フ": "fu", "ヘ": "he", "ホ": "ho",
    "マ": "ma", "ミ": "mi", "ム": "mu", "メ": "me", "モ": "mo", "ヤ": "ya", "ユ": "yu", "ヨ": "yo", "ラ": "ra", "リ": "ri",
    "ル": "ru", "レ": "re", "ロ": "ro", "ワ": "wa", "ヲ": "o", "ン": "n", "ガ": "ga", "ギ": "gi", "グ": "gu", "ゲ": "ge",
    "ゴ": "go", "ザ": "za", "ジ": "ji", "ズ": "zu", "ゼ": "ze", "ゾ": "zo", "ダ": "da", "ヂ": "ji", "ヅ": "zu", "デ": "de",
    "ド": "do", "バ": "ba", "ビ": "bi", "ブ": "bu", "ベ": "be", "ボ": "bo", "パ": "pa", "ピ": "pi", "プ": "pu", "ペ": "pe",
    "ポ": "po", "ヴ": "vu",
}
SMALL = {"ャ": "ya", "ュ": "yu", "ョ": "yo", "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o"}
NAME_KANA = re.compile(r"[ァ-ヴー]+(?:[・=＝][ァ-ヴー]+)+")


def romanize_kana(s: str) -> str:
    """Katakana to Hepburn-like Latin, enough for the pivot to keep a foreign name as a name."""
    out, i = "", 0
    while i < len(s):
        ch, nx = s[i], s[i + 1] if i + 1 < len(s) else ""
        if ch == "ッ":
            nxt = KANA.get(nx, "")
            out += nxt[:1] if nxt else ""
        elif ch == "ー":
            pass
        elif nx in SMALL and ch in KANA:  # キャ kya, シャ sha, ティ ti, ファ fa, ウィ wi, トゥ tu
            base = KANA[ch]
            stem = "w" if ch == "ウ" else ("ts" if ch == "ツ" else base[:-1])
            if nx in "ャュョ" and base not in ("shi", "chi", "ji"):
                stem += "y"
            out += stem + SMALL[nx][-1]
            i += 1
        elif ch in KANA:
            out += KANA[ch]
        elif ch in SMALL:
            out += SMALL[ch]
        i += 1
    return out


def _name_to_latin(m: re.Match) -> str:
    return " ".join(romanize_kana(p).capitalize() for p in re.split(r"[・=＝]", m.group(0)) if p)


SEG_SPLIT = re.compile(r"(。|！|？|──|—|―|｜|\||\s:\s|\s;\s|;\s|：|…|\s-\s|\s–\s)")
QUOTE = re.compile(r"[「『“]([^」』”]{2,60})[」』”]")
JOIN = {"。": ". ", "！": "! ", "？": "? ", "──": " — ", "—": " — ", "―": " — ", "｜": " | ", "|": " | ", " : ": ": ", "：": ": ",
        " ; ": "; ", "; ": "; ", "…": "… ", " - ": " — ", " – ": " — "}


def prepare(text: str, lang: str) -> List[Tuple[str, str]]:
    """Split a title into (segment, joiner) pairs; Japanese art terms and katakana names are given to the pivot in English."""
    t = unicodedata.normalize("NFKC", text).strip()
    if lang == "ja":
        for ja, en in JA_TERMS:
            t = t.replace(unicodedata.normalize("NFKC", ja), en)
        t = NAME_KANA.sub(_name_to_latin, t)
        t = re.sub(r"([A-Za-z])(\d)", r"\1 \2", t)
        t = t.replace("×", " and ")
        t = QUOTE.sub(lambda m: "“" + m.group(1) + "”", t)
    parts = SEG_SPLIT.split(t)
    out: List[Tuple[str, str]] = []
    for i in range(0, len(parts), 2):
        seg = parts[i].strip()
        joiner = JOIN.get(parts[i + 1], " ") if i + 1 < len(parts) else ""
        if seg:
            out.append((seg, joiner))
        elif out and joiner:
            out[-1] = (out[-1][0], joiner)
    return out or [(t, "")]


EN_PLAIN = [  # house and press jargon -> plain English the model translates whole ('Evening Sale' came out '저녁 판매')
    (r"\bMarquee (Auction|Sale)s? Week\b", "major auction week"), (r"\bMarquee\b", "major"),
    (r"\b(Evening|Day|Morning|Afternoon) Sale\b", lambda m: m.group(1).lower() + " auction"),
    (r"\bcould fetch\b", "could sell for"), (r"\bfetch(?:es)?\b", "sells for"), (r"\bfetched\b", "sold for"),
    (r"\bcould net\b", "could sell for"), (r"\bnets\b", "sells for"),
    (r"([$£€]\s?\d[\d,.]*)\s*(?:M|m|mn)\b", r"\1 million"), (r"([$£€]\s?\d[\d,.]*)\s*(?:B|bn)\b", r"\1 billion"),
    (r"(\d) Million\b", r"\1 million"), (r"(\d) Billion\b", r"\1 billion"),
    # 'X to Direct the Stedelijk' came out 'X가 Stedelijk를 직접 방문'
    (r"\b(?:[Tt]o|[Ww]ill) (?:Direct|Lead|Head)\b", "is named director of"), (r"\bNamed (?:Director|Head) of\b", "named director of"),
]


def prepare_en(text: str) -> str:
    t = text
    for a, b in EN_PLAIN:
        # verbs are matched in any case ('Could Net'); the money and 'Sale' rules are case-exact by their own patterns
        t = re.sub(a, b, t, flags=re.I if a.startswith(r"\bcould") or a.startswith(r"\bfetch") or a.startswith(r"\bnets") else 0)
    return t


def reassemble(pieces: List[str], joiners: List[str]) -> str:
    s = "".join(p.strip().rstrip(".") + j for p, j in zip(pieces, joiners)).strip()
    return re.sub(r"\s{2,}", " ", s).strip(" |—")


# -- Korean polish (headline register, spacing of numbers and units)

END = r"(?=[.!?…;:,\s]|$)"


def _b_final(m: re.Match) -> str:
    """줍니다 -> 준다, 합니다 -> 한다: a syllable closed by ㅂ before 니다 takes ㄴ in the plain register."""
    code = ord(m.group(1)) - 0xAC00
    return chr(0xAC00 + code - 17 + 4) + "다"  # final ㅂ (17) -> ㄴ (4)


ENDINGS = [
    (r"아닙니다", "아니다"), (r"입니다", "이다"), (r"십시오", "라"), (r"습니다", "다"),
]
# common spacing slips of the MT models: '엽니 다', '볼 수있는', '머리를위한'
MT_SPACING = [
    (r"([가-힣])니 다(?=[.!?…\s]|$)", r"\1니다"),
    (r"(?<=[가-힣]) 수(있|없)", r" 수 \1"),
    (r"([을를])(위한|위해|통해|향한)", r"\1 \2"),
    (r"([가-힣])기위(한|해)", r"\1기 위\2"), (r"([가-힣])(에|에서|어|아)(있|없)(다|는|던|었)", r"\1\2 \3\4"),
    (r"(해야|어야|아야)(한다|했다|하는|합니다)", r"\1 \2"), (r"(싶어)(한다|했다)", r"\1\2"),
    (r"([가-힣]{2}) (된|되는|된다|됐다|됩니다)(?=[\s.,!?]|$)", r"\1\2"),
    (r"(소유|전시|지명|선정|발견|설립|개최|기획|제작|구성|공개|수상|기증) (한|할|했다|합니다)(?=[\s.,!?]|$)", r"\1\2"),
    (r"랜드 마크", "랜드마크"), (r"웹 사이트", "웹사이트"), (r"살아 남", "살아남"), (r"채 웁", "채웁"),
]
UNIT = r"(?:가지|편|월|일|년|개월|주|시|분|점|명|곳|개|회|번째|만|억|조|원|엔|달러|유로|파운드|위안|세|층|%)"


def polish(ko: Optional[str]) -> Optional[str]:
    if not ko:
        return ko
    t = ko
    for a, b in MT_SPACING:
        t = re.sub(a, b, t)
    for a, b in ENDINGS:
        t = re.sub(a + END, b, t)
    t = re.sub(r"([가-힣])니다" + END, lambda m: _b_final(m) if (ord(m.group(1)) - 0xAC00) % 28 == 17 else m.group(0), t)
    t = re.sub(r"(\d)\s+(?=" + UNIT + r")", r"\1", t)
    t = re.sub(r"(\d)\s*-\s*(\d)", r"\1-\2", t)
    t = re.sub(r"([A-Za-zÀ-ɏ0-9)])\s+(와|과|의|은|는|이|가|을|를|에서|에게|로|으로|도)(?=[\s,.]|$)", r"\1\2", t)
    t = re.sub(r"([A-Za-z])(\d{4})", r"\1 \2", t)
    t = re.sub(r"\s+([,.!?:;)])", r"\1", t)
    t = re.sub(r"([(])\s+", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


# -- plausibility gate

CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
DIGITS = re.compile(r"\d+")
LATIN_NAME = re.compile(r"\b[A-Z][A-Za-z]{2,}\b")
LEVEL_NUM = {"万": 10 ** 4, "億": 10 ** 8, "兆": 10 ** 12}


def _cjk_len(s: str) -> int:
    return sum(1 for ch in s if not ch.isspace() and unicodedata.category(ch)[0] in "LN")


def plausible(original: str, ko: str, lang: Optional[str] = None) -> bool:
    """Reject output that dropped the original's numbers, its Latin names, or most of its content."""
    o = unicodedata.normalize("NFKC", original)
    if not ko or "⁇" in ko:
        return False
    k = ko.replace(",", "")
    nums_o = {n for n in DIGITS.findall(o.replace(",", "")) if len(n) >= 2}
    nums_k = set(DIGITS.findall(k))
    if nums_o - nums_k:
        # 500億円 → '500억 엔' keeps 500; '50억 엔' lost it. Units in words are fine only when the digits survived.
        return False
    if lang in ("ja", "zh", "zt"):
        names = {w for w in LATIN_NAME.findall(o) if w.lower() not in ("the", "and")}
        if names and sum(w.lower() in k.lower() for w in names) < max(1, len(names) // 2):
            return False
        if _cjk_len(k) < 0.45 * _cjk_len(o):
            return False
    else:
        if len(k) < 0.25 * len(o):
            return False
    if re.search(r"(\b\S{2,}\b)(?:\s+\1){2,}", k):  # stuttering output
        return False
    return True


def name_like(original: str) -> bool:
    """A short Latin title made of names ('Louis Eisner by Addis Goldman', 'Izumi KATO') reads better untranslated."""
    words = re.findall(r"[A-Za-zÀ-ÿ][\w'’.-]*", original)
    if not words or len(words) > 9 or CJK.search(original):
        return False
    lower = [w for w in words if w[0].islower() and w.lower() not in ("by", "and", "of", "the", "de", "et", "la", "le", "in", "at", "for", "with", "x")]
    if lower:
        return False
    # 'Nina Wakeford by Ksenia M. Soboleva', 'Izumi KATO': names; 'Hockney and His Beverly Hills Patron' is a headline
    return len(words) <= 3 or bool(re.search(r"\s(?:by|x|×)\s", original)) and len(words) <= 9


# -- post-edit: names, money, dates the models get wrong in the same ways every day

# Latin name in the output -> the Korean name readers know. Houses lose their 's; the particle after them is re-chosen.
GLOSSARY = [
    ("Sotheby", "소더비"), ("Christie", "크리스티"), ("Phillips", "필립스"), ("Bonhams", "본햄스"), ("Artcurial", "아르퀴리알"),
    ("Art Basel", "아트바젤"), ("Frieze", "프리즈"), ("Documenta", "도쿠멘타"), ("Venice Biennale", "베네치아 비엔날레"),
    ("Tate Modern", "테이트 모던"), ("Tate Britain", "테이트 브리튼"), ("Tate", "테이트"), ("Guggenheim", "구겐하임"),
    ("Louvre", "루브르"), ("Whitney Museum", "휘트니 미술관"), ("Whitney", "휘트니"), ("Metropolitan Museum", "메트로폴리탄 미술관"),
    ("Centre Pompidou", "퐁피두 센터"), ("Pompidou", "퐁피두"), ("Reina Sofía", "레이나 소피아 미술관"), ("Prado", "프라도"),
    ("Uffizi", "우피치"), ("Serpentine", "서펜타인"), ("Instagram", "인스타그램"), ("Abu Dhabi", "아부다비"), ("Lisbon", "리스본"),
    ("Van Gogh", "반 고흐"), ("de Kooning", "데 쿠닝"), ("Picasso", "피카소"), ("Monet", "모네"), ("Warhol", "워홀"),
    ("Basquiat", "바스키아"), ("Hockney", "호크니"), ("Kandinsky", "칸딘스키"), ("Klimt", "클림트"), ("Modigliani", "모딜리아니"),
    ("Giacometti", "자코메티"), ("Rothko", "로스코"), ("Richter", "리히터"), ("Magritte", "마그리트"), ("Kahlo", "칼로"),
    ("Calder", "콜더"), ("Gainsborough", "게인즈버러"), ("Baselitz", "바젤리츠"), ("Mondrian", "몬드리안"), ("Hilma af Klint", "힐마 아프 클린트"),
    ("Kusama", "쿠사마"), ("Lee Ufan", "이우환"), ("Nam June Paik", "백남준"), ("Grammy", "그래미"),
]
_PARTICLES = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"), ("이라", "라"), ("이다", "다"))
_glossary_rx = None


def _glossary():
    """Curated names plus the market desk's watched artists (market.WATCH: Korean name, Latin name)."""
    global _glossary_rx
    if _glossary_rx is None:
        pairs = dict(GLOSSARY)
        try:
            from . import market
            for rows in market.WATCH.values():
                for ko, latin in rows:
                    pairs.setdefault(latin, ko)
        except Exception:  # the polish must work without the market module (tests, vault export)
            pass
        names = sorted(pairs, key=len, reverse=True)
        rx = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(n) for n in names) + r")(?:\s?['’]s)?(?![A-Za-z])"
                        r"(?:(으로|이라|이다|은|는|이|가|을|를|과|와|로|라|다)(?![가-힣]))?")
        _glossary_rx = (rx, pairs)
    return _glossary_rx


def _batchim(word: str) -> Optional[int]:
    ch = word[-1] if word else ""
    return (ord(ch) - 0xAC00) % 28 if "가" <= ch <= "힣" else None


def _particle(word: str, p: str) -> str:
    fin = _batchim(word)
    for closed, open_ in _PARTICLES:
        if p in (closed, open_):
            if fin is None:
                return p
            if closed == "으로":  # ㄹ-final takes 로 ('서울로')
                return open_ if fin in (0, 8) else closed
            return closed if fin else open_
    return p


def _apply_glossary(ko: str) -> str:
    rx, pairs = _glossary()

    def sub(m):
        name = pairs[m.group(1)]
        return name + (_particle(name, m.group(2)) if m.group(2) else "")
    return rx.sub(sub, ko)


CUR = {"$": "달러", "US$": "달러", "HK$": "홍콩달러", "£": "파운드", "€": "유로"}
CUR_WORD = {"dollari": "달러", "dollars": "달러", "dólares": "달러", "dollar": "달러", "euro": "유로", "euros": "유로",
            "sterline": "파운드", "livres": "파운드", "pounds": "파운드", "francs": "프랑", "franchi": "프랑", "yen": "엔"}
MULT = {"million": 10 ** 6, "millions": 10 ** 6, "milioni": 10 ** 6, "millones": 10 ** 6, "milhões": 10 ** 6, "millionen": 10 ** 6,
        "mio": 10 ** 6, "mn": 10 ** 6, "m": 10 ** 6, "billion": 10 ** 9, "bn": 10 ** 9, "b": 10 ** 9, "miliardi": 10 ** 9, "k": 10 ** 3}
SYM_MONEY = re.compile(r"(US\$|HK\$|\$|£|€)\s?(\d[\d,]*(?:\.\d+)?)\s*(million|billion|mn|bn|m|b|k)?(?![A-Za-z])", re.I)
WORD_MONEY = re.compile(r"(\d+(?:[.,]\d+)?)\s*(milioni|millions|millones|milhões|millionen|mio\.?|miliardi)\s*(?:di|de|d['’])?\s*"
                        r"(dollari|dollars|dólares|euros?|sterline|livres|francs|franchi)", re.I)


def ko_amount(v: float) -> str:
    """378,700,000 -> '3억 7,870만'; 25,000 -> '2만 5,000'; under 10,000 as digits."""
    n = int(round(v))
    eok, rest = divmod(n, 10 ** 8)
    man, unit = divmod(rest, 10 ** 4)
    if not eok and not man:
        return f"{n:,}"
    parts = ([f"{eok:,}억"] if eok else []) + ([f"{man:,}만"] if man else [])
    if unit and not eok:
        parts.append(f"{unit:,}")
    return " ".join(parts)


def _amounts(original: str):
    """(number as printed, value, Korean currency) of every sum in the original title."""
    out = []
    for m in SYM_MONEY.finditer(original):
        num = m.group(2)
        unit = (m.group(3) or "").lower()
        if not unit and "," not in num and float(num) < 1000:
            continue  # '$5' alone: leave it
        try:
            out.append((num, float(num.replace(",", "")) * MULT.get(unit, 1), CUR[m.group(1).upper()]))
        except ValueError:
            continue
    for m in WORD_MONEY.finditer(original):
        num = m.group(1)
        try:
            v = float(num.replace(",", ".")) * MULT[m.group(2).lower().rstrip(".")]
        except (ValueError, KeyError):
            continue
        out.append((num, v, CUR_WORD.get(m.group(3).lower(), "")))
    return out


def _apply_money(ko: str, original: str) -> str:
    for num, value, cur in _amounts(original):
        alts = {num, num.replace(",", "."), num.replace(",", "")}
        digits = "|".join(re.escape(a) for a in sorted(alts, key=len, reverse=True))
        rx = re.compile(r"(?:(?:US|HK)?[$£€]\s*)?(?<![\d.,])(?:" + digits + r")(?![\d])"
                        r"(?:\s*(?:백만|천만|십억|억|만)|\s*(?:million|billion|mn|bn|milioni|millions|millones|milhões|millionen|mio\.?|miliardi)"
                        r"(?:\s*(?:di|de|d['’]))?|[mbkMBK](?![A-Za-z]))?"
                        r"(?:\s*(?:미국\s?|홍콩\s?)?(?:달러|파운드|유로|프랑|엔|dollari|dollars?|dólares|euros?|sterline|livres|pounds)(?![A-Za-z]))?")
        ko = rx.sub(f"{ko_amount(value)} {cur}".strip(), ko, count=1)
    return re.sub(r"\s+([,.!?:;)\]'\"’”])", r"\1", ko).strip()


def _restore_unknown(ko: str, original: str) -> str:
    """'Miljanovi ⁇' (a letter the model has no token for) -> the original word 'Miljanović'."""
    def sub(m):
        stem = m.group(1)
        w = re.search(r"(?<!\w)" + re.escape(stem) + r"\w*", original)
        return w.group(0) if w else m.group(0)
    return re.sub(r"([A-Za-z]{3,})\s?⁇", sub, ko)


def _term(t: str, pattern: str, korean: str) -> str:
    """Replace a phrase and re-choose the particle glued to it ('Marquee Week를' -> '메이저 경매 주간을')."""
    return re.sub("(?:" + pattern + r")(?:(으로|이라|이다|은|는|이|가|을|를|과|와|로|라|다)(?![가-힣]))?",
                  lambda m: korean + (_particle(korean, m.group(1)) if m.group(1) else ""), t)


def post_edit(ko: str, original: str) -> str:
    t = re.sub(r"([A-Za-z])\s+['’]s\b", r"\1's", ko)  # "Sotheby 's" -> "Sotheby's"
    t = _apply_glossary(t)
    t = re.sub(r"([A-Za-z])['’]s(?=[가-힣])", r"\1", t)  # "Pace's는" -> "Pace는"
    t = re.sub(r"([A-Za-z])['’]s(?=\s)", r"\1의", t)
    t = _apply_money(t, original)
    t = re.sub(r"(\d{1,2})월,? (\d{4})(?!\d|년)", r"\2년 \1월", t)  # '11월 2026' -> '2026년 11월'
    t = re.sub(r"(\d{4}) (\d{1,2})월", r"\1년 \2월", t)
    t = _term(t, r"Marquee (?:Auction )?Week|메이저 (?:경매 )?주간", "메이저 경매 주간")
    t = _term(t, r"(?:저녁|이브닝) (?:판매|세일)", "이브닝 경매")
    t = _term(t, r"(?:낮|주간|데이) (?:판매|세일)", "데이 경매")
    # OPUS reads 'sells for $X' as 'X을 위해 판매한다' (sells on behalf of X)
    t = re.sub(r"((?:\d[\d,.]*\s?(?:억|만)\s?)+(?:원|달러|파운드|유로|엔|위안|프랑|크로나|크로네|홍콩달러))\s?[을를] 위해 판매(?:되었|했|된|한)(?:다|습니다)",
               r"\1에 팔렸다", t)
    t = re.sub(r"(\d+)(?:st|nd|rd|th) 세기", r"\1세기", t)  # '16th 세기'
    # particle after a currency word the money step wrote in: '달러을' -> '달러를'
    t = re.sub(r"([\d억만]\s?)(원|달러|파운드|유로|엔|위안|프랑|크로나|크로네)(을|를|이|가|은|는|과|와|으로|로)(?![가-힣])",
               lambda m: m.group(1) + m.group(2) + _particle(m.group(2), m.group(3)), t)
    return re.sub(r"\s{2,}", " ", t).strip()


FOREIGN_LATIN = re.compile(r"[A-Za-z]{4,}")


def _invented_latin(original: str, ko: str) -> bool:
    """A Latin word in the output that is nowhere in the original ('Migulez' for 'González') is a mangled name."""
    def fold(x):
        return unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower()
    o = fold(original)
    return any(fold(w) not in o for w in FOREIGN_LATIN.findall(ko))


def reader_ko(original: Optional[str], ko: Optional[str], lang: Optional[str] = None) -> Optional[str]:
    if not original or not ko or name_like(original):
        return None
    p = polish(_restore_unknown(ko, original))
    if not plausible(original, p, lang):
        return None
    if re.search(r"[A-Za-z]】|】[A-Za-z]|[A-Za-z]【|【[^】]*$", p):  # 'Ho】or': the model broke a bracket inside a word
        return None
    if lang not in ("ja", "zh", "zt") and _invented_latin(original, p):
        return None
    return post_edit(p, original)
