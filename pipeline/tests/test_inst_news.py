import unittest

from artrend_mag.sources import inst_news as N


class _Resp:
    def __init__(self, body: str):
        self.content = body.encode()
        self.text = body


class _Fetcher:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, **kw):
        if url not in self.pages:
            raise KeyError(url)
        return _Resp(self.pages[url])


def _urlset(rows):
    return "<?xml version='1.0'?><urlset>" + "".join(
        f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" for u, m in rows) + "</urlset>"


class SitemapTest(unittest.TestCase):
    def test_news_urls_dated_deduped_and_resaves_dropped(self):
        rows = [
            ("https://m.org/en/press/2026/07/07/museum-prize-2026", "2026-11-13"),   # date in path wins
            ("https://m.org/de/presse/2026/07/07/museum-prize-2026", "2026-11-13"),  # same post in German
            ("https://m.org/en/news/swedish-acquisitions-2021", "2026-10-12"),       # old post re-saved
            ("https://m.org/en/news/new-director-appointed", "2026-11-02"),
            ("https://m.org/en/visit/opening-hours-and-tickets", "2026-11-10"),      # not a news path
            ("https://m.org/en/news", "2026-11-10"),                                  # the listing itself
        ]
        f = _Fetcher({"https://m.org/robots.txt": "Sitemap: https://m.org/sitemap.xml",
                      "https://m.org/sitemap.xml": _urlset(rows)})
        items, used, _ = N.sitemap_items(f, "https://m.org")
        self.assertEqual(used, "https://m.org/sitemap.xml")
        self.assertEqual([(i["date"], i["title"]) for i in items],
                         [("2026-11-02", "New director appointed"), ("2026-07-07", "Museum prize 2026")])

    def test_bulk_resave_day_is_not_a_posting_date(self):
        rows = [(f"https://m.org/en/news/artist-number-{w}", "2026-10-08") for w in "abcdefg"]
        rows.append(("https://m.org/en/news/major-gift-announced", "2026-11-12"))
        f = _Fetcher({"https://m.org/robots.txt": "", "https://m.org/sitemap.xml": _urlset(rows)})
        items, _, _ = N.sitemap_items(f, "https://m.org")
        self.assertEqual([i["title"] for i in items], ["Major gift announced"])


class ListingTest(unittest.TestCase):
    def test_learn_more_links_take_the_card_heading(self):
        html = """<main>
          <div class="card"><h3>Arthur Jafa: I Am Tony</h3><time datetime="2026-09-24">Sep 24, 2026</time>
            <a href="/news/aj-i-am-tony/">Learn More →</a></div>
          <div class="card"><h3>Gladstone Seoul moves to Hannam-dong</h3><span>October 2, 2026</span>
            <a href="/news/gladstone-seoul/">Learn More →</a></div>
        </main>"""
        items = N.extract_listing(html, "https://g.com/news")
        self.assertEqual([(i["title"], i["date"]) for i in items],
                         [("Arthur Jafa: I Am Tony", "2026-09-24"), ("Gladstone Seoul moves to Hannam-dong", "2026-10-02")])

    def test_slug_title_keeps_years_and_possessives(self):
        self.assertEqual(N._slug_title("https://x.org/stories/renoir-s-the-umbrellas"), "Renoir's the umbrellas")
        self.assertEqual(N._slug_title("https://x.org/press/season-2027-announced-48213"), "Season 2027 announced")
        self.assertIsNone(N._slug_title("https://x.org/news/12345"))

    def test_page_title_suffix(self):
        self.assertEqual(N.PAGE_TITLE_SUFFIX.sub("", "25 million SEK to buy art | Moderna Museet"), "25 million SEK to buy art")
        self.assertEqual(N.PAGE_TITLE_SUFFIX.sub("", "Rudi Fuchs 1942-2026"), "Rudi Fuchs 1942-2026")


if __name__ == "__main__":
    unittest.main()


class FirstSeenTest(unittest.TestCase):
    """A listing without dates: baseline undated, later posts dated the day they first appear, and kept on reruns."""

    class Ctx:
        source_id = "news_example_org"

        def __init__(self, con):
            self.con, self.stats = con, {}

        def count(self, *a):
            pass

        def evidence(self, *a, **k):
            return None

    def test_first_seen_dating(self):
        import datetime as dt
        import tempfile
        from pathlib import Path
        from artrend_mag import db
        site = dict(name="Example Museum", method="html", dating="first_seen", lang="en")
        with tempfile.TemporaryDirectory() as directory:
            con = db.connect(Path(directory) / "scratch.sqlite")
            db.init_schema(con)
            src = N.SOURCES[0]
            db.upsert_source(con, "news_example_org", **{k: v for k, v in src.items() if k in db.SOURCE_FIELDS})
            ctx = self.Ctx(con)
            old = dict(title="Holiday opening hours", url="https://example.org/n/1", date=None)
            N._store(ctx, site, [dict(old)], None)
            new = dict(title="New director appointed", url="https://example.org/n/2", date=None)
            N._store(ctx, site, [dict(old), dict(new)], None)
            N._store(ctx, site, [dict(old), dict(new)], None)
            got = dict(con.execute("SELECT canonical_url, published_at FROM articles").fetchall())
            self.assertIsNone(got["https://example.org/n/1"])
            self.assertEqual(got["https://example.org/n/2"], dt.date.today().isoformat())
            basis = con.execute("SELECT type_basis FROM articles WHERE canonical_url=?", (new["url"],)).fetchone()[0]
            self.assertIn("first seen", basis)
            con.close()
