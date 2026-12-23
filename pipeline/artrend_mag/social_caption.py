"""Offline, subject-grounded captions shared by generators and the publisher."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Iterable

from . import config
from .daily_trend import CITY_KO

FEED = config.OUTPUT_ROOT / "web_data"
MAX_CAPTION = 2200
MAX_HASHTAGS = 5
EDITIONS = {"KR": "한국", "JP": "일본", "AMERICAS": "미주", "EUROPE": "유럽"}
GENERIC = {"artrend", "아트렌드", "art", "미술", "전시", "전시추천", "한국미술", "일본미술", "미주미술", "유럽미술",
           "미술관", "박물관", "갤러리", "공립미술관", "국립미술관", "국립박물관", "시립미술관", "도립미술관",
           "museum", "gallery", "foundation", "collection"}
GENERIC_INSTITUTION = re.compile(
    r"(?:(?:각|각종|여러|모든|해당|일부|주요|개별|공공|공립|국립|시립|도립|사립|민간|지역|현지|국내|해외|다른|새로운))*"
    r"(?:기관|미술관|박물관|갤러리|아트센터|문화재단|비엔날레|아트페어)(?:들)?"
    r"(?:은|는|이|가|의|을|를|와|과|에서|으로|로|에게|부터|까지)?$"
)
UI_HEADING = re.compile(r"^(?i:exhibitions?|events?|whats[’']?\s*on|what[’']s\s*on)(?:\s+|(?=[A-Z])|$)")
ARTIST_HEADLINE = re.compile(
    r"^([^,\n]{2,80}),\s*(?:전시와 최근 소식에 함께 등장|여러 출처의 최근 소식에 등장|"
    r"여러 출처의 전시 정보에 등장|이번 주 여러 출처에 등장)$"
)
CREDIT = re.compile(r"^(?:정보|출처|이미지(?:·정보|·작품 기록)?|사진|자료|크레딧)\s*:|^(?:©|credits?\s*:|sources?\s*:|images?\s*:|photos?\s*:)", re.I)
OPAQUE = re.compile(r"^(?:early|upcoming|closing|keyword|news|artist):|^(?:ent|evt|src|rec|doc|id|entity|event|source)[_:-]"
                    r"|^[0-9a-f]{16,}$|^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$|^Q\d+$", re.I)
LOCALITIES = "|".join(re.escape(city) for city in CITY_KO.values())
INSTITUTIONS = re.compile(
    rf"(?:{LOCALITIES})\s+(?:국립|시립|도립)\s*(?:미술관|박물관)"
    r"|(?:국립|시립|도립)\s*(?:현대|중앙)\s*(?:미술관|박물관)(?:\s+[가-힣]+관)?"
    r"|[가-힣A-Za-z0-9]+\s*(?:미술관|박물관|아트센터|문화재단|비엔날레|아트페어)"
    r"|갤러리[가-힣A-Za-z0-9]{1,12}"
    r"|[一-龯ァ-ヺー々・A-Za-z0-9]+(?:美術館|博物館|芸術センター|ギャラリー)"
    r"|(?:The\s+)?Museum\s+of\s+(?:[A-Z][\w'-]*\s+){0,3}(?:Art|Arts|History|Design)\b"
    r"|(?:[A-ZÀ-ÖØ-Þ][\w’'-]*\s+){1,5}(?:Museum|Gallery|Foundation|Collection|Nationalgalerie|Kunsthalle)"
    r"(?:\s+of\s+(?:[A-Z][\w'-]*\s+){0,3}(?:Art|Arts|History|Design))?\b"
)


def _tag(value: str) -> str:
    value = unicodedata.normalize("NFC", value).strip().lstrip("#").strip("《》「」『』 .,!?。！？:;")
    if (not value or OPAQUE.search(value) or UI_HEADING.search(value) or re.search(r"https?://|[|\n\r]|…|\.\.\.", value)
            or len(value.split()) > 9
            or re.search(r"(?:합니다|습니다|했다|한다|됐다|된다|있다|없다|었다|았다|です|ます|した|する)$", value)
            or re.search(r"\b(?:is|are|was|were|has|have|opens?|announces?|cuts?|completed|sold|dedicates|reveals)\b", value, re.I)
            or value.startswith(("이번 주", "오늘의", "왜 "))):
        return ""
    tag = "".join(c for c in value if unicodedata.category(c)[0] in "LMN")
    if (not 2 <= len(tag) <= 64 or not any(c.isalpha() for c in tag) or tag.casefold() in GENERIC
            or GENERIC_INSTITUTION.fullmatch(tag)):
        return ""
    return tag


def entity_hashtags(values: Iterable[str]) -> list[str]:
    """Normalize selected entity names to at most five plain (no '#') Unicode tag values."""
    tags, seen = [], set()
    for value in values:
        tag = _tag(value) if isinstance(value, str) else ""
        if tag and tag.casefold() not in seen:
            tags.append(tag)
            seen.add(tag.casefold())
            if len(tags) == MAX_HASHTAGS:
                break
    return tags


def _text_entities(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    lines, credited = [], []
    for line in text.splitlines():
        credit = CREDIT.search(line.strip())
        if credit:
            attribution = line.strip()[credit.end():].strip()
            first = re.split(r"[·,]|\s+공식\b", attribution, maxsplit=1)[0]
            if GENERIC_INSTITUTION.fullmatch(re.sub(r"\s+", "", first)):
                continue
            institution = re.fullmatch(r"이미지(?:·정보)?\s*:\s*([^,\n]+?)\s+공식 페이지", line.strip())
            if institution:
                credited.append(institution.group(1))
        lines.append(line)
    text = "\n".join(lines)
    # Only named-title delimiters, institution-shaped names and Latin names with a Korean particle.
    # Arbitrary news headlines, capitalized sentences and history/rotation identifiers are never tags.
    names = credited + [m.group(1) for m in re.finditer(r"[《「『]([^》」』\n]{2,60})[》」』]", text)
             if not text[:m.start()].rstrip().endswith("제목은")]
    for location in re.findall(r"(?:^|\|\s*)(?:장소|전시 안내|소장처 표기)\s+([^|\n]+)", text, re.M):
        names += location.split(" · ")
    names += [m.group() for m in INSTITUTIONS.finditer(text)]
    names += re.findall(r"(?<![\w])([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ’'-]{2,}(?:\s+[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ’'-]+){0,3})(?:은|는|이|가|의|에서|을|를)(?=\s|[.,])", text)
    return names


def _walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _content(meta: dict) -> list[dict]:
    return [row for key in ("slides", "beats") for row in meta.get(key) or []
            if isinstance(row, dict) and row.get("kind") != "end" and row.get("layout") != "end"]


def _caption_body(meta: dict) -> str:
    caption = meta.get("caption")
    if isinstance(caption, str) and caption.strip():
        lines = caption.strip().splitlines()
        while lines and (not lines[-1].strip() or re.fullmatch(r"(?:#[^\s#]+\s*)+", lines[-1].strip())):
            lines.pop()
        # Keep a hashtag mentioned in the story as text, not an extra platform hashtag.
        return re.sub(r"(?<!\w)#(?=\w)", "", "\n".join(lines)).strip()
    slides = meta.get("slides") or []
    if slides:
        cover = next((s.get("title", "") for s in slides if s.get("kind") == "cover"), "")
        edition = EDITIONS.get(meta.get("edition"), meta.get("edition") or "")
        heading = f"[ARTREND {edition}판 {str(meta.get('date') or '').replace('-', '.')}] {cover}".strip()
        return "\n\n".join([heading, "\n".join(f"{i:02d} {s['title']}" for i, s in
            enumerate((s for s in slides if s.get("kind") == "item" and s.get("title")), 1))]).strip()
    beats = [b for b in meta.get("beats") or [] if b.get("layout") not in ("hook", "end")]
    script = meta.get("script") or []
    lines = [b.get("say") or b.get("title") for b in beats] if beats else (script[1:-1] if len(script) >= 3 else script)
    return "\n\n".join([str(meta.get("title") or ""), "\n".join("· " + line for line in lines if isinstance(line, str) and line)]).strip()


def _linked_entities(meta: dict, page: dict | None, rendered: str) -> list[str]:
    urls = {url for row in [meta] + _content(meta) for url in row.get("sources") or [] if isinstance(url, str)}
    if not urls:
        return []
    if page is None:
        date, edition = meta.get("date"), meta.get("edition")
        if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or edition not in EDITIONS:
            return []
        try:
            page = json.loads((Path(FEED) / date / f"{edition}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(page, dict) or page.get("date") != date or page.get("edition") != edition:
            return []
    names = []
    for record in _walk(page):
        # Matching an enclosing story's other sources is not enough: this exact record must be linked.
        if record.get("url") not in urls:
            continue
        names += [record[k] for k in ("name", "venue", "org", "city") if isinstance(record.get(k), str)]
        for key in ("title_ko", "title"):
            names += _text_entities(record.get(key) or "")
        if record.get("venue") and (record.get("start") or record.get("end")):
            names.append(record.get("title") or "")
            names += record.get("artists") or []
    rendered = unicodedata.normalize("NFC", rendered).casefold()
    for artist in page.get("artists") or []:
        name = artist.get("name") if isinstance(artist, dict) else None
        if not isinstance(name, str):
            continue
        name_pattern = re.escape(unicodedata.normalize("NFC", name).casefold()).replace(r"\ ", r"\s+")
        linked = any(r.get("url") in urls for key in ("press", "shows", "works", "career", "reason_evidence")
                     for r in artist.get(key) or [] if isinstance(r, dict))
        if name_pattern and linked and re.search(r"(?<!\w)" + name_pattern + r"(?=$|\W|(?:은|는|이|가|의|을|를|에서)(?:\s|[.,]))", rendered):
            names.insert(0, name)
    return names


def build_hashtags(meta: dict, *, page: dict | None = None) -> list[str]:
    """Use selected-entity metadata, rendered content, then exact linked local-feed records only.

    `hashtags` on metadata or individual slides/beats is a list[str] of plain entity tag values
    (no '#'); '#'-prefixed input is accepted and normalized. Never pass whole-feed keywords here.
    No network, DB, translation or inferred aliases are used. `page` avoids rereading the local feed
    during generation; it is still filtered by the artifact's exact source URLs.
    Generic attribution, institution descriptors/particles and polluted UI headings are excluded.
    Known daily-trend artist headline templates supply only their explicitly named subject.
    """
    values = list(meta.get("hashtags") or [])
    fmt = meta.get("format") or meta.get("fmt")
    if fmt == "artist" and isinstance(meta.get("subject"), str):
        values.append(meta["subject"])
    rendered = [_caption_body(meta)] + [s for s in meta.get("script") or [] if isinstance(s, str)]
    groups = []
    for row in _content(meta):
        selected = list(row.get("hashtags") or [])
        title, kicker = row.get("title") or "", row.get("kicker") or ""
        artist_headline = ARTIST_HEADLINE.fullmatch(title)
        if artist_headline:
            selected.append(artist_headline.group(1))
        if kicker.startswith(("작가 ·", "신진 ·", "ARTIST NOTE")):
            selected.append(title)
        for label, value in row.get("rows") or []:
            if label in ("장소", "전시 안내", "소장처 표기", "기록 출처", "원제") and isinstance(value, str):
                selected += value.split(" · ")
        strings = [title, row.get("foot") or "", row.get("credit") or "", row.get("say") or ""]
        strings += [s for key in ("body", "sub") for s in row.get(key) or [] if isinstance(s, str)]
        rendered += strings
        for text in strings:
            selected += _text_entities(text)
        for text in row.get("body") or []:
            if isinstance(text, str) and text.endswith(" 공식 발표"):
                selected.append(text.removesuffix(" 공식 발표"))
        groups.append(entity_hashtags(selected))
    # Give each selected card/beat a subject before filling the budget from a single cover.
    values += [group[0] for group in groups if group]
    values += [tag for group in groups for tag in group[1:]]
    for text in rendered:
        values += _text_entities(text)
    tags = entity_hashtags(values)
    if len(tags) < MAX_HASHTAGS:
        tags = entity_hashtags(tags + _linked_entities(meta, page, "\n".join(rendered)))
    return tags


def build_caption(meta: dict) -> str:
    """Return an offline, source-grounded caption of <=2200 characters and <=5 hashtags.

    Metadata `hashtags` is list[str] with plain tag values, without '#'. Existing captions retain
    their prose but their obsolete hashtag-only suffix is replaced. Credits already in the caption
    and rendered slide/beat credits plus `image_credit` are retained ahead of hashtags; prose is
    shortened first. Raise ValueError rather than silently cut attribution that cannot itself fit.
    Existing '#' markers in protected text (including URL fragments) consume the tag budget too.
    The input metadata is never modified, so persisted artifacts need no regeneration.
    """
    body = _caption_body(meta)
    prose, credits = [], []
    for line in body.splitlines():
        (credits if CREDIT.search(line.strip()) or re.search(r"https?://", line) else prose).append(line)
    for row in _content(meta):
        for key in ("foot", "credit"):
            value = row.get(key)
            if isinstance(value, str) and CREDIT.search(value.strip()):
                credits.append(value.strip())
    image_credit = meta.get("image_credit")
    if isinstance(image_credit, str) and image_credit.strip():
        credits.append(image_credit.strip() if CREDIT.search(image_credit.strip()) else "이미지: " + image_credit.strip())
    credits = list(dict.fromkeys(line.strip() for line in credits if line.strip()))
    credit_block = "\n".join(credits)
    if len(credit_block) > MAX_CAPTION:
        raise ValueError("Caption attribution exceeds 2200 characters; shorten the attribution explicitly.")
    prose = "\n".join(prose).strip()
    existing_tags = len(re.findall(r"#[^\s#]+", prose + "\n" + credit_block))
    if existing_tags > MAX_HASHTAGS:
        raise ValueError("Caption attribution contains more than five hashtag markers; revise it explicitly.")
    tags = build_hashtags(meta)[:MAX_HASHTAGS - existing_tags]
    # Attribution is mandatory; drop optional hashtags before sacrificing a credit.
    while tags and len("\n\n".join(x for x in (credit_block, " ".join("#" + t for t in tags)) if x)) > MAX_CAPTION:
        tags.pop()
    suffix = "\n\n".join(x for x in (credit_block, " ".join("#" + t for t in tags)) if x)
    room = MAX_CAPTION - len(suffix) - (2 if suffix and prose else 0)
    if len(prose) > max(0, room):
        prose = prose[:max(0, room - 1)].rstrip() + ("…" if room > 0 else "")
    return "\n\n".join(x for x in (prose, suffix) if x)
