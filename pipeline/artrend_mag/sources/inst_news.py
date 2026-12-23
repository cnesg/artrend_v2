"""Official news, press and notice listings of museums, galleries, foundations, biennials and residencies.

The institutions' own announcements (new acquisitions, appointments, prizes, programmes, openings) are the
primary record ARTREND reads; press coverage only corroborates them. One source per institution listing,
discovered from the institution's own site (`work/dev/InstNews/discover.py`) and kept in `inst_news_sites.json`.

Access: the institution's public listing page or its RSS/Atom feed, robots.txt enforced by Fetcher, one
listing page per run (incremental) or up to 5 (initial). Stored: title, URL, date, and for feeds the
publisher's own summary cut to 300 characters. No article bodies are fetched.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from pathlib import Path

from bs4 import BeautifulSoup

from .. import db
from ._common import clean_text, parse_feed

SITES = Path(__file__).with_name("inst_news_sites.json")
PARSER_VERSION = "inst-news-2"
# Declared research bot with a contact, used only for sites whose edge drops the default python-requests UA.
BOT_UA = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
NEWS_PATH = re.compile(r"/(?:news|press|press-releases?|pressroom|press-room|stories|story|magazine|articles?|journal|blog|"
                       r"actualites?|presse|noticias|notizie|nachrichten|nieuws|imprensa|topics|info)(?:/|$)", re.I)

MONTHS = {m: i for i, names in enumerate([
    (), ("jan", "january", "janvier", "enero", "gennaio", "januar", "janeiro"), ("feb", "february", "février", "fevrier", "febrero", "febbraio", "februar", "fevereiro"),
    ("mar", "march", "mars", "marzo", "märz", "marz", "março", "marco"), ("apr", "april", "avril", "abril", "aprile"),
    ("may", "mai", "mayo", "maggio", "maio"), ("jun", "june", "juin", "junio", "giugno", "juni", "junho"),
    ("jul", "july", "juillet", "julio", "luglio", "juli", "julho"), ("aug", "august", "août", "aout", "agosto"),
    ("sep", "sept", "september", "septembre", "septiembre", "setiembre", "settembre", "setembro"),
    ("oct", "october", "octobre", "octubre", "ottobre", "oktober", "outubro"), ("nov", "november", "novembre", "noviembre", "novembro"),
    ("dec", "december", "décembre", "decembre", "diciembre", "dicembre", "dezember", "dezembro"),
]) for m in names}
_MON = "|".join(sorted((re.escape(m) for m in MONTHS), key=len, reverse=True))
DATE_PATTERNS = [
    (re.compile(r"(20\d{2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{1,2})"), ("y", "m", "d")),
    (re.compile(r"(20\d{2})\s*[年년]\s*(\d{1,2})\s*[月월]\s*(\d{1,2})\s*[日일]"), ("y", "m", "d")),
    (re.compile(rf"\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d{{2}})", re.I), ("M", "d", "y")),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th|er)?\.?\s+(?:de\s+)?({_MON})\.?,?\s+(?:de\s+)?(20\d{{2}})", re.I), ("d", "M", "y")),
    (re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](20\d{2})\b"), ("d", "m", "y")),
]
NEWS_WORD = re.compile(r"news|press|notice|announcement|journal|stories|updates|actualit|presse|notizie|noticias|novit|nachrichten|"
                       r"소식|공지|보도|알림|뉴스|プレス|ニュース|お知らせ|新着|トピックス|topics", re.I)
NAV_TEXT = re.compile(r"^(?:news|press|more|read more|view all|see all|next|previous|prev|older|newer|back|home|menu|search|"
                      r"더보기|목록|이전|다음|もっと見る|一覧|詳しく|一覧へ|more info|learn more|subscribe|newsletter|\d+)$", re.I)


CTA_TEXT = re.compile(r"^(?:learn more|read more|explore( now)?|discover( more)?|view( more| details)?|see more|click here|more|"
                      r"find out more|en savoir plus|lire la suite|mehr( erfahren)?|weiterlesen|leggi( di più)?|scopri( di più)?|"
                      r"leer más|ver más|saiba mais|詳しくはこちら|→ ?こちらから|こちら|続きを読む)\W*$", re.I)


# a card's category tag ('Review', 'Institutional Exhibition') caught as its own link
LABEL_TEXT = re.compile(r"^(?:review|interview|preview|commission|institutional exhibition|exhibition|press|news|event|events|book|"
                        r"film|podcast|video|essay|feature|announcement|art fair|fair)s?$", re.I)


def parse_date(text: str):
    t = clean_text(text or "")
    for rx, order in DATE_PATTERNS:
        m = rx.search(t)
        if not m:
            continue
        parts = dict(zip(order, m.groups()))
        try:
            mon = int(parts["m"]) if "m" in parts else MONTHS.get(parts["M"].lower().rstrip("."))
            day = dt.date(int(parts["y"]), mon, int(parts["d"]))
        except (TypeError, ValueError, KeyError):
            continue
        if dt.date(2000, 1, 1) <= day <= dt.date.today() + dt.timedelta(days=400):
            return day, m.group(0)
    return None, None


def _title_of(a, date_text: str | None) -> str:
    for sel in ("h1", "h2", "h3", "h4", "h5", "[class*=title]", "[class*=tit]", "strong", "p"):
        el = a.select_one(sel)
        if el:
            t = clean_text(el.get_text(" "))
            if len(t) >= 6:
                return t[:220]
    t = clean_text(a.get_text(" ") or a.get("title") or "")
    if date_text:
        t = clean_text(t.replace(date_text, " "))
    return t[:220]


def extract_listing(html: str, page_url: str) -> list:
    """Cards on an institution's news/press listing: same-site links with a title and a date nearby."""
    page = BeautifulSoup(html, "lxml")
    for junk in page.select("header, nav, footer, script, style, noscript, form, [role=navigation]"):
        junk.decompose()
    base = urllib.parse.urlsplit(page_url)
    host = base.netloc.lower().removeprefix("www.")
    items, seen = [], set()
    for a in page.select("a[href]"):
        href = a.get("href", "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urllib.parse.urljoin(page_url, href).split("#")[0]
        parts = urllib.parse.urlsplit(url)
        if parts.netloc.lower().removeprefix("www.") != host or url.rstrip("/") == page_url.rstrip("/"):
            continue
        if parts.path.rstrip("/") in ("", base.path.rstrip("/")) and not parts.query:
            continue
        if re.search(r"\.(?:pdf|jpe?g|png|zip|docx?)$", parts.path, re.I) or re.search(r"[?&](?:page|paged|p|pg)=\d+$", url):
            continue
        raw = clean_text(a.get_text(" "))
        cta = CTA_TEXT.match(raw)
        if (NAV_TEXT.match(raw) or len(raw) < 6) and not cta:
            continue
        date, date_text = None, None
        t = a.find("time")
        if t and t.get("datetime"):
            date, date_text = parse_date(t["datetime"])[0], clean_text(t.get_text(" "))
        if not date:
            date, date_text = parse_date(raw)
        node = a
        for _ in range(4):
            if date or node.parent is None:
                break
            node = node.parent
            txt = clean_text(node.get_text(" "))
            if len(txt) > 600:
                break
            tm = node.find("time")
            if tm and tm.get("datetime"):
                date = parse_date(tm["datetime"])[0]
            if not date:
                date, date_text = parse_date(txt)
        title = _title_of(a, date_text)
        if cta or CTA_TEXT.match(title):  # 'Learn More →' links a card whose title sits beside it
            card, title = a, ""
            for _ in range(3):
                card = card.parent
                if card is None:
                    break
                h = card.find(["h1", "h2", "h3", "h4"]) or card.select_one("[class*=title]")
                if h and not CTA_TEXT.match(clean_text(h.get_text(" "))):
                    title = clean_text(h.get_text(" "))[:220]
                    break
        if len(title) < 6 or NAV_TEXT.match(title) or LABEL_TEXT.match(title) or url in seen:
            continue
        seen.add(url)
        items.append(dict(title=title, url=url, date=date.isoformat() if date else None))
    return items


def _slug_title(url: str) -> str | None:
    seg = [x for x in urllib.parse.urlsplit(url).path.split("/") if x]
    if not seg:
        return None
    t = re.sub(r"\.(?:html?|php|aspx?)$", "", urllib.parse.unquote(seg[-1]))
    t = re.sub(r"(?:^|[-_])\d{5,}(?=[-_]|$)", " ", t)
    t = re.sub(r"[-_+]+", " ", t).strip()
    t = re.sub(r"(?<=\w) s(?= )", "'s", t)  # 'renoir-s-the-umbrellas' -> "renoir's the umbrellas"
    if len(t) < 8 or not re.search(r"[^\W\d_]{3}", t):
        return None
    return t[:1].upper() + t[1:]


def _sitemap_locs(xml: bytes) -> list:
    soup = BeautifulSoup(xml, "xml")
    out = []
    for node in soup.find_all(["sitemap", "url"]):
        loc = node.find("loc")
        if loc and loc.text.strip():
            lm = node.find("lastmod")
            out.append((node.name, loc.text.strip(), (lm.text.strip()[:10] if lm else None)))
    return out


def sitemap_items(f, site: str, limit: int = 60):
    """News/press pages listed in the site's own sitemap with their lastmod: (items, sitemap url used).
    For sites whose listing is rendered by script. Titles come from the URL slug (no page fetched)."""
    base = site.rstrip("/")
    maps = []
    try:
        rb = f.get(base + "/robots.txt", conditional=False)
        maps = [ln.split(":", 1)[1].strip() for ln in rb.text.splitlines() if ln.lower().startswith("sitemap:")]
    except Exception:  # robots already read by the fetcher; a missing file only means no advertised sitemap
        pass
    queue, used, items, resp = (maps or [base + "/sitemap.xml"])[:3], None, [], None
    seen = 0
    while queue and seen < 6:
        url = queue.pop(0)
        seen += 1
        r = f.get(url, conditional=False)
        locs = _sitemap_locs(r.content)
        subs = [x for x in locs if x[0] == "sitemap"]
        if subs:
            newsy = [x for x in subs if NEWS_PATH.search("/" + x[1].rsplit("/", 1)[-1].replace("-", "/").replace("_", "/") + "/")
                     or re.search(r"news|press|post|article|stor|magazine|blog|actualit|noticia|presse", x[1].rsplit("/", 1)[-1], re.I)]
            pick = newsy or sorted(subs, key=lambda x: x[2] or "", reverse=True)[:2]
            queue = [x[1] for x in pick[:3]] + queue
            continue
        got, slugs = [], {i["url"].rstrip("/").rsplit("/", 1)[-1] for i in items}
        # English or language-less copies first, so the '/zh/', '/ko/' twins of one post are dropped as duplicates
        locs.sort(key=lambda x: (not re.search(r"/en/", x[1]) and bool(re.search(r"/[a-z]{2}(?:-[a-z]{2})?/", x[1])), x[1]))
        for _, loc, lastmod in locs:
            path_s = urllib.parse.urlsplit(loc).path
            if not lastmod or not NEWS_PATH.search(path_s + "/"):
                continue
            path = [x for x in path_s.split("/") if x]
            if len(path) < 2:
                continue  # the listing itself, not an item
            slug = path[-1]
            if slug in slugs:
                continue
            # lastmod is the last edit, not the posting: a date in the path wins, and an old post re-saved this
            # year ('swedish-acquisitions-2021') is not news
            m = re.search(r"/(20\d{2})/(\d{1,2})/(\d{1,2})(?:/|$)", path_s) or re.search(r"(20\d{2})-(\d{2})-(\d{2})", path_s)
            date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else lastmod
            years = [int(y) for y in re.findall(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", slug)]
            if years and max(years) < int(lastmod[:4]) - 1:
                continue
            title = _slug_title(loc)
            if title:
                slugs.add(slug)
                got.append(dict(title=title, url=loc, date=date, from_lastmod=not m))
        if got:
            used, resp = used or url, resp or r
            items += got
    # a day on which many old posts were re-saved at once (site migration) says nothing about when they were posted
    per_day = {}
    for i in items:
        if i.pop("from_lastmod"):
            per_day[i["date"]] = per_day.get(i["date"], 0) + 1
            i["bulk"] = True
    items = [i for i in items if not (i.pop("bulk", False) and per_day[i["date"]] > 5)]
    items.sort(key=lambda i: i["date"], reverse=True)
    return items[:limit], used, resp


PAGE_TITLE_SUFFIX = re.compile(r"\s+[|–—-]\s+[^|–—]{2,60}$")


def page_meta(f, url: str):
    """og:title (or <title> without the site name) and article:published_time of one post."""
    r = f.get(url, conditional=False)
    soup = BeautifulSoup(r.text, "lxml")
    og = soup.find("meta", property="og:title")
    title = clean_text(og["content"]) if og and og.get("content") else clean_text(soup.title.get_text(" ")) if soup.title else ""
    for _ in range(2):  # 'Linked Lives | Stories | National Gallery'
        m = PAGE_TITLE_SUFFIX.search(title)
        if not m or len(m.group(0)) > 32 or m.start() < 8:
            break
        title = title[:m.start()]
    pub = soup.find("meta", property="article:published_time")
    date = (pub.get("content") or "")[:10] if pub else None
    return (title[:220] or None), (date if date and re.match(r"20\d{2}-\d{2}-\d{2}$", date) else None)


def load_sites() -> list:
    if not SITES.exists():
        return []
    return json.loads(SITES.read_text(encoding="utf-8"))


_SITES = {s["source_id"]: s for s in load_sites()}
SOURCES = [dict(
    source_id=s["source_id"], blueprint_data_id=None, blueprint_org_id=None,
    name=f"{s['name']} — official news", owner_group=s["name"], source_kind=s["kind"], region_scope=s["region"],
    country_codes=s.get("countries"), access_method="rss" if s["method"] == "feed" else "html", base_url=s["base"],
    entry_url=s["url"], terms_url=s.get("terms"), text_storage_policy="raw_internal", priority="P1",
    st_official_doc="n/a(official public listing)",
    st_collection_terms="institution's own public news/press listing; listing metadata only (title, date, URL), robots enforced",
    st_image_terms="images not stored; listing images are not collected",
    max_requests=30, notes=f"discovered from {s.get('parent')} ({s.get('found_via')}); work/dev/InstNews",
    **({"extra_headers": {"User-Agent": BOT_UA}} if s.get("ua") == "bot" else {}),
) for s in _SITES.values()]


def _store(ctx, site, items, resp):
    ctx.count("fetched", len(items))
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    # Listings that print no dates (경기도미술관 notices, Getty news) are dated by the day a post first appeared on them.
    # The first run is the baseline and stays undated: those posts were already there, nobody knows since when.
    first_seen = None
    if site.get("dating") == "first_seen":
        have = {r[0]: (r[1], r[2]) for r in ctx.con.execute(
            "SELECT canonical_url, published_at, type_basis FROM articles WHERE source_id=?", (ctx.source_id,))}
        first_seen = (have, dt.date.today().isoformat()) if have else None
    for it in items:
        if it["date"] and it["date"] > tomorrow:
            it["date"] = None  # a future date on a listing card is a show's closing date, not when it was posted
        basis = f"official {site['method']} listing"
        if not it["date"] and first_seen:
            if it["url"] in first_seen[0]:  # a later run keeps the day the post was first seen
                it["date"], basis = first_seen[0][it["url"]][0], first_seen[0][it["url"]][1] or basis
            else:
                it["date"], basis = first_seen[1], basis + "; date = first seen (listing shows none)"
        ev = ctx.evidence(resp, locator=f"official news {site['method']}: {it['title'][:120]}", excerpt=it["date"])
        db.upsert_article(ctx.con, ctx.stats, source_id=ctx.source_id, canonical_url=it["url"], title=it["title"],
                          published_at=it["date"], publisher=site["name"], owner_group=site["name"],
                          article_type="announcement", type_basis=basis, lang=site.get("lang"),
                          excerpt=it.get("excerpt"))
        ctx.count("parsed")
    ctx.con.commit()


def collect(ctx):
    site = _SITES[ctx.source_id]
    if site["method"] == "sitemap":
        items, used, resp = sitemap_items(ctx.fetcher, site["base"])
        # slug titles are rough: read the real title of the few recent posts not yet stored (one page each, capped)
        have = {r[0] for r in ctx.con.execute("SELECT canonical_url FROM articles WHERE source_id=?", (ctx.source_id,))}
        recent = (dt.date.today() - dt.timedelta(days=45)).isoformat()
        budget = 15
        for it in items:
            if budget <= 0 or it["url"] in have or it["date"] < recent:
                continue
            budget -= 1
            try:
                title, date = page_meta(ctx.fetcher, it["url"])
            except Exception:  # a post that fails keeps its slug title; the listing is still the record
                continue
            if title and len(title) >= 6:
                it["title"] = title
            if date:
                it["date"] = date
        if resp is not None:
            _store(ctx, site, items, resp)
        ctx.note(f"official sitemap {used}; news/press URLs with lastmod, titles from URL slugs; metadata only")
        return
    url, pages = site["url"], 1 if ctx.mode == "incremental" else 5
    for n in range(pages):
        resp = ctx.fetch(url)
        if site["method"] == "feed":
            items = [dict(title=i["title"], url=i["link"], date=(i.get("published") or i.get("updated") or "")[:10] or None,
                          excerpt=(i.get("summary") or "")[:300] or None) for i in parse_feed(resp.content) if i.get("title") and i.get("link")]
        else:
            items = [dict(it, excerpt=None) for it in extract_listing(resp.text, resp.url)]
            items = [it for it in items if it["date"]] if sum(1 for it in items if it["date"]) >= 3 else items
        _store(ctx, site, items, resp)
        if site["method"] == "feed" or ctx.mode == "incremental":
            break
        nxt = BeautifulSoup(resp.text, "lxml").select_one('a[rel="next"], link[rel="next"]')
        if not nxt or not nxt.get("href"):
            break
        url = urllib.parse.urljoin(resp.url, nxt["href"])
    ctx.note(f"official {site['method']} listing {site['url']}; metadata only")
