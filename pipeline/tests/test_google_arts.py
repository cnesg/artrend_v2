"""Offline contracts using markup inspected on public Google Arts & Culture pages."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from xml.sax.saxutils import escape

from artrend_mag import db
from artrend_mag.http import Blocked, FetchError, Response
from artrend_mag.sources import google_arts as google

NOW = "2026-11-25T15:00:00+09:00"
LATER = "2026-12-26T15:00:00+09:00"
WORK_URL = google.BASE + "/asset/selflessness/dgGNiC9LTF9F8A"
ARTIST_URL = google.BASE + "/entity/yokoyama-taikan/m077krg?categoryId=artist"
LEAF_URL = "https://www.gstatic.com/culturalinstitute/sitemaps/artsandculture_google_com/sitemap-000.xml"
IMAGE_URL = "https://lh3.googleusercontent.com/ci/test-image"
PROSE = "UNLICENSED_DESCRIPTION_SENTINEL: an invented biography claims a birth in 1700 and a new show in 2026."
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"


def _row(label, value):
    return f'<li class="XD0Pkb"><span class="PUhAff">{label}:</span> {value}</li>'


def _work(title="Selflessness", date="1897", medium="ink and light color on silk / framed",
          rights="Adachi Museum of Art, Terms &amp; Conditions", relations=True, artist_url=ARTIST_URL,
          footer=""):
    creator = f'<h2 class="SThaNc"><a href="{artist_url}">Yokoyama Taikan</a><span>1897</span></h2>' if relations else ""
    holder = ('<a class="Kpczfc" href="/partner/adachi-museum-of-art"><h3>Adachi Museum of Art'
              '<br><span>Yasugi, Shimane, Japan</span></h3></a>') if relations else ""
    fields = [
        _row("Title", title), _row("Creator Lifespan", "1868 - 1958"),
        _row("Creator Nationality", "Japanese"), _row("Date Created", date),
        _row("Physical Dimensions", "w46.7 x h75.4 cm"), _row("Type", "Japanese Painting"),
        _row("Rights", rights), _row("Credit Line", "Museum credit"), _row("Medium", medium),
        _row("External Link", '<a href="https://www.adachi-museum.or.jp/en/archives/collection/yokoyama_taikan">View work</a>'),
        _row("Description", PROSE),
    ]
    if relations:
        fields.append(_row("Painter", '<a href="/entity/m077krg">Yokoyama Taikan</a>'))
    return ('<html><head><meta property="og:image" content="https://invalid.example/og-image.jpg"></head>'
            f'<body><header><h1 class="EReoAc">{title}</h1>{creator}{holder}'
            f'<div data-image="{IMAGE_URL}"></div></header><div class="R5VDUc"><p>{PROSE}</p></div>'
            f'<div id="metadata-dgGNiC9LTF9F8A"><ul>{"".join(fields)}</ul></div>{footer}'
            '<script>{"datePublished":"2026-11-25","birthDate":"1700"}</script></body></html>')


def _institution(title="Adachi Museum of Art", works=True):
    return ('<html><body><div class="CPvWfb">'
            f'<h1 class="iI0BW">{title}</h1><h2 class="LqsNQc">Yasugi, Japan</h2>'
            f'<div class="zzySAd"><p>{PROSE}</p></div></div>'
            '<a data-gaaction="partner-website_clicked" href="https://www.adachi-museum.or.jp/en">Website</a>'
            '<a data-gaaction="open-map_clicked" href="https://www.google.com/maps/place/test">'
            '<span class="fvmeFf">Adachi Museum of Art</span>'
            '<span class="fvmeFf">320 Furukawachō, Yasugi, Shimane 692-0064, Japan</span></a>'
            + (f'<a href="{WORK_URL}">Selflessness</a>' if works else "") + '</body></html>')


def _artist(dates="Nov 2, 1868 - Feb 26, 1958"):
    return ('<html><body><div class="Z7Jybf"><h1 class="P9TrZe">Yokoyama Taikan</h1>'
            f'<h2 class="CazOhd">{dates}</h2><div class="zzySAd">{PROSE}</div></div>'
            f'<a href="{WORK_URL}">Selflessness</a></body></html>')


def _sitemap(urls, index=False):
    root, element = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    values = "".join(f"<{element}><loc>{escape(url)}</loc></{element}>" for url in urls)
    return f'<{root} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{values}</{root}>'


class FakeContext:
    def __init__(self, con, responses=None, when=NOW, mode="initial", permissions=None):
        self.con, self.source_id, self.mode, self.when = con, google.SOURCE_ID, mode, when
        self.parser_version = google.PARSER_VERSION
        self.fetcher = SimpleNamespace(api_policy_url="must be cleared", store_raw=True)
        self.meta = {"record_permissions": permissions or {}}
        self.calls, self.notes, self.stats = [], [], {}
        self.responses = {
            google.DIRECTORY_URL: '<h1>Collections</h1><a href="/partner/adachi-museum-of-art">Adachi Museum of Art</a>',
            google.SITEMAP_URL: _sitemap([LEAF_URL], index=True),
            LEAF_URL: _sitemap([google.BASE + "/story/editorial-not-an-exhibition/one"]),
            google.JAPAN_PARTNER_URL: _institution(), WORK_URL: _work(), ARTIST_URL: _artist(),
        }
        self.responses.update(responses or {})

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if kwargs.get("store") is not False or kwargs.get("conditional") is not False:
            raise AssertionError("metadata-only pages must never store raw bodies or reuse raw caches")
        if self.fetcher.api_policy_url is not None or self.fetcher.store_raw:
            raise AssertionError("source-wide API/raw exceptions were not cleared")
        if url not in self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        content = value if isinstance(value, bytes) else value.encode("utf-8")
        return Response(url, url, 200, content, "text/html", self.when,
                        hashlib.sha256(content).hexdigest(), None)

    def evidence(self, response, locator=None, excerpt=None):
        return db.add_evidence(
            self.con, source_id=self.source_id, url=response.url, fetched_at=response.fetched_at,
            http_status=response.status, raw_path=response.raw_path, raw_sha256=response.sha256,
            locator=locator, excerpt=excerpt, parser_version=self.parser_version,
        )

    def note(self, value):
        self.notes.append(value)

    def count(self, key, n=1):
        self.stats[key] = self.stats.get(key, 0) + n


def _connection():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.init_schema(con)
    source = google.SOURCES[0]
    fields = set(db.SOURCE_FIELDS + db.STATUS_FIELDS)
    db.upsert_source(con, source["source_id"], **{k: v for k, v in source.items() if k in fields})
    con.commit()
    return con


class GoogleArtsTests(unittest.TestCase):
    def setUp(self):
        self.con = _connection()
        self.addCleanup(self.con.close)
        clock = patch.object(google, "iso_now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def _record(self, key):
        return self.con.execute("SELECT * FROM source_records WHERE source_id=? AND record_key=?",
                                (google.SOURCE_ID, key)).fetchone()

    def _detail_calls(self, ctx):
        return [url for url in ctx.calls if google._detail_url(url)]

    def test_offscreen_carousel_links_seed_discovery_without_hidden_facts(self):
        html = _institution(works=False).replace("</body>", (
            f'<div aria-hidden="true"><a href="{WORK_URL}">Selflessness</a>'
            '<li class="XD0Pkb"><span class="PUhAff">Medium:</span>Hidden invented medium</li></div></body>'))
        google.collect(FakeContext(self.con, {google.JAPAN_PARTNER_URL: html}))
        payload = google.catalog_payload(self.con)
        self.assertEqual({r["kind"] for r in payload["records"]}, {"institution", "work", "artist"})
        self.assertNotIn("Hidden invented medium", json.dumps(payload))

    def test_unicode_and_encoded_partner_paths_identify_same_record(self):
        unicode_url = google._detail_url(google.BASE + "/partner/africa-oyé")
        encoded_url = google._detail_url(google.BASE + "/partner/africa-oy%C3%A9")
        self.assertEqual(unicode_url, encoded_url)
        self.assertIsNone(google._detail_url(google.BASE + "/partner/invalid%2Fpath"))

    def test_public_detail_chain_facts_provenance_and_source_local_identity(self):
        unrelated = db.ensure_entity(self.con, entity_type="person", name="Yokoyama Taikan",
                                     namespace="unrelated", id_value="same-name")
        ctx = FakeContext(self.con)
        google.collect(ctx)
        self.assertEqual(ctx.calls[:6], [google.DIRECTORY_URL, google.SITEMAP_URL, LEAF_URL,
                                        google.JAPAN_PARTNER_URL, WORK_URL, ARTIST_URL])
        work = self.con.execute("SELECT * FROM works").fetchone()
        self.assertEqual((work["title"], work["date_text"], work["medium"], work["classification"]),
                         ("Selflessness", "1897", "ink and light color on silk / framed", "Japanese Painting"))
        self.assertEqual(work["id_namespace"], google.NAMESPACE)
        self.assertEqual(work["id_value"], "asset/dgGNiC9LTF9F8A")
        self.assertNotEqual(work["artist_entity_id"], unrelated)
        self.assertIsNone(work["is_public_domain"])
        artist = self.con.execute("SELECT * FROM entities WHERE entity_id=?", (work["artist_entity_id"],)).fetchone()
        self.assertEqual((artist["birth_year"], artist["death_year"]), (1868, 1958))
        self.assertIsNone(work["holding_entity_id"])
        holder = self.con.execute("SELECT * FROM entities WHERE entity_id=?",
                                  (self._record("partner/adachi-museum-of-art")["entity_id"],)).fetchone()
        self.assertEqual(holder["official_url"], "https://www.adachi-museum.or.jp/en")
        self.assertEqual(holder["id_namespace"], google.NAMESPACE)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM entity_links").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM articles").fetchone()[0], 0)
        record = self._record("asset/dgGNiC9LTF9F8A")
        self.assertEqual(record["checked_at"], NOW)
        self.assertEqual(record["text_sha256"], hashlib.sha256(_work().encode()).hexdigest())
        evidence = self.con.execute("SELECT * FROM evidence WHERE evidence_id=?", (record["evidence_id"],)).fetchone()
        self.assertEqual(evidence["raw_sha256"], record["text_sha256"])
        self.assertIsNone(evidence["raw_path"])
        self.assertIsNone(evidence["excerpt"])
        self.assertNotIn(PROSE, " ".join(row[0] for row in self.con.execute("SELECT details_json FROM source_records")))
        payload = google.catalog_payload(self.con)
        self.assertEqual(payload["coverage"], {"discovered": 3, "collected": 3, "pending": 0, "failed": 0, "complete": False})
        output = next(item for item in payload["records"] if item["kind"] == "work")
        self.assertEqual({relation["id"] for relation in output["relations"]},
                         {work["artist_entity_id"], holder["entity_id"]})
        self.assertIn("holder", output["missing"])
        self.assertIn({"label": "Physical Dimensions", "value": "w46.7 x h75.4 cm"}, output["facts"])
        self.assertIn({"label": "External Link", "value": "https://www.adachi-museum.or.jp/en/archives/collection/yokoyama_taikan"}, output["facts"])
        for item in payload["records"]:
            self.assertIsNone(item["image"])
            self.assertIsNone(item["description"])
            self.assertEqual(item["updates"], [])
            self.assertIn("updates", item["missing"])
        institution = next(item for item in payload["records"] if item["kind"] == "institution")
        self.assertIn("current_exhibitions", institution["missing"])
        self.assertIn("upcoming_exhibitions", institution["missing"])
        self.assertTrue(all(row[0] == "unknown" for row in self.con.execute("SELECT usage_status FROM image_rights")))

    def test_explicit_holding_field_is_required_for_ownership(self):
        html = _work().replace("</ul>", _row("Holding institution",
            '<a href="/partner/adachi-museum-of-art">Adachi Museum of Art</a>') + "</ul>")
        google.collect(FakeContext(self.con, {WORK_URL: html}))
        holder = self.con.execute("SELECT holding_entity_id FROM works").fetchone()[0]
        self.assertEqual(holder, self._record("partner/adachi-museum-of-art")["entity_id"])

    def test_only_fetched_records_export_and_same_name_artist_ids_never_merge(self):
        ctx = FakeContext(self.con)
        with patch.object(google, "MAX_DETAIL_PAGES", 2):
            google.collect(ctx)
        first = self.con.execute("SELECT artist_entity_id FROM works").fetchone()[0]
        payload = google.catalog_payload(self.con)
        self.assertEqual({item["kind"] for item in payload["records"]}, {"work", "institution"})
        self.assertEqual(payload["coverage"]["pending"], 1)
        second_url = google.BASE + "/asset/other/second-work"
        ctx.responses[second_url] = _work(title="Second work", artist_url=google.BASE + "/entity/other/mDifferent?categoryId=artist")
        google._enqueue(ctx, second_url)
        self.assertTrue(google._visit(ctx, self._record("asset/second-work")))
        artists = self.con.execute("SELECT entity_id FROM entities WHERE id_namespace=? AND entity_type='person'",
                                   (google.NAMESPACE,)).fetchall()
        self.assertEqual(len(artists), 2)
        self.assertIn(first, [row[0] for row in artists])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM entity_links").fetchone()[0], 0)

    def test_listing_prose_and_related_content_do_not_assert_creator_or_holder(self):
        response = _work(relations=False, footer='<a href="/entity/not-creator/mOther?categoryId=artist">Other artist</a>'
                         '<a href="/partner/unrelated">Related museum</a>')
        ctx = FakeContext(self.con, {WORK_URL: response})
        with patch.object(google, "MAX_DETAIL_PAGES", 2):
            google.collect(ctx)
        work = self.con.execute("SELECT * FROM works").fetchone()
        self.assertIsNone(work["artist_entity_id"])
        self.assertIsNone(work["holding_entity_id"])
        output = next(item for item in google.catalog_payload(self.con)["records"] if item["kind"] == "work")
        self.assertEqual(output["relations"], [])
        self.assertIn("creator", output["missing"])
        self.assertIn("holder", output["missing"])

    def test_missing_labeled_fields_are_not_recovered_from_prose_or_hidden_markup(self):
        page = _work(date="", medium="").replace(_row("Physical Dimensions", "w46.7 x h75.4 cm"), "")
        page = page.replace("</body>", '<ul hidden>' + _row("Date Created", "1700") + '</ul></body>')
        ctx = FakeContext(self.con, {WORK_URL: page, ARTIST_URL: _artist(dates="")})
        google.collect(ctx)
        work = self.con.execute("SELECT date_text,medium FROM works").fetchone()
        self.assertIsNone(work["date_text"])
        self.assertIsNone(work["medium"])
        payload = google.catalog_payload(self.con)
        output = next(item for item in payload["records"] if item["kind"] == "work")
        self.assertTrue({"date", "material", "dimensions"}.issubset(output["missing"]))
        self.assertNotIn("1700", json.dumps(output))
        artist = next(item for item in payload["records"] if item["kind"] == "artist")
        self.assertTrue({"birth_date", "death_date"}.issubset(artist["missing"]))

    def test_explicit_born_only_date_does_not_invent_a_death_date(self):
        ctx = FakeContext(self.con, {ARTIST_URL: _artist(dates="Born May 17, 1970")})
        google.collect(ctx)
        artist = next(item for item in google.catalog_payload(self.con)["records"] if item["kind"] == "artist")
        self.assertIn({"label": "Born", "value": "1970-05-17"}, artist["facts"])
        self.assertNotIn("birth_date", artist["missing"])
        self.assertIn("death_date", artist["missing"])
        self.assertFalse(any(fact["label"] == "Died" for fact in artist["facts"]))
        stored = self.con.execute("SELECT birth_year,death_year FROM entities WHERE entity_id=?", (artist["id"],)).fetchone()
        self.assertEqual(tuple(stored), (1970, None))

    def test_thirty_detail_cap_continuation_and_daily_budget(self):
        urls = [google.BASE + f"/partner/other-{i:03}" for i in range(80)]
        directory = '<a href="/partner/adachi-museum-of-art">Adachi</a>' + ''.join(f'<a href="{url}">Museum</a>' for url in urls)
        responses = {url: _institution(title=f"Museum {i}", works=False) for i, url in enumerate(urls)}
        responses[google.DIRECTORY_URL] = directory
        ctx = FakeContext(self.con, responses)
        with patch.object(google, "MAX_DETAILS_PER_DAY", 31), patch.object(google, "MAX_DETAIL_PAGES", 30):
            google.collect(ctx)
            first_calls = self._detail_calls(ctx)
            self.assertEqual(len(first_calls), 30)
            next_ctx = FakeContext(self.con, responses, mode="initial")
            google.collect(next_ctx)
            self.assertEqual(len(self._detail_calls(next_ctx)), 1)
            self.assertNotIn(self._detail_calls(next_ctx)[0], first_calls)
            exhausted = FakeContext(self.con, responses)
            google.collect(exhausted)
            self.assertEqual(exhausted.calls, [])
        self.assertGreater(google.catalog_payload(self.con)["coverage"]["pending"], 0)
        self.assertNotIn(google.DIRECTORY_URL, next_ctx.calls)

    def test_initial_mode_does_not_reset_schedule_and_refresh_keeps_first_seen(self):
        google.collect(FakeContext(self.con))
        before = dict(self._record("asset/dgGNiC9LTF9F8A"))
        skipped = FakeContext(self.con, mode="initial")
        google.collect(skipped)
        self.assertEqual(skipped.calls, [])
        with patch.object(google, "iso_now", return_value=LATER):
            refreshed = FakeContext(self.con, {WORK_URL: _work(title="Revised title", date="1900", medium="Bronze")},
                                    when=LATER, mode="incremental")
            google.collect(refreshed)
        after = self._record("asset/dgGNiC9LTF9F8A")
        self.assertEqual(before["first_seen_at"], after["first_seen_at"])
        self.assertEqual(after["checked_at"], LATER)
        self.assertEqual(self.con.execute("SELECT title,date_text,medium FROM works").fetchone()[:],
                         ("Revised title", "1900", "Bronze"))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 1)

    def test_fetch_and_parser_failures_preserve_last_good_record_and_cap_retries(self):
        google.collect(FakeContext(self.con))
        key = "asset/dgGNiC9LTF9F8A"
        before = dict(self._record(key))
        broken = FakeContext(self.con, {WORK_URL: '<h1 class="EReoAc">Broken refresh</h1>'})
        broken.fetcher.api_policy_url, broken.fetcher.store_raw = None, False
        self.assertFalse(google._visit(broken, self._record(key)))
        self.assertEqual(self.con.execute("SELECT title FROM works").fetchone()[0], "Selflessness")
        self.assertEqual(self._record(key)["text_sha256"], before["text_sha256"])
        failed = FakeContext(self.con, {WORK_URL: FetchError("HTTP 500")})
        failed.fetcher.api_policy_url, failed.fetcher.store_raw = None, False
        for _ in range(2):
            self.assertFalse(google._visit(failed, self._record(key)))
        row = self._record(key)
        self.assertEqual((row["attempts"], row["status"], row["next_check_at"]), (3, "failed", None))
        self.assertEqual(row["checked_at"], NOW)
        self.assertEqual(row["first_seen_at"], before["first_seen_at"])
        google._enqueue(failed, WORK_URL)
        self.assertIsNone(google._due(failed, ("work",)))
        payload = google.catalog_payload(self.con)
        self.assertEqual(payload["coverage"]["failed"], 1)
        self.assertEqual(payload["coverage"]["collected"], 3)
        self.assertIn("refresh_failed", next(item for item in payload["records"] if item["kind"] == "work")["missing"])

    def test_robots_block_persists_and_stops_without_bypass(self):
        ctx = FakeContext(self.con, {google.JAPAN_PARTNER_URL: Blocked("robots_disallow", google.JAPAN_PARTNER_URL, None)})
        with self.assertRaises(Blocked):
            google.collect(ctx)
        row = self._record("partner/adachi-museum-of-art")
        self.assertEqual((row["status"], row["attempts"], row["next_check_at"]), ("blocked", 3, None))
        self.assertEqual(ctx.calls[-1], google.JAPAN_PARTNER_URL)
        self.assertEqual(google.catalog_payload(self.con)["records"], [])

    def test_processing_size_limit_keeps_record_uncollected(self):
        ctx = FakeContext(self.con)
        google._enqueue(ctx, WORK_URL)
        ctx.fetcher.api_policy_url, ctx.fetcher.store_raw = None, False
        with patch.object(google, "MAX_PAGE_BYTES", 10):
            self.assertFalse(google._visit(ctx, self._record("asset/dgGNiC9LTF9F8A")))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 0)
        self.assertIsNone(self._record("asset/dgGNiC9LTF9F8A")["checked_at"])

    def test_license_words_og_image_footer_and_non_public_domain_license_are_not_permission(self):
        variants = [
            ("Public domain CC0", ""),
            ("Unknown", f'<footer><a rel="license" href="{CC0}">CC0</a></footer>'),
            ('<a href="https://creativecommons.org/licenses/by/4.0/">CC BY</a>', ""),
            ('<a href="https://creativecommons.org.evil.example/publicdomain/zero/1.0/">CC0</a>', ""),
            (f'All rights reserved <a href="{CC0}">CC0</a>', ""),
        ]
        for rights, footer in variants:
            with self.subTest(rights=rights):
                ctx = FakeContext(self.con, {WORK_URL: _work(rights=rights, footer=footer)})
                ctx.fetcher.api_policy_url, ctx.fetcher.store_raw = None, False
                google._enqueue(ctx, WORK_URL)
                self.assertTrue(google._visit(ctx, self._record("asset/dgGNiC9LTF9F8A")))
                item = google.catalog_payload(self.con)["records"][0]
                self.assertIsNone(item["image"])
                self.assertIsNone(item["description"])
                self.assertIn("rights_permission", item["missing"])
                self.assertNotIn(IMAGE_URL, ctx.calls)

    def test_explicit_record_cc0_and_revocation_preserve_rights_without_image_download(self):
        ctx = FakeContext(self.con, {WORK_URL: _work(rights=f'<a href="{CC0}">CC0</a>')})
        google.collect(ctx)
        work = next(item for item in google.catalog_payload(self.con)["records"] if item["kind"] == "work")
        self.assertEqual(work["image"], {"url": IMAGE_URL, "license": CC0, "credit": "Museum credit"})
        self.assertIsNone(work["description"])
        self.assertIn("description", work["missing"])
        self.assertNotIn(IMAGE_URL, ctx.calls)
        self.assertNotIn("image", work["missing"])
        rights = self.con.execute("SELECT * FROM image_rights WHERE work_id IS NOT NULL").fetchone()
        self.assertEqual((rights["usage_status"], rights["license"], rights["checked_at"]), ("public_domain_cc0", CC0, NOW))
        unknown = FakeContext(self.con)
        unknown.fetcher.api_policy_url, unknown.fetcher.store_raw = None, False
        self.assertTrue(google._visit(unknown, self._record("asset/dgGNiC9LTF9F8A")))
        work = next(item for item in google.catalog_payload(self.con)["records"] if item["kind"] == "work")
        self.assertIsNone(work["image"])
        self.assertIsNone(work["description"])
        self.assertIsNone(self.con.execute("SELECT is_public_domain FROM works").fetchone()[0])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM image_rights WHERE work_id IS NOT NULL").fetchone()[0], 1)

    def test_configured_permission_is_per_record_and_per_content_type(self):
        permissions = {"asset/dgGNiC9LTF9F8A": {"evidence_url": "https://museum.example/permission/42",
                                                "image": True, "description": False,
                                                "license": "Museum permission", "credit": "Licensed credit"}}
        ctx = FakeContext(self.con, permissions=permissions)
        google.collect(ctx)
        payload = google.catalog_payload(self.con)
        work = next(item for item in payload["records"] if item["kind"] == "work")
        self.assertEqual(work["image"]["license"], "Museum permission")
        self.assertIsNone(work["description"])
        self.assertTrue(all(item["image"] is None for item in payload["records"] if item["kind"] != "work"))
        self.assertNotIn(IMAGE_URL, ctx.calls)

    def test_description_requires_separate_permission(self):
        permissions = {"asset/dgGNiC9LTF9F8A": {
            "evidence_url": "https://museum.example/permission/text",
            "description": True, "image": False, "license": "Text permission"}}
        ctx = FakeContext(self.con, permissions=permissions)
        google.collect(ctx)
        work = next(item for item in google.catalog_payload(self.con)["records"] if item["kind"] == "work")
        self.assertEqual(work["description"], PROSE)
        self.assertIsNone(work["image"])

    def test_tuple_connection_exports_and_reverse_links(self):
        google.collect(FakeContext(self.con))
        self.con.row_factory = None
        payload = google.catalog_payload(self.con)
        work = next(item for item in payload["records"] if item["kind"] == "work")
        institution = next(item for item in payload["records"] if item["kind"] == "institution")
        artist = next(item for item in payload["records"] if item["kind"] == "artist")
        self.assertIn(work["id"], {item["id"] for item in institution["relations"]})
        self.assertIn(work["id"], {item["id"] for item in artist["relations"]})
        self.assertIsNone(self.con.row_factory)

    def test_sitemap_frontier_cursor_resumes_and_only_follows_public_allowlisted_urls(self):
        urls = [google.BASE + f"/partner/discovered-{i}" for i in range(4)]
        urls += [google.BASE + "/api/not-allowed", "https://evil.example/partner/evil", google.BASE + "/entity/medium/mSilk"]
        ctx = FakeContext(self.con, {LEAF_URL: _sitemap(urls)})
        ctx.fetcher.api_policy_url, ctx.fetcher.store_raw = None, False
        google._enqueue(ctx, LEAF_URL, "sitemap")
        key = "sitemap:" + LEAF_URL
        with patch.object(google, "MAX_FRONTIER_PENDING", 2):
            self.assertTrue(google._visit(ctx, self._record(key)))
            state = self._record(key)
            self.assertEqual(state["status"], "pending")
            self.assertEqual(json.loads(state["details_json"])["cursor"], 2)
            self.con.execute("UPDATE source_records SET next_check_at=NULL,status='failed' WHERE kind='institution'")
            self.con.commit()
            self.assertTrue(google._visit(ctx, self._record(key)))
        self.assertEqual(self._record(key)["status"], "collected")
        discovered = {row[0] for row in self.con.execute("SELECT source_url FROM source_records WHERE kind='institution'")}
        self.assertEqual(discovered, set(urls[:4]))
        self.assertEqual(ctx.calls, [LEAF_URL, LEAF_URL])
        self.assertIsNone(google._sitemap_url("https://www.gstatic.com/api/sitemap.xml"))
        self.assertIsNone(google._detail_url(google.BASE + "/api/partner/evil"))
        self.assertIsNone(google._detail_url(google.BASE + ":bad/partner/evil"))

    def test_changed_sitemap_resets_partial_cursor_and_malformed_xml_is_not_collected(self):
        urls = [google.BASE + f"/partner/sitemap-{i}" for i in range(3)]
        ctx = FakeContext(self.con, {LEAF_URL: _sitemap(urls)})
        ctx.fetcher.api_policy_url, ctx.fetcher.store_raw = None, False
        google._enqueue(ctx, LEAF_URL, "sitemap")
        key = "sitemap:" + LEAF_URL
        with patch.object(google, "MAX_FRONTIER_PENDING", 1):
            self.assertTrue(google._visit(ctx, self._record(key)))
        self.assertEqual(json.loads(self._record(key)["details_json"])["cursor"], 1)
        changed = google.BASE + "/partner/added-at-start"
        ctx.responses[LEAF_URL] = _sitemap([changed, *urls])
        self.assertTrue(google._visit(ctx, self._record(key)))
        self.assertIsNotNone(self._record("partner/added-at-start"))
        previous = self._record(key)["text_sha256"]
        ctx.responses[LEAF_URL] = "<urlset><broken>"
        self.assertFalse(google._visit(ctx, self._record(key)))
        self.assertEqual(self._record(key)["text_sha256"], previous)
        self.assertEqual(self._record(key)["status"], "failed")

    def test_updates_require_dated_existing_articles_and_exact_official_host(self):
        google.collect(FakeContext(self.con))
        for source_id, host in (("official_news", "https://www.adachi-museum.or.jp"),
                                ("lookalike", "https://adachi-museum.or.jp.evil.example")):
            db.upsert_source(self.con, source_id, name="Adachi Museum of Art", source_kind="museum",
                             access_method="html", base_url=host)
        for source_id, url, date in (("official_news", "https://www.adachi-museum.or.jp/news/1", "2026-11-24"),
                                     ("official_news", "https://www.adachi-museum.or.jp/news/2", None),
                                     ("lookalike", "https://adachi-museum.or.jp.evil.example/news/3", "2026-11-25")):
            db.upsert_article(self.con, {}, source_id=source_id, canonical_url=url, title="Dated actual update", published_at=date)
        payload = google.catalog_payload(self.con)
        institution = next(item for item in payload["records"] if item["kind"] == "institution")
        self.assertEqual(institution["updates"], [{"title": "Dated actual update", "url": "https://www.adachi-museum.or.jp/news/1",
                                                   "date": "2026-11-24"}])
        self.assertNotIn("updates", institution["missing"])
        self.assertTrue(all(item["updates"] == [] for item in payload["records"] if item["kind"] != "institution"))

    def test_payload_handles_not_initialized_catalog_and_has_fixed_shape(self):
        fresh = sqlite3.connect(":memory:")
        self.addCleanup(fresh.close)
        empty = google.catalog_payload(fresh)
        self.assertEqual(set(empty), {"asof", "source_url", "coverage", "records"})
        self.assertFalse(empty["coverage"]["complete"])
        google.collect(FakeContext(self.con))
        for record in google.catalog_payload(self.con)["records"]:
            self.assertEqual(set(record), {"id", "kind", "title", "source_url", "checked_at", "facts", "relations", "missing",
                                           "image", "description", "rights_note", "updates"})


if __name__ == "__main__":
    unittest.main()
