import copy
import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from artrend_mag import chat_knowledge as knowledge
from artrend_mag import web_export
from artrend_mag.config import WORK_ROOT
from artrend_mag.sources import google_arts


ASOF = "2026-12-01"
CHECKED = "2026-11-27T09:52:54+09:00"
CHRONOLOGY = "https://www.hockney.com/index.php/resources/illust_chronology"


class ChatKnowledgeTests(unittest.TestCase):
    def setUp(self):
        temporary_root = WORK_ROOT / "work" / "tmp"
        temporary_root.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=temporary_root)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.profiles = self.root / "profiles.json"
        self.registry = self.root / "records.json"
        self.write_profiles()
        self.write_registry()

    def write_profiles(self, *artists):
        self.profiles.write_text(json.dumps({"version": 1, "artists": list(artists)}, ensure_ascii=False), encoding="utf-8")

    def write_registry(self, *records):
        self.registry.write_text(json.dumps({"version": 1, "records": list(records)}, ensure_ascii=False), encoding="utf-8")

    def editorial(self, **updates):
        artist = {"id": "david-hockney", "name": "David Hockney", "aliases": ["데이비드 호크니", "호크니"],
                  "auction_artist_key": "david hockney", "facts": [
                      {"text": "1937년 브래드퍼드에서 태어났다.", "url": CHRONOLOGY, "checked_at": ASOF}]}
        artist.update(updates)
        return artist

    def catalog_record(self, **updates):
        record = {"id": "private-ontology-uuid", "kind": "artist", "title": "Source Artist",
                  "source_url": "https://artsandculture.google.com/entity/source-artist/one",
                  "checked_at": CHECKED, "facts": [], "description": "DESCRIPTION_SENTINEL",
                  "image": {"url": "https://images.example.com/IMAGE_SENTINEL"}, "relations": [],
                  "missing": [], "rights_note": "RIGHTS_SENTINEL", "updates": []}
        record.update(updates)
        return record

    def record(self, **updates):
        excerpt = "EVIDENCE_SENTINEL official native result with buyer's premium."
        item = {"record_id": "PRIVATE_RECORD_SENTINEL", "house": "Christie's", "sale_id": "PRIVATE_SALE_SENTINEL",
                "lot_number": "PRIVATE_LOT_SENTINEL", "sale_name": "PRIVATE_SALE_NAME_SENTINEL", "location": "New York",
                "sale_date": "2018-11-15", "artist_raw": "David Hockney", "artist_key": "david hockney",
                "title": "Portrait of an Artist (Pool with Two Figures)", "medium": "PRIVATE_MEDIUM_SENTINEL",
                "currency": "USD", "price_native": 90312500, "price_basis": "hammer_plus_premium",
                "url": "https://www.christies.com/en/lot/lot-6171867", "verified_at": CHECKED,
                "evidence": [{"url": "https://press.christies.com/verified-result", "checked_at": CHECKED,
                              "excerpt": excerpt, "sha256": hashlib.sha256(excerpt.encode("utf-8")).hexdigest()}],
                "record_scope": "documented_historical_result", "reported_usd": 99999999,
                "notes": "WORLD_RECORD_NOTES_SENTINEL"}
        item.update(updates)
        return item

    def build(self, records=(), **kwargs):
        return knowledge.build({"records": list(records)}, kwargs.pop("asof", ASOF),
                               profiles_path=kwargs.pop("profiles_path", self.profiles), registry_path=self.registry, **kwargs)

    def test_catalog_uses_only_explicit_whitelisted_short_facts(self):
        record = self.catalog_record(
            death_year=2026, identity_confirmed=False,
            facts=[{"label": "Title", "value": "Source Artist"}, {"label": "Born", "value": "1868-11-02"},
                   {"label": "Died", "value": "1958"}, {"label": "Nationality", "value": "Japanese"},
                   {"label": "Lifespan", "value": "UNPARSED_LIFESPAN_SENTINEL"},
                   {"label": "death_year", "value": "2026"}, {"label": "identity_confirmed", "value": "false"},
                   {"label": "Description", "value": "FULLTEXT_SENTINEL"},
                   {"label": "Official website", "value": "https://private.example.com/PRIVATE_URL_SENTINEL"}])
        payload = self.build([record, self.catalog_record(kind="work"), self.catalog_record(kind="institution")])
        self.assertEqual(len(payload["artists"]), 1)
        artist = payload["artists"][0]
        self.assertEqual(set(artist), {"id", "name", "aliases", "facts", "sales"})
        self.assertTrue(artist["id"].startswith("catalog:"))
        self.assertNotIn(record["id"], artist["id"])
        self.assertEqual([fact["text"] for fact in artist["facts"]],
                         ["이름: Source Artist", "출생: 1868-11-02", "사망: 1958", "국적: Japanese"])
        for fact in artist["facts"]:
            self.assertEqual(set(fact), {"text", "url", "checked_at"})
            self.assertEqual((fact["url"], fact["checked_at"]), (record["source_url"], CHECKED))
        serialized = json.dumps(payload, ensure_ascii=False)
        for forbidden in ("SENTINEL", "death_year", "identity_confirmed", "2026년 사망", "private-ontology-uuid"):
            self.assertNotIn(forbidden, serialized)

    def test_uncollected_or_unsafe_catalog_evidence_is_not_usable(self):
        for url in ("http://artsandculture.google.com/entity/one", "https://user:pass@example.com/artist",
                    "https://localhost/artist", "https://127.0.0.1/artist", "https://[::1]/artist",
                    "https://catalog.internal/artist", "https://example.com/artist?api_key=secret",
                    "https://example.com:444/artist", "https://example.com/artist\n"):
            with self.subTest(url=url):
                self.assertEqual(self.build([self.catalog_record(source_url=url)])["artists"], [])
        for checked in (None, False, "2026-02-30", "2026-11-27T09:00:00", "2026-12-02", "2026-12-02T00:00:00Z"):
            with self.subTest(checked=checked):
                self.assertEqual(self.build([self.catalog_record(checked_at=checked)])["artists"], [])

    def test_invalid_fact_dates_and_nonfacts_do_not_invent_an_introduction(self):
        record = self.catalog_record(death_year=2026, identity_confirmed=False,
                                     facts=[{"label": "Born", "value": "2026-02-30"},
                                            {"label": "Died", "value": "9999"},
                                            {"label": "Born", "value": "1937 biography text"},
                                            {"label": "Description", "value": "Invented biography"}])
        self.assertEqual(self.build([record])["artists"][0]["facts"], [])
        self.assertEqual(self.build([self.catalog_record(facts=[])])["artists"][0]["facts"], [])
        self.write_registry(self.record(artist_raw="Pablo Picasso", artist_key="pablo picasso"))
        artist = self.build()["artists"][0]
        self.assertEqual((artist["name"], artist["facts"]), ("Pablo Picasso", []))
        self.assertEqual(len(artist["sales"]), 1)

    def test_editorial_fact_projection_preserves_provenance_and_drops_invalid_evidence(self):
        fact = self.editorial()["facts"][0]
        invalid = [{**fact, "checked_at": value} for value in (None, "2026-02-30", "2026-12-02", "2026-11-27T09:00:00")]
        invalid += [{**fact, "url": value} for value in ("http://www.hockney.com/", "https://localhost/a", "https://example.com/?token=x")]
        invalid += [{**fact, "text": "x" * 1001}, {**fact, "text": "Injected\ntext"}, {**fact, "text": "[S9] fake citation"}]
        self.write_profiles(self.editorial(facts=[{**fact, "raw_excerpt": "NEVER_EXPORT_SENTINEL"}] + invalid))
        payload = self.build()
        self.assertEqual(payload["artists"][0]["facts"], [fact])
        self.assertNotIn("NEVER_EXPORT_SENTINEL", json.dumps(payload))

    def test_exact_registry_key_binding_is_reviewed_not_a_name_merge(self):
        self.write_profiles(self.editorial())
        first = self.record()
        second = self.record(record_id="another-person", sale_id="other-sale", artist_key="another david hockney")
        self.write_registry(first, second)
        catalog = [self.catalog_record(title="David Hockney", facts=[{"label": "Born", "value": "1900"}]),
                   self.catalog_record(title="David Hockney", source_url="https://artsandculture.google.com/entity/namesake/two",
                                       facts=[{"label": "Born", "value": "1980"}])]
        payload = self.build(catalog, aliases={"호크니": ["david hockney"], "공통이름": ["david hockney", "other artist"],
                                               "퍼지이름": ["david-hockney"]})
        self.assertEqual(len(payload["artists"]), 4)
        self.assertEqual(len({artist["id"] for artist in payload["artists"]}), 4)
        editorial = next(artist for artist in payload["artists"] if artist["id"] == "editorial:david-hockney")
        auction = next(artist for artist in payload["artists"] if artist["id"].startswith("auction:"))
        self.assertEqual((len(editorial["facts"]), len(editorial["sales"])), (1, 1))
        self.assertEqual((auction["facts"], len(auction["sales"])), ([], 1))
        for artist in payload["artists"]:
            self.assertIn("호크니", artist["aliases"])
            self.assertNotIn("공통이름", artist["aliases"])
            self.assertNotIn("퍼지이름", artist["aliases"])
            if artist["id"].startswith("catalog:"):
                self.assertEqual(artist["sales"], [])

    def test_ambiguous_editorial_bindings_and_duplicate_ids_fail_closed(self):
        for second in (self.editorial(id="another-hockney"), self.editorial(auction_artist_key="another key")):
            with self.subTest(second=second):
                self.write_profiles(self.editorial(), second)
                with self.assertRaisesRegex(ValueError, "ambiguous|duplicate"):
                    self.build()

    def test_ambiguous_public_catalog_identity_is_not_guessed(self):
        one = self.catalog_record(title="Person One", facts=[{"label": "Born", "value": "1900"}])
        two = self.catalog_record(title="Person Two", facts=[{"label": "Born", "value": "1980"}])
        self.assertEqual(self.build([one, two])["artists"], [])

    def test_source_local_ids_ignore_internal_ids_and_input_order(self):
        first = self.catalog_record()
        second = self.catalog_record(source_url="https://artsandculture.google.com/entity/other/two", title="Other Artist")
        expected = self.build([first, second])
        first["id"] = "a-completely-different-internal-id"
        self.assertEqual(expected, self.build([second, first]))
        first["source_url"] = "https://artsandculture.google.com/entity/another-source/three"
        self.assertNotEqual(expected, self.build([first, second]))

    def test_native_sales_and_selected_official_source_dates_are_preserved(self):
        original = self.record()
        lot_evidence = copy.deepcopy(original["evidence"][0])
        lot_evidence["url"] = original["url"]
        original["evidence"].insert(0, lot_evidence)
        gbp = self.record(record_id="splash", house="Sotheby's London", sale_id="L20020", lot_number="16",
                          sale_date="2020-02-11", title="The Splash", currency="GBP", price_native=23117000,
                          url="https://www.sothebys.com/en/articles/the-splash",
                          evidence=[{**original["evidence"][1], "url": "https://www.sothebys.com/en/articles/the-splash"}])
        self.write_profiles(self.editorial())
        self.write_registry(original, gbp)
        payload = self.build()
        sales = payload["artists"][0]["sales"]
        self.assertEqual([(sale["date"], sale["currency"], sale["amount"], sale["basis"]) for sale in sales],
                         [("2020-02-11", "GBP", 23117000, "hammer_plus_premium"),
                          ("2018-11-15", "USD", 90312500, "hammer_plus_premium")])
        for sale, record in zip(sales, (gbp, original)):
            self.assertEqual(set(sale), {"title", "date", "house", "currency", "amount", "basis", "url", "checked_at"})
            self.assertEqual((sale["title"], sale["house"], sale["checked_at"]), (record["title"], record["house"], CHECKED))
        self.assertEqual(sales[1]["url"], "https://press.christies.com/verified-result")
        self.assertNotIn("SENTINEL", json.dumps(payload))
        self.assertNotIn("reported_usd", json.dumps(payload))

    def test_registry_requires_validated_evidence_not_raw_lots_or_unverified_claims(self):
        invalid = [self.record(evidence=[]), self.record(price_native=True), self.record(currency="usd"),
                   self.record(price_basis="estimate"), self.record(record_scope="world_record")]
        wrong_hash = self.record()
        wrong_hash["evidence"][0]["sha256"] = "0" * 64
        invalid.append(wrong_hash)
        wrong_source = self.record()
        wrong_source["evidence"][0]["url"] = "https://unrelated.example.com/claim"
        invalid.append(wrong_source)
        for record in invalid:
            with self.subTest(record=record):
                self.write_registry(record)
                with self.assertRaises(ValueError):
                    self.build()

    def test_asof_excludes_future_verification_without_relabeling_old_evidence(self):
        self.write_profiles(self.editorial())
        self.write_registry(self.record())
        before = self.build(asof="2026-11-26")["artists"][0]
        self.assertEqual((before["facts"], before["sales"]), ([], []))
        on_verification_day = self.build(asof="2026-11-27")["artists"][0]
        self.assertEqual(on_verification_day["facts"], [])
        self.assertEqual(on_verification_day["sales"][0]["checked_at"], CHECKED)
        self.assertEqual(self.build()["artists"][0]["facts"][0]["checked_at"], ASOF)

    def test_curated_hockney_is_data_not_a_code_special_case(self):
        payload = self.build(profiles_path=knowledge.PROFILES_PATH)
        artist = next(artist for artist in payload["artists"] if artist["name"] == "David Hockney")
        self.assertEqual(artist["aliases"], ["데이비드 호크니", "호크니"])
        self.assertEqual(len(artist["facts"]), 7)
        self.assertTrue(all(fact["url"] == CHRONOLOGY and fact["checked_at"] == ASOF for fact in artist["facts"]))
        self.assertIn("미술가", artist["facts"][0]["text"])
        self.assertTrue(any("1972" in fact["text"] and "Pool with Two Figures" in fact["text"] for fact in artist["facts"]))

    def test_daily_export_writes_server_knowledge_after_catalog_in_staging(self):
        catalog = {"records": [self.catalog_record(facts=[{"label": "Born", "value": "1980"}])]}
        self.write_profiles(self.editorial())
        self.write_registry(self.record())
        out = self.root / "web-data"
        connection = Mock()
        exporter = Mock(watch={})
        exporter.page.return_value = {}
        exporter.logic.return_value = {}
        real_write = knowledge.write

        def write_knowledge(data, asof, path, **kwargs):
            self.assertEqual(json.loads((path.parent / "catalog.json").read_text(encoding="utf-8")), catalog)
            self.assertEqual(path.parent.name, "web-data.building")
            return real_write(data, asof, path, profiles_path=self.profiles, registry_path=self.registry, **kwargs)

        with patch.object(web_export.sqlite3, "connect", return_value=connection), \
                patch.object(web_export, "WebView"), patch.object(web_export, "Exporter", return_value=exporter), \
                patch.object(web_export.search_index, "write"), \
                patch.object(web_export.search_index, "_aliases", return_value={"출처작가": ["source artist"]}) as spellings, \
                patch.object(google_arts, "catalog_payload", return_value=catalog) as catalog_call, \
                patch.object(knowledge, "write", side_effect=write_knowledge):
            result = web_export.export(dt.date.fromisoformat(ASOF), days=1, out=out, db_path=self.root / "never-opened.sqlite")
        self.assertEqual((result["pages"], result["dates"]), (4, 1))
        self.assertFalse(out.with_name("web-data.building").exists())
        catalog_call.assert_called_once_with(connection)
        spellings.assert_called_once_with(connection, [["Source Artist"]])
        connection.close.assert_called_once()
        exported = json.loads((out / "chat_knowledge.json").read_text(encoding="utf-8"))
        self.assertEqual((exported["version"], exported["asof"]), (1, ASOF))
        artist = next(artist for artist in exported["artists"] if artist["name"] == "Source Artist")
        self.assertEqual(artist["aliases"], ["출처작가"])
        self.assertEqual(artist["facts"][0]["text"], "출생: 1980")


if __name__ == "__main__":
    unittest.main()
