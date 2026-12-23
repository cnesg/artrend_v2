"""Japanese and international art news METADATA from publishers' own public RSS feeds (Blueprint D32).

Replaces the Japanese/English part of the original v2v Google News RSS channel (imported up to 2026-10-19 as
`legacy_v2v_artnews`), which cannot be continued: news.google.com robots.txt disallows every /rss path.
Candidates were probed on 2026-10-29 (robots + one feed request) and their terms scanned for crawler clauses.

metadata_only: title, canonical URL, author, published_at, categories. No bodies, excerpts or images.
General news/culture feeds keep only items whose title or category carries an art word (`type_basis` records it);
art-specialist feeds are kept whole. RSS shows the latest items only, so history accumulates from incremental runs.

Registered but disabled (permission): The Guardian (terms forbid crawlers/scrapers and other automated data
gathering), The New York Times (terms forbid text-and-data mining and ignoring exclusion protocols), South China
Morning Post (terms forbid any automated system). Guardian and NYT offer official APIs that need a key.
Not registered: artnet, Artsy, Smithsonian (terms pages return 403 to the project crawler, so terms could not be read).
"""
from __future__ import annotations

import re

from .kr_news import collect_feed

PARSER_VERSION = "gl_news-1"

# Japanese: kanji/kana words; Latin: word-bounded English/French art words.
_JA = re.compile(r"美術|展覧会|個展|企画展|回顧展|写真展|アート|ギャラリー|画家|彫刻|絵画|版画|現代美術|ビエンナーレ|トリエンナーレ|"
                 r"芸術祭|美術館|キュレーター|学芸員|オークション|工芸|陶芸|浮世絵|日本画|洋画")
_LATIN = re.compile(r"\b(art|arts|artist|artists|artwork|artworks|exhibition|exhibitions|exhibit|museum|museums|gallery|galleries|"
                    r"painting|paintings|painter|sculpture|sculptor|biennale|biennial|triennial|retrospective|curator|auction|"
                    r"photography|installation|drawing|drawings|art fair|frieze|art basel|exposition|musée|peintre|peinture|"
                    r"artiste|sculpteur|galerie|rétrospective|"
                    # German, Spanish, Italian, Portuguese, Dutch
                    r"kunst|künstler|künstlerin|ausstellung|kunstmuseum|kunsthalle|maler|malerin|bildhauer|kunstmesse|kurator|kuratorin|"
                    r"arte|artista|artistas|exposición|exposicion|exposição|museo|museu|galería|galeria|pintor|pintora|pintura|escultura|"
                    r"escultor|bienal|mostra|pittore|pittrice|scultore|kunstenaar|tentoonstelling|schilder|beeldhouwer)\b", re.I)
# "art" alone also names film/music/'state-of-the-art' stories; it admits an item only with a second art word.
_WEAK = {"art", "arts", "drawing", "exhibit", "installation", "photography", "kunst", "arte", "mostra", "pintura", "museo", "museu"}
# Section labels that mark a whole category as art (Le Monde 'Arts', BBC 'Entertainment & Arts' is NOT enough).
_ART_CATEGORY = re.compile(r"^(art|arts|art and design|artanddesign|美術|アート)$", re.I)


def art_match_world(title: str, categories) -> str | None:
    text = title or ""
    m = _JA.search(text)
    if m:
        return m.group(0)
    words = [w.group(0).lower() for w in _LATIN.finditer(text)]
    strong = [w for w in words if w not in _WEAK]
    if strong:
        return strong[0]
    if len(set(words)) >= 2:
        return "+".join(sorted(set(words)))
    for c in categories:
        if _ART_CATEGORY.match((c or "").strip()):
            return f"category:{c.strip()}"
    return None


def _row(source_id, name, publisher, entry_url, base_url, terms_url, region, country, lang, art_filter=True,
         terms_note="terms scanned 2026-10-29: no crawler/scraper clause found; only the official RSS feed is polled "
                    "(robots allows it) and title/link/date/author/category are kept for internal discovery",
         **kw):
    row = dict(source_id=source_id, blueprint_data_id="D32", blueprint_org_id=None, name=name, owner_group=publisher,
               source_kind="media", region_scope=region, country_codes=country, access_method="rss", base_url=base_url,
               entry_url=entry_url, terms_url=terms_url, text_storage_policy="metadata_only", priority="P1",
               st_official_doc="n/a(official RSS feed)", st_collection_terms=terms_note,
               st_image_terms="images not collected", max_requests=6, publisher=publisher, art_filter=art_filter,
               lang=lang, notes=("general feed filtered by art words" if art_filter else "art-specialist outlet; all items kept"))
    row.update(kw)
    return row


_DISABLED = dict(disabled="Terms forbid automated collection; permission (or the official keyed API) required",
                 operational_state="blocked_permission")

SOURCES = [
    # Japan
    _row("jp_asahi_culture_rss", "朝日新聞 文化 — RSS", "朝日新聞", "https://www.asahi.com/rss/asahi/culture.rdf",
         "https://www.asahi.com", "https://www.asahi.com/policy/", "JP", "JP", "ja"),
    _row("jp_sankei_life_rss", "産経新聞 ライフ — RSS", "産経新聞",
         "https://www.sankei.com/arc/outboundfeeds/rss/category/life/?outputType=xml", "https://www.sankei.com", None,
         "JP", "JP", "ja", terms_note="terms page not located (/policy/ 404); official RSS only, metadata only"),
    _row("jp_thisisgallery_rss", "This is Gallery Media — RSS", "This is Gallery",
         "https://media.thisisgallery.com/feed", "https://media.thisisgallery.com", None, "JP", "JP", "ja", art_filter=False,
         terms_note="terms page not located; gallery-guide media, official RSS only, metadata only"),
    _row("jp_spoon_tamago_rss", "Spoon & Tamago — RSS", "Spoon & Tamago", "https://www.spoon-tamago.com/feed/",
         "https://www.spoon-tamago.com", None, "JP", "JP", "en",
         terms_note="terms page not located; English-language Japanese art/design blog, official RSS only, metadata only"),
    # Added 2026-11-17 after work/dev/FeedProbe (robots allow the feed; terms scanned, no crawler/TDM clause found)
    _row("jp_artnewsjapan_rss", "ARTnews JAPAN — RSS", "ARTnews JAPAN", "https://artnewsjapan.com/feed", "https://artnewsjapan.com", None,
         "JP", "JP", "ja", art_filter=False, terms_note="terms page not located; official RSS only, metadata only"),
    _row("jp_nippon_com_rss", "nippon.com — RSS", "nippon.com", "https://www.nippon.com/ja/feed/", "https://www.nippon.com", None,
         "JP", "JP", "ja", terms_note="terms page not located; general feed filtered by art words, metadata only"),
    _row("jp_mainichi_rss", "毎日新聞 速報 — RSS", "毎日新聞", "https://mainichi.jp/rss/etc/mainichi-flash.rss", "https://mainichi.jp", None,
         "JP", "JP", "ja", terms_note="terms page not located; general feed filtered by art words, metadata only"),
    _row("jp_casabrutus_rss", "Casa BRUTUS — RSS", "Casa BRUTUS", "https://casabrutus.com/feed", "https://casabrutus.com", None,
         "JP", "JP", "ja", terms_note="terms page not located; design/culture feed filtered by art words, metadata only"),
    # Added 2026-11-24: robots allows all, terms page not located; Tokyo Art Beat (terms 9.1(l) no unauthorised download),
    # Wallpaper* (Future plc terms forbid bots), Japan Times and Tokyo Weekender (403) rejected the same day
    _row("jp_cinra_rss", "CINRA — RSS", "CINRA", "https://www.cinra.net/feed", "https://www.cinra.net", None, "JP", "JP", "ja",
         terms_note="terms page not located (/terms 404); culture feed filtered by art words, metadata only"),
    # Added 2026-11-24 (second JP pass): robots allow, no crawler/TDM clause in the publishers' terms. Rejected: 美術展ナビ
    # (terms ban crawling/TDM), インターネットミュージアム (written consent for any use), FASHIONSNAP (bans robot collection),
    # Hearst 婦人画報 (terms unreadable, 502), GQ Japan; HuffPost JP / Business Insider JP / Japan Forward carry ~no art items
    _row("jp_brutus_rss", "BRUTUS — RSS", "マガジンハウス", "https://brutus.jp/feed/", "https://brutus.jp", "https://magazineworld.jp/info/privacy/",
         "JP", "JP", "ja", terms_note="publisher pages scanned 2026-11-24: no crawler/TDM clause; culture feed filtered by art words"),
    _row("jp_japaaan_rss", "Japaaan — RSS", "Japaaan", "https://mag.japaaan.com/feed", "https://mag.japaaan.com", None, "JP", "JP", "ja",
         terms_note="terms page not located; Japanese culture/ukiyo-e magazine feed filtered by art words, metadata only"),
    _row("jp_tokyogendai_rss", "Tokyo Gendai — official news RSS", "Tokyo Gendai", "https://tokyogendai.com/feed/", "https://tokyogendai.com",
         None, "JP", "JP", "en", art_filter=False, source_kind="fair",
         terms_note="art fair's own news feed; terms page not located; metadata only"),
    _row("jp_ack_rss", "Art Collaboration Kyoto — official news RSS", "Art Collaboration Kyoto", "https://a-c-k.jp/feed/", "https://a-c-k.jp",
         None, "JP", "JP", "ja", art_filter=False, source_kind="fair",
         terms_note="art fair's own news feed; terms page not located; metadata only"),
    _row("am_cbc_arts_rss", "CBC Arts — RSS", "CBC", "https://www.cbc.ca/webfeed/rss/rss-arts", "https://www.cbc.ca",
         "https://www.cbc.ca/aboutcbc/discover/termsofuse.html", "AMERICAS", "CA", "en"),
    _row("gl_galerie_rss", "Galerie Magazine — RSS", "Galerie", "https://www.galeriemagazine.com/feed/", "https://www.galeriemagazine.com",
         None, "GLOBAL", "US", "en", art_filter=False, terms_note="terms page not located; official RSS only, metadata only"),
    _row("gl_artandobject_rss", "Art & Object — RSS", "Art & Object", "https://www.artandobject.com/rss.xml", "https://www.artandobject.com",
         None, "GLOBAL", "US", "en", art_filter=False, terms_note="terms page not located; official RSS only, metadata only"),
    _row("gl_artsjournal_visual_rss", "ArtsJournal Visual — RSS", "ArtsJournal", "https://www.artsjournal.com/category/visual/feed",
         "https://www.artsjournal.com", "https://www.artsjournal.com/about", "GLOBAL", "US", "en", art_filter=False),
    _row("gl_designboom_art_rss", "designboom art — RSS", "designboom", "https://www.designboom.com/art/feed/", "https://www.designboom.com",
         None, "GLOBAL", "IT", "en", art_filter=False, terms_note="terms page not located; art section feed, metadata only"),
    _row("eu_weltkunst_rss", "WELTKUNST — RSS", "WELTKUNST", "https://www.weltkunst.de/feed", "https://www.weltkunst.de",
         "https://www.weltkunst.de/agb", "EUROPE", "DE", "de", art_filter=False),
    # Rejected 2026-11-17: NPR (no scraping, no AI use), LA Times (no scraping/data mining), Connaissance des Arts and Le
    # Journal des Arts (TDM-RESERVATION:1). artdaily.com: feed items carry no date.
    # International
    _row("gl_observer_arts_rss", "Observer Arts — RSS", "Observer", "https://observer.com/arts/feed/", "https://observer.com",
         "https://observer.com/terms-of-service/", "GLOBAL", "US", "en", art_filter=False),
    _row("gl_colossal_rss", "Colossal — RSS", "Colossal", "https://www.thisiscolossal.com/feed/", "https://www.thisiscolossal.com",
         "https://www.thisiscolossal.com/terms-of-service/", "GLOBAL", "US", "en", art_filter=False),
    _row("gl_bbc_arts_rss", "BBC Entertainment & Arts — RSS", "BBC", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
         "https://www.bbc.co.uk", "https://www.bbc.co.uk/usingthebbc/terms", "GLOBAL", "GB", "en"),
    _row("eu_lemonde_arts_rss", "Le Monde Arts — RSS", "Le Monde", "https://www.lemonde.fr/arts/rss_full.xml",
         "https://www.lemonde.fr", "https://www.lemonde.fr/cgv", "EUROPE", "FR", "fr", art_filter=False,
         terms_note="CGV page scanned (short page, no crawler clause found); official arts RSS only, metadata only"),
    # Added 2026-11-18 (work/dev/FeedProbe/probe2.py): major newspapers' culture sections and the two largest art-news
    # sites, official RSS only, metadata only, internal use (publishable=0) as authorised by the owner on 2026-11-18.
    # Rejected the same day: The New Yorker, Der Spiegel, NZZ, 美術展ナビ (terms forbid crawling / TDM), Corriere
    # (data-mining policy; feed stale), Die Zeit and El Universal (robots disallow the feed), Japan Times (403),
    # Telegraph / Independent / PBS (feed empty or stale).
    _row("gl_artnet_news_rss", "Artnet News — RSS", "Artnet", "https://news.artnet.com/feed", "https://news.artnet.com",
         "https://www.artnet.com/about/termsandconditions.aspx", "GLOBAL", "US", "en", art_filter=False,
         terms_note="terms page returns 403 to the project crawler (unread); official RSS only, metadata only, internal use"),
    _row("gl_artsy_news_rss", "Artsy Editorial News — RSS", "Artsy", "https://www.artsy.net/rss/news", "https://www.artsy.net",
         "https://www.artsy.net/terms", "GLOBAL", "US", "en", art_filter=False,
         terms_note="terms page returns 403 to the project crawler (unread); official RSS only, metadata only, internal use"),
    _row("jp_nhk_culture_rss", "NHK ニュース 文化・エンタメ — RSS", "NHK", "https://www.nhk.or.jp/rss/news/cat2.xml", "https://www.nhk.or.jp",
         "https://www.nhk.or.jp/rules/", "JP", "JP", "ja", disabled="robots.txt disallows the project crawler for this feed (2026-11-18)", operational_state="blocked_access"),
    _row("am_folha_ilustrada_rss", "Folha de S.Paulo Ilustrada — RSS", "Folha de S.Paulo", "https://feeds.folha.uol.com.br/ilustrada/rss091.xml",
         "https://www1.folha.uol.com.br", None, "AMERICAS", "BR", "pt", terms_note="terms page not located; official RSS only, metadata only"),
    _row("am_clarin_cultura_rss", "Clarín Cultura — RSS", "Clarín", "https://www.clarin.com/rss/cultura/", "https://www.clarin.com", None,
         "AMERICAS", "AR", "es", terms_note="terms page not located; official RSS only, metadata only"),
    _row("am_globeandmail_arts_rss", "The Globe and Mail Arts — RSS", "The Globe and Mail",
         "https://www.theglobeandmail.com/arc/outboundfeeds/rss/category/arts/", "https://www.theglobeandmail.com", None,
         "AMERICAS", "CA", "en", terms_note="terms page not located; official RSS only, metadata only"),
    _row("eu_faz_kunst_rss", "FAZ Feuilleton Kunst und Architektur — RSS", "Frankfurter Allgemeine",
         "https://www.faz.net/rss/aktuell/feuilleton/kunst-und-architektur/", "https://www.faz.net", None, "EUROPE", "DE", "de",
         terms_note="terms page not located; official art-section RSS only, metadata only"),
    _row("eu_sz_kultur_rss", "Süddeutsche Zeitung Kultur — RSS", "Süddeutsche Zeitung", "https://rss.sueddeutsche.de/rss/Kultur",
         "https://www.sueddeutsche.de", "https://www.sueddeutsche.de/service/nutzungsbedingungen", "EUROPE", "DE", "de"),
    _row("eu_figaro_culture_rss", "Le Figaro Culture — RSS", "Le Figaro", "https://www.lefigaro.fr/rss/figaro_culture.xml",
         "https://www.lefigaro.fr", None, "EUROPE", "FR", "fr", terms_note="terms page not located; official RSS only, metadata only"),
    _row("eu_liberation_culture_rss", "Libération Culture — RSS", "Libération",
         "https://www.liberation.fr/arc/outboundfeeds/rss-all/category/culture/?outputType=xml", "https://www.liberation.fr", None,
         "EUROPE", "FR", "fr", terms_note="terms page returns 403 (unread); official RSS only, metadata only, internal use"),
    _row("eu_france24_culture_rss", "France 24 Culture — RSS", "France 24", "https://www.france24.com/en/culture/rss",
         "https://www.france24.com", None, "EUROPE", "FR", "en", terms_note="terms page not located; official RSS only, metadata only"),
    _row("eu_dw_culture_rss", "DW Culture — RSS", "Deutsche Welle", "https://rss.dw.com/rdf/rss-en-cul", "https://www.dw.com", None,
         "EUROPE", "DE", "en", terms_note="terms page not located; official RSS only, metadata only"),
    _row("eu_euronews_culture_rss", "Euronews Culture — RSS", "Euronews", "https://www.euronews.com/rss?level=vertical&name=culture",
         "https://www.euronews.com", "https://www.euronews.com/terms-and-conditions", "EUROPE", "FR", "en", disabled="feed answers HTTP 406 to the project crawler (2026-11-18)", operational_state="blocked_access"),
    _row("eu_repubblica_cultura_rss", "la Repubblica Cultura — RSS", "la Repubblica", "https://www.repubblica.it/rss/cultura/rss2.0.xml",
         "https://www.repubblica.it", None, "EUROPE", "IT", "it", terms_note="terms page not located; official RSS only, metadata only"),
    _row("eu_elpais_cultura_rss", "El País Cultura — RSS", "El País",
         "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/cultura/portada", "https://elpais.com",
         "https://elpais.com/info/aviso-legal/", "EUROPE", "ES", "es", disabled="feeds.elpais.com robots.txt not served to the project crawler (2026-11-18)", operational_state="blocked_access"),
    _row("eu_abc_arte_rss", "ABC Cultura Arte — RSS", "ABC", "https://www.abc.es/rss/2.0/cultura/arte/", "https://www.abc.es",
         "https://www.abc.es/contenidos/aviso-legal/", "EUROPE", "ES", "es", art_filter=False),
    _row("eu_nrc_rss", "NRC — RSS", "NRC", "https://www.nrc.nl/rss/", "https://www.nrc.nl", None, "EUROPE", "NL", "nl",
         terms_note="terms page not located; general feed filtered by art words, metadata only"),
    # Disabled: explicit anti-crawler / anti-TDM terms (kept in the registry so the decision is visible)
    _row("gl_guardian_art_rss", "The Guardian Art & design — RSS", "The Guardian", "https://www.theguardian.com/artanddesign/rss",
         "https://www.theguardian.com", "https://www.theguardian.com/help/terms-of-service", "GLOBAL", "GB", "en",
         terms_note="RESTRICTIVE: terms forbid 'spider', 'crawler' or other automated device for data gathering, scraping or "
                    "extraction on the Guardian Site; use the keyed Guardian Open Platform API instead", **_DISABLED),
    _row("gl_nyt_art_rss", "The New York Times Art & Design — RSS", "The New York Times",
         "https://rss.nytimes.com/services/xml/rss/nyt/ArtandDesign.xml", "https://www.nytimes.com",
         "https://help.nytimes.com/hc/en-us/articles/115014893428-Terms-of-Service", "GLOBAL", "US", "en",
         terms_note="RESTRICTIVE: terms forbid text and data mining and failing to abide by the Robots Exclusion Protocol; "
                    "use the keyed NYT developer API instead", **_DISABLED),
    _row("gl_scmp_arts_rss", "South China Morning Post Arts — RSS", "SCMP", "https://www.scmp.com/rss/322296/feed",
         "https://www.scmp.com", "https://www.scmp.com/terms-conditions", "ASIA", "HK", "en",
         terms_note="RESTRICTIVE: terms prohibit 'any automated system (including web crawlers, spiders, or scrapers) to "
                    "access, extract, or index SCMP Content for any purpose'", **_DISABLED),
]


def collect(ctx):
    return collect_feed(ctx, art_match_world, default_lang="en")
