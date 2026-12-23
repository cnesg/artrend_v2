import contextlib
import copy
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from artrend_mag import auction_currency_backfill as B
from artrend_mag import auction_enrichments as E
from artrend_mag.http import Blocked, FetchError, Response


URL = "https://www.phillips.com/detail/yoshitomo-nara/154131"
CHECKED_AT = "2026-11-27T15:00:00+09:00"
# These are the observed public field shapes, not a Product.name artwork-title assumption.
VALID_HTML = '''<!doctype html><html><head>
<meta name="description" content="Discover Yoshitomo Nara&rsquo;s Missing in Action featured in 20th Century &amp; Contemporary Art Evening Sale on 8 June 2021 at Phillips in Hong Kong.">
<meta name="keywords" content="Phillips Auctioneers LLC, auction, Lot, Yoshitomo Nara, Hong Kong Auction 8 June 2021">
<script type="application/ld+json">{
  "@context":"https://schema.org", "@type":"Product",
  "name":"Yoshitomo Nara - 20th Century & Contemporary Art Evening Sale",
  "sku":"154131", "brand":{"@type":"Brand","name":"Yoshitomo Nara"},
  "offers":{"@type":"Offer","price":123725000,"priceCurrency":"HKD",
  "availability":"https://schema.org/SoldOut",
  "url":"https://www.phillips.com/detail/yoshitomo-nara/154131"}
}</script></head><body><h2><span>17</span>✱︎</h2></body></html>'''


def target(source_id=290593, **updates):
    row = dict(normalized_id="auction_lot_" + str(source_id), source_lot_id=source_id,
               source_db_sha256="a" * 64, house="Phillips", sale_date="2021-06-08", lot_number="17",
               artist_key="yoshitomo nara", artist_raw="Yoshitomo Nara (b. 1959)", title="Missing in Action",
               price_native=123725000, price_basis="hammer_plus_premium", currency=None, status="sold",
               source_url=URL, source_artist_raw="Yoshitomo Nara (b. 1959)", source_conflicts=[])
    row.update(updates)
    return row


def response(html=VALID_HTML, *, url=URL, final_url=URL, status=200, content_type="text/html", headers=None):
    content = html.encode("utf-8")
    return Response(url, final_url, status, content, content_type, CHECKED_AT,
                    hashlib.sha256(content).hexdigest(), None, headers=headers or {})


class FakeFetcher:
    def __init__(self, replies=()):
        self.replies = iter(replies)
        self.calls = []
        self.stats = {}
        self.request_count = 0
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        self.request_count += 1
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed = True


def raw_response(url, *, text="User-agent: *\nAllow: /\n", status=200,
                 content_type="text/plain", headers=None):
    result = requests.Response()
    result.url, result.status_code = url, status
    result._content = text.encode("utf-8")
    result.headers.update({"Content-Type": content_type, **(headers or {})})
    return result


class PublicLotParsingTests(unittest.TestCase):
    def verify(self, html=VALID_HTML, row=None, **kwargs):
        return B.verify_lot_html(target() if row is None else row, html,
                                 final_url=kwargs.get("final_url", URL),
                                 checked_at=kwargs.get("checked_at", CHECKED_AT))

    def test_observed_product_metadata_and_suffix_heading_validate_without_mutating_originals(self):
        original = target()
        before = copy.deepcopy(original)
        record, matched = self.verify(row=original)
        self.assertEqual(original, before)
        self.assertEqual(set(record), E._FIELDS)
        self.assertEqual({field: record[field] for field in E._FACTS},
                         {field: original[field] for field in E._FACTS})
        self.assertEqual((record["currency_before"], record["currency_after"]), (None, "HKD"))
        self.assertEqual((matched["sku"], matched["lot_heading"]), ("154131", "17✱︎"))
        self.assertEqual(matched["title"], "Missing in Action")
        self.assertEqual(E._validate_records([record]), [record])
        # Product.name contains the artist and sale, deliberately not the artwork.
        self.assertNotIn("Missing in Action", B.parse_public_html(VALID_HTML)["products"][0]["value"]["name"])

    def test_evidence_is_exact_utf8_source_substrings_not_reserialized_objects(self):
        parsed = B.parse_public_html(VALID_HTML)
        record, _ = self.verify()
        sources = [product["source"] for product in parsed["products"]]
        sources += parsed["metadata"]["description"] + parsed["metadata"]["keywords"]
        excerpts = [item["excerpt"] for item in record["evidence"]]
        self.assertIn('"price":123725000', excerpts)
        self.assertIn('"priceCurrency":"HKD"', excerpts)
        self.assertTrue(any("Nara’s Missing in Action" in excerpt for excerpt in excerpts))
        for item in record["evidence"]:
            self.assertEqual(item["sha256"], hashlib.sha256(item["excerpt"].encode("utf-8")).hexdigest())
            self.assertGreater(len(item["excerpt"]), 0)
            self.assertLessEqual(len(item["excerpt"]), 300)
            self.assertTrue(any(item["excerpt"] in source for source in sources))
            self.assertEqual((item["url"], item["checked_at"]), (URL, CHECKED_AT))

    def test_explicit_sale_time_does_not_hide_an_unambiguous_sale_date(self):
        for suffix in (" 7PM", " 7:00 PM", " 12am"):
            html = VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 8 June 2021" + suffix)
            record, _ = self.verify(html)
            self.assertEqual(record["sale_date"], "2021-06-08")
        for suffix in (" 13PM", " 7:99PM", " or 9 June 2021", " postponed"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                self.verify(VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 8 June 2021" + suffix))

    def test_price_currency_and_original_currency_mismatches_fail_closed(self):
        for before, after in [('"price":123725000', '"price":123725001'),
                              ('"priceCurrency":"HKD"', '"priceCurrency":"ZZZ"'),
                              ('"priceCurrency":"HKD"', '"priceCurrency":"hkd"'),
                              ('"priceCurrency":"HKD"', '"priceCurrency":null')]:
            with self.subTest(after=after), self.assertRaises(ValueError):
                self.verify(VALID_HTML.replace(before, after))
        with self.assertRaisesRegex(ValueError, "missing-currency"):
            self.verify(row=target(currency="USD"))

    def test_currency_comes_only_from_offer_not_location_symbol_or_original_usd(self):
        # A different accepted ISO code must not be guessed away from Hong Kong.
        html = VALID_HTML.replace('"priceCurrency":"HKD"', '"priceCurrency":"USD"')
        record, _ = self.verify(html, row=target(amount_usd=123725000, location="Hong Kong HK$"))
        self.assertEqual(record["currency_after"], "USD")
        with self.assertRaises(ValueError):
            self.verify(VALID_HTML.replace(',"priceCurrency":"HKD"', ''),
                        row=target(amount_usd=123725000, location="Hong Kong HK$"))

    def test_url_sku_date_lot_title_and_artist_mismatches_are_unresolved(self):
        variants = [
            VALID_HTML.replace('"sku":"154131"', '"sku":"154132"'),
            VALID_HTML.replace('"sku":"154131"', '"sku":154131'),
            VALID_HTML.replace('"url":"' + URL + '"', '"url":"' + URL.replace("154131", "154132") + '"'),
            VALID_HTML.replace('"url":"' + URL + '"', '"url":"' + URL.replace("yoshitomo-nara", "different-artist") + '"'),
            VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 9 June 2021"),
            VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 31 June 2021"),
            VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 8 Juin 2021"),
            VALID_HTML.replace("Hong Kong Auction 8 June 2021", "Hong Kong Auction 8 June 2021, Auction 8 June 2021"),
            VALID_HTML.replace("<span>17</span>", "<span>18</span>"),
            VALID_HTML.replace("<span>17</span>✱︎", "17th"),
            VALID_HTML.replace("Missing in Action featured", "Missing in Action II featured"),
            VALID_HTML.replace("Missing in Action featured", "Different work featured"),
            VALID_HTML.replace('"name":"Yoshitomo Nara"', '"name":"Yoshitomo Narra"'),
            VALID_HTML.replace("Discover Yoshitomo Nara", "Discover Another Artist"),
        ]
        for index, html in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.verify(html)
        for final in (URL.replace("154131", "154132"), URL.replace("yoshitomo-nara", "other"),
                      "https://evil.test/detail/yoshitomo-nara/154131", URL + "?other=1"):
            with self.subTest(final=final), self.assertRaises(ValueError):
                self.verify(final_url=final)
        with self.assertRaisesRegex(ValueError, "artist display"):
            self.verify(row=target(source_artist_raw="Another Artist"))

    def test_unsold_and_nonpositive_or_nonfinite_prices_are_rejected(self):
        for value in ("0", "-1", "NaN", "Infinity", "1e9999", '"NaN"', "true", "null"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.verify(VALID_HTML.replace('"price":123725000', '"price":' + value))
        for value in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(original=value), self.assertRaises(ValueError):
                self.verify(row=target(price_native=value))
        for status in ("InStock", "OutOfStock", "PreOrder"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.verify(VALID_HTML.replace("schema.org/SoldOut", "schema.org/" + status))
        with self.assertRaises(ValueError):
            self.verify(row=target(status="unsold"))

    def test_ambiguous_products_duplicate_metadata_lot_headings_and_fields_are_rejected(self):
        script = VALID_HTML[VALID_HTML.index('<script'):VALID_HTML.index('</script>') + len('</script>')]
        variants = [VALID_HTML.replace('</head>', script + '</head>'),
                    VALID_HTML.replace('</head>', script.replace('"sku":"154131"', '"sku":154131') + '</head>'),
                    VALID_HTML.replace('</head>', '<meta name="description" content="Other work"></head>'),
                    VALID_HTML.replace('</head>', '<meta name="keywords" content="Auction 8 June 2021"></head>'),
                    VALID_HTML.replace('</body>', '<h2>17</h2></body>'),
                    VALID_HTML.replace('"price":123725000', '"price":1,"price":123725000')]
        for index, html in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.verify(html)

    def test_missing_malformed_or_unsupported_public_data_is_not_guessed(self):
        variants = ["", "<html>Not a lot</html>", VALID_HTML.replace('"@type":"Product"', '"@type":"Thing"'),
                    VALID_HTML.replace('"brand":{', '"brand":['), VALID_HTML.replace('"sku":"154131",', ''),
                    VALID_HTML.replace('name="description"', 'name="other"'),
                    VALID_HTML.replace('name="keywords"', 'name="other"'),
                    VALID_HTML.replace('<h2>', '<h2 hidden>'),
                    VALID_HTML.replace('<span>17</span>', '<span hidden>17</span>'),
                    VALID_HTML.replace('<h2>', '<template><h2>').replace('</h2>', '</h2></template>'),
                    VALID_HTML.replace('"price":123725000', '"price":{}'),
                    VALID_HTML.replace('"priceCurrency":"HKD"', '"priceCurrency":["HKD"]')]
        for index, html in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.verify(html)
        for checked in ("2026-11-27T15:00:00", "2020-01-01T00:00:00Z"):
            with self.subTest(checked=checked), self.assertRaises(ValueError):
                self.verify(checked_at=checked)

    def test_conservative_display_normalization_birth_removal_and_observed_suffixes(self):
        row = target(artist_raw="YOSHITOMO   NARA (B. 1959)", source_artist_raw="Yoshitomo Nara (born 1959)")
        record, _ = self.verify(row=row)
        self.assertEqual(record["artist_key"], row["artist_key"])
        html = VALID_HTML.replace("<span>17</span>✱︎", "12Ο︎◆︎")
        _, matched = self.verify(html, row=target(lot_number="12"))
        self.assertEqual(matched["lot_heading"], "12Ο︎◆︎")
        _, matched = self.verify(VALID_HTML.replace('</body>', '<h2 aria-hidden="true">99</h2></body>'))
        self.assertEqual(matched["lot_heading"], "17✱︎")
        with self.assertRaises(ValueError):
            self.verify(row=target(artist_raw="Nara Yoshitomo"))

    def test_product_inside_graph_is_supported_but_not_a_fuzzy_sku_match(self):
        source = B.parse_public_html(VALID_HTML)["products"][0]["source"]
        html = VALID_HTML.replace(source, '{"@context":"https://schema.org","@graph":[' + source + ']}')
        self.assertEqual(self.verify(html)[0]["currency_after"], "HKD")
        for sku in ("0154131", "154131.0", " 154131 "):
            with self.subTest(sku=sku), self.assertRaises(ValueError):
                self.verify(VALID_HTML.replace('"sku":"154131"', '"sku":"' + sku + '"'))

    def test_only_official_public_original_detail_urls_are_eligible(self):
        for url in ("http://www.phillips.com/detail/x/154131", "https://phillips.com.evil.test/detail/x/154131",
                    "https://user:pass@www.phillips.com/detail/x/154131", "https://api.phillips.com/detail/x/154131",
                    "https://www.phillips.com/auctions/past", URL + ".data", URL + "?format=json",
                    "https://www.phillips.com/detail/../154131", URL + "#data", URL + "//",
                    "https://www.phillips.com/detail/x%2fy/154131", "https://www.phillips.com:444/detail/x/154131"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                B.canonical_lot_url(url)
        self.assertEqual(B.canonical_lot_url(URL), B.canonical_lot_url(URL.replace("www.", "") + "/"))


class ReportTests(unittest.TestCase):
    def build(self, rows, replies=(), cap=100):
        fetcher = FakeFetcher(replies)
        draft, report = B.build_report(rows, fetcher, max_requests=cap, now=lambda: CHECKED_AT)
        return draft, report, fetcher

    def test_full_review_has_one_outcome_per_target_and_caps_all_further_requests(self):
        rows = [target(source_id=index) for index in (1, 2, 3, 4)]
        draft, report, fetcher = self.build(rows, [response(), response(VALID_HTML.replace('"price":123725000', '"price":1'))], cap=2)
        self.assertEqual(len(draft["records"]), 1)
        self.assertEqual([row["outcome"] for row in report["rows"]],
                         ["validated", "unresolved", "budget_not_processed", "budget_not_processed"])
        self.assertEqual(report["counts"], dict(validated=1, unresolved=1, blocked=0, budget_not_processed=2))
        self.assertEqual((report["request_count"], len(fetcher.calls)), (2, 2))
        self.assertEqual([row["source"]["source_lot_id"] for row in report["rows"]], [1, 2, 3, 4])
        for url, kwargs in fetcher.calls:
            self.assertEqual(url, URL)
            self.assertEqual(kwargs, dict(accept="text/html", conditional=False, store=False))
        self.assertFalse(report["database_writes"])
        self.assertFalse(report["store_raw"])
        self.assertNotIn(VALID_HTML, json.dumps(report, ensure_ascii=False))

    def test_source_block_and_retry_after_stop_and_classify_all_remaining_rows(self):
        for reply in (Blocked("robots_disallow", URL, None, "parsed"),
                      Blocked("rate_limited", URL, 429, "Retry-After=90; stopped without retry"),
                      response(status=503, headers={"Retry-After": "Fri, 27 Nov 2026 07:00:00 GMT"}),
                      response(status=403)):
            with self.subTest(reply=str(reply)):
                draft, report, fetcher = self.build([target(1), target(2), target(3)], [reply])
                self.assertEqual(draft, dict(version=1, records=[]))
                self.assertEqual([row["outcome"] for row in report["rows"]], ["blocked"] * 3)
                self.assertEqual(len(fetcher.calls), 1)
                self.assertEqual(report["stopped"]["normalized_id"], target(1)["normalized_id"])
                self.assertIn("not requested", report["rows"][1]["reason"])
                if isinstance(reply, Response) and reply.status == 503:
                    self.assertIn("Fri, 27 Nov 2026 07:00:00 GMT", report["stopped"]["detail"])
                if isinstance(reply, Blocked) and reply.kind == "rate_limited":
                    self.assertIn("Retry-After=90", report["stopped"]["detail"])

    def test_zero_budget_and_fetch_error_do_not_trigger_retries(self):
        _, report, fetcher = self.build([target(1), target(2)], cap=0)
        self.assertEqual(report["counts"]["budget_not_processed"], 2)
        self.assertEqual(fetcher.calls, [])
        _, report, fetcher = self.build([target(1), target(2)], [FetchError("single-attempt timeout"), response()])
        self.assertEqual([row["outcome"] for row in report["rows"]], ["unresolved", "validated"])
        self.assertEqual(len(fetcher.calls), 2)

    def test_redirect_content_type_and_source_conflicts_do_not_generate_manifest_records(self):
        for reply in (response(final_url=URL.replace("154131", "154132")), response(status=302),
                      response(content_type="application/json"), response("not a lot")):
            with self.subTest(reply=reply):
                draft, report, _ = self.build([target()], [reply])
                self.assertEqual(draft["records"], [])
                self.assertEqual(report["rows"][0]["outcome"], "unresolved")
        for row in (target(source_conflicts=["raw price_native"]), target(source_url="https://evil.test/lot"),
                    target(source_url="https://["), target(source_url=None)):
            with self.subTest(row=row):
                _, report, fetcher = self.build([row])
                self.assertEqual(report["rows"][0]["outcome"], "unresolved")
                self.assertEqual(fetcher.calls, [])


class RestrictedFetcherTests(unittest.TestCase):
    def fetcher(self, cap=100):
        fetcher = B.PublicLotFetcher([URL], max_requests=cap)
        self.addCleanup(fetcher.close)
        return fetcher

    def test_existing_fetcher_has_memory_only_cache_explicit_ua_and_no_implicit_auth(self):
        fetcher = self.fetcher()
        self.assertIsInstance(fetcher, B.Fetcher)
        self.assertEqual(fetcher.cache.execute("PRAGMA database_list").fetchone()[2], "")
        self.assertEqual(fetcher.s.headers["User-Agent"], B.USER_AGENT)
        self.assertFalse(fetcher.s.trust_env)
        self.assertFalse(fetcher.store_raw)
        self.assertGreaterEqual(fetcher.min_interval, 3)
        with self.assertRaises(ValueError):
            fetcher.get(URL, store=True)
        with self.assertRaises(ValueError):
            fetcher.get(URL, conditional=True)

    def test_cap_includes_robots_and_marks_unrequested_lot_budget_not_processed(self):
        fetcher = self.fetcher(cap=1)
        with patch.object(requests.Session, "get", return_value=raw_response("https://www.phillips.com/robots.txt")) as get:
            draft, report = B.build_report([target(1), target(2)], fetcher, max_requests=1, now=lambda: CHECKED_AT)
        self.assertEqual(draft["records"], [])
        self.assertEqual(get.call_count, 1)
        self.assertEqual(fetcher.request_count, 1)
        self.assertEqual(report["counts"]["budget_not_processed"], 2)
        self.assertEqual(get.call_args.args[0], "https://www.phillips.com/robots.txt")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_robot_rules_and_crawl_delay_use_exact_declared_bot_identity(self):
        robots = ("User-agent: ARTRENDResearchBot\nDisallow: /detail/\nCrawl-delay: 7\n\n"
                  "User-agent: *\nAllow: /\n")
        fetcher = self.fetcher()
        with patch.object(requests.Session, "get", return_value=raw_response("https://www.phillips.com/robots.txt", text=robots)) as get:
            _, report = B.build_report([target(1), target(2)], fetcher, now=lambda: CHECKED_AT)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(report["counts"]["blocked"], 2)
        self.assertEqual(report["stopped"]["kind"], "robots_disallow")
        self.assertEqual(fetcher._interval(URL), 7)

    def test_rate_limit_redirect_and_server_errors_have_no_transport_retry_or_redirect(self):
        for status, expected_outcome in ((429, "blocked"), (503, "blocked"), (403, "blocked"),
                                         (302, "unresolved"), (500, "unresolved")):
            with self.subTest(status=status):
                fetcher = self.fetcher()
                replies = [raw_response("https://www.phillips.com/robots.txt"),
                           raw_response(URL, status=status, headers={"Retry-After": "60", "Location": "https://evil.test/"})]
                with patch.object(requests.Session, "get", side_effect=replies) as get, patch.object(B.time, "sleep"):
                    _, report = B.build_report([target()], fetcher, now=lambda: CHECKED_AT)
                self.assertEqual(get.call_count, 2)
                self.assertEqual(fetcher.request_count, 2)
                self.assertEqual(report["rows"][0]["outcome"], expected_outcome)
                self.assertTrue(all(call.kwargs["allow_redirects"] is False for call in get.call_args_list))
                if status in (429, 503):
                    self.assertIn("Retry-After=60", report["stopped"]["detail"])

    def test_network_exception_on_robots_is_single_attempt_and_not_an_allow_fallback(self):
        fetcher = self.fetcher()
        with patch.object(requests.Session, "get", side_effect=requests.Timeout("offline")) as get:
            _, report = B.build_report([target(1), target(2)], fetcher, now=lambda: CHECKED_AT)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(fetcher.request_count, 1)
        self.assertEqual(report["counts"]["blocked"], 2)
        self.assertEqual(report["stopped"]["kind"], "robots_unavailable")

    def test_challenge_and_unavailable_robots_stop_without_a_lot_request(self):
        for reply in (raw_response("https://www.phillips.com/robots.txt", status=451),
                      raw_response("https://www.phillips.com/robots.txt", status=503, headers={"Retry-After": "120"}),
                      raw_response("https://www.phillips.com/robots.txt", status=500),
                      raw_response("https://www.phillips.com/robots.txt", status=302),
                      raw_response("https://www.phillips.com/robots.txt", text="Just a moment... captcha", content_type="text/html")):
            with self.subTest(reply=reply.status_code):
                fetcher = self.fetcher()
                with patch.object(requests.Session, "get", return_value=reply) as get:
                    _, report = B.build_report([target(1), target(2)], fetcher, now=lambda: CHECKED_AT)
                self.assertEqual(get.call_count, 1)
                self.assertEqual(report["counts"]["blocked"], 2)

    def test_minimum_pacing_and_crawl_delay_are_applied_to_public_requests(self):
        fetcher = self.fetcher()
        robots = "User-agent: ARTRENDResearchBot\nAllow: /\nCrawl-delay: 6\n"
        replies = [raw_response("https://www.phillips.com/robots.txt", text=robots),
                   raw_response(URL, text=VALID_HTML, content_type="text/html")]
        with patch.object(requests.Session, "get", side_effect=replies), \
                patch.object(B.time, "monotonic", return_value=100), patch.object(B.time, "sleep") as sleep:
            _, report = B.build_report([target()], fetcher, now=lambda: CHECKED_AT)
        self.assertEqual(report["counts"]["validated"], 1)
        self.assertTrue(sleep.called)
        self.assertTrue(all(call.args[0] >= 3 for call in sleep.call_args_list))
        self.assertEqual(fetcher.cache.execute("SELECT count(*) FROM c").fetchone()[0], 0)


class ReadOnlySelectionAndCliTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.database = self.root / "auction.sqlite"
        self.registry = self.root / "existing.json"
        self.registry.write_text('{"version":1,"records":[]}', encoding="utf-8")
        con = sqlite3.connect(self.database)
        self.addCleanup(con.close)
        self.writer = con
        con.execute("CREATE TABLE normalized_lots(normalized_id TEXT PRIMARY KEY,source_lot_id INTEGER UNIQUE,"
                    "source_db_sha256 TEXT,house TEXT,sale_date TEXT,lot_number TEXT,artist_key TEXT,title TEXT,"
                    "price_native REAL,price_basis TEXT,artist_raw TEXT,currency TEXT,status TEXT)")
        con.execute("CREATE TABLE raw_lots(id INTEGER PRIMARY KEY,house TEXT,sale_date TEXT,lot_number TEXT,"
                    "artist_key TEXT,title TEXT,price REAL,price_basis TEXT,artist_raw TEXT,currency TEXT,status TEXT,"
                    "lot_url TEXT,amount_usd REAL)")
        con.execute("CREATE TABLE auction_enrichment_registry(normalized_id TEXT PRIMARY KEY)")
        for source_id in range(1, 9):
            row = target(source_id)
            if source_id == 4:
                row["currency"] = "USD"
            elif source_id == 5:
                row["status"] = "unsold"
            elif source_id == 6:
                row["price_native"] = 0
            elif source_id == 7:
                row["house"] = "Other House"
            elif source_id == 8:
                row["price_native"] = -1
            fields = [*E._FACTS, "artist_raw", "currency", "status"]
            con.execute("INSERT INTO normalized_lots VALUES (" + ",".join("?" for _ in fields) + ")",
                        tuple(row[field] for field in fields))
            raw_fields = ("source_lot_id", "house", "sale_date", "lot_number", "artist_key", "title", "price_native",
                          "price_basis", "artist_raw", "currency", "status", "source_url", "price_native")
            con.execute("INSERT INTO raw_lots VALUES (" + ",".join("?" for _ in raw_fields) + ")",
                        tuple(row[field] for field in raw_fields))
        con.execute("INSERT INTO auction_enrichment_registry VALUES (?)", (target(2)["normalized_id"],))
        con.commit()
        self.con = sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True)
        self.addCleanup(self.con.close)

    def test_exact_original_join_and_manifest_registered_exclusion_are_read_only(self):
        record, _ = B.verify_lot_html(target(1), VALID_HTML, final_url=URL, checked_at=CHECKED_AT)
        before = self.database.read_bytes()
        changes = self.con.total_changes
        targets, excluded = B.select_targets(self.con, [record])
        self.assertEqual([row["source_lot_id"] for row in targets], [3])
        self.assertEqual(targets[0]["source_url"], URL)
        self.assertEqual(targets[0]["source_db_sha256"], "a" * 64)
        self.assertEqual(targets[0]["source_conflicts"], [])
        self.assertEqual([row["reasons"] for row in excluded], [["existing_manifest"], ["registered_enrichment"]])
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.database.read_bytes(), before)
        with self.assertRaises(sqlite3.OperationalError):
            self.con.execute("UPDATE normalized_lots SET currency='HKD'")

    def test_raw_original_conflict_or_missing_join_is_reviewed_not_silently_skipped(self):
        self.writer.execute("UPDATE raw_lots SET price=1 WHERE id=1")
        self.writer.execute("DELETE FROM raw_lots WHERE id=3")
        self.writer.commit()
        targets, _ = B.select_targets(self.con)
        self.assertEqual([row["source_lot_id"] for row in targets], [1, 3])
        self.assertTrue(all(row["source_conflicts"] for row in targets))
        fake = FakeFetcher()
        draft, report = B.build_report(targets, fake, now=lambda: CHECKED_AT)
        self.assertEqual(draft["records"], [])
        self.assertEqual(report["counts"]["unresolved"], 2)
        self.assertEqual(fake.calls, [])

    def test_cli_writes_only_new_outdir_draft_and_full_report_without_registry_or_database_mutation(self):
        before_db, before_registry = self.database.read_bytes(), self.registry.read_bytes()
        before_tables = self.con.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
        fake = FakeFetcher([response(), response()])
        out = self.root / "review"
        connect = sqlite3.connect
        with patch.object(B, "PublicLotFetcher", return_value=fake), \
                patch.object(B.sqlite3, "connect", wraps=connect) as opened, contextlib.redirect_stdout(io.StringIO()):
            result = B.main(["--db", str(self.database), "--existing-registry", str(self.registry),
                             "--max-requests", "2", "--out-dir", str(out)])
        self.assertEqual(result, 0)
        self.assertTrue(opened.call_args.args[0].endswith("?mode=ro"))
        self.assertTrue(opened.call_args.kwargs["uri"])
        self.assertTrue(fake.closed)
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual(self.registry.read_bytes(), before_registry)
        self.assertEqual(self.con.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall(), before_tables)
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["auction_enrichments.draft.json", "review_report.json"])
        _, records = E._load_registry(out / "auction_enrichments.draft.json")
        self.assertEqual(len(records), 2)
        report = json.loads((out / "review_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["target_count"], 2)
        self.assertEqual(report["excluded_count"], 1)
        self.assertEqual(report["sqlite_mode"], "ro")
        self.assertEqual(report["counts"]["validated"], 2)
        self.assertNotIn("amount_usd", report["rows"][0]["source"])

    def test_output_symlinks_existing_artifacts_and_invalid_registry_are_rejected_before_fetching(self):
        out = self.root / "review"
        out.mkdir()
        draft_path = out / "auction_enrichments.draft.json"
        draft_path.symlink_to(self.registry)
        before = self.registry.read_bytes()
        with patch.object(B, "PublicLotFetcher") as fetch, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(B.main(["--db", str(self.database), "--existing-registry", str(self.registry),
                                     "--out-dir", str(out)]), 2)
        fetch.assert_not_called()
        self.assertEqual(self.registry.read_bytes(), before)
        draft_path.unlink()
        draft_path.write_text("prior review", encoding="utf-8")
        with self.assertRaises(ValueError):
            B._output_paths(out, (self.database, self.registry))
        self.registry.write_text('{"version":2,"records":[]}', encoding="utf-8")
        with patch.object(B, "PublicLotFetcher") as fetch, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(B.main(["--db", str(self.database), "--existing-registry", str(self.registry),
                                     "--out-dir", str(self.root / "new-review")]), 2)
        fetch.assert_not_called()

    def test_zero_budget_cli_has_no_network_or_live_cache_side_effects(self):
        before = self.database.read_bytes(), self.registry.read_bytes()
        out = self.root / "zero"
        with patch.object(requests.Session, "get") as get, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(B.main(["--db", str(self.database), "--existing-registry", str(self.registry),
                                     "--max-requests", "0", "--out-dir", str(out)]), 0)
        get.assert_not_called()
        self.assertEqual((self.database.read_bytes(), self.registry.read_bytes()), before)
        report = json.loads((out / "review_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["counts"]["budget_not_processed"], 2)
        self.assertEqual(report["request_count"], 0)


if __name__ == "__main__":
    unittest.main()
