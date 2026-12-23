"""Offline fixtures: no network or production writes."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from artrend_mag import artist_enrichment as ae
from artrend_mag.http import Blocked, Response


def claim(prop, value, rank="normal", datatype="wikibase-item"):
    return {"id": "Q762$fixture-" + prop, "rank": rank,
            "mainsnak": {"property": prop, "snaktype": "value", "datatype": datatype,
                         "datavalue": {"value": value}},
            "qualifiers": {"P580": [{"snaktype": "somevalue"}]},
            "references": [{"hash": "fixture-reference", "snaks": {"P248": [
                {"snaktype": "value", "datavalue": {"value": {"id": "Q123"}}}]}}]}


def fixture(qid="Q762", name="Leonardo da Vinci"):
    return {"id": qid, "labels": {"en": {"value": name}},
            "aliases": {"it": [{"value": "Leonardo"}]},
            "claims": {"P31": [claim("P31", {"id": "Q5"})],
                       "P569": [claim("P569", {"time": "+1452-00-00T00:00:00Z", "precision": 9,
                        "calendarmodel": "http://www.wikidata.org/entity/Q1985786"}, datatype="time")],
                       "P135": [claim("P135", {"id": "Q4692"}),
                                claim("P135", {"id": "Q999"}, "deprecated")],
                       "P800": [claim("P800", {"id": "Q12418"}), claim("P800", {"id": "Q12418"})]}}


class FakeContext:
    def __init__(self, fixtures, blocked=False):
        self.fixtures, self.blocked, self.calls, self.stats = fixtures, blocked, [], {}

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        self.stats["http_requests"] = self.stats.get("http_requests", 0) + 1
        if self.blocked:
            raise Blocked("http_block", url, 403, "fixture")
        if kwargs.get("params"):
            content = b'{"search":[]}'
            return Response(url, url, 200, content, "application/json", "2026-12-15T17:00:00+09:00",
                            hashlib.sha256(content).hexdigest(), "raw/search-fixture.json")
        qid = url.rsplit("/", 1)[1].split(".")[0]
        content = json.dumps({"entities": {qid: self.fixtures.get(qid, {"id": qid, "labels": {}, "claims": {}})}}).encode()
        return Response(url, url, 200, content, "application/json", "2026-12-15T17:00:00+09:00",
                        hashlib.sha256(content).hexdigest(), "raw/fixture.json")


class ArtistEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.roster = ae.load_roster()

    def tearDown(self):
        self.directory.cleanup()

    def test_roster_exactly_100_diverse_and_unique(self):
        rows = self.roster["artists"]
        self.assertEqual(len(rows), 100)
        self.assertEqual(len({r["sample_id"] for r in rows}), 100)
        self.assertGreater(len({r["editorial_region"] for r in rows}), 10)
        self.assertGreater(len({r["period"] for r in rows}), 8)
        self.assertTrue(all(r["selection_rationale"] and r["expected_names"] for r in rows))

    def test_identity_mismatch_and_alias(self):
        row = self.roster["artists"][0]
        self.assertTrue(ae.identity_matches(row, fixture()))
        self.assertFalse(ae.identity_matches(row, fixture(name="Different Person")))
        self.assertFalse(ae.identity_matches(row, fixture(qid="Q999")))
        self.assertTrue(ae.identity_matches({**row, "expected_names": ["Leonardo"]}, fixture()))

    def test_nullable_and_malformed_studio_external_ids(self):
        stage = self.root / "stage"
        ae.save(self.root / "studio_coverage_candidates.json", {"rows": [
            {"name": "Leonardo", "external_ids": None},
            {"name": "Leonardo", "external_ids": "wikidata:Q999"},
            {"name": "Leonardo", "external_ids": [None, 2, "wikidata:Q762"]}]})
        collector = ae.Collector(FakeContext({}), stage, self.roster)
        self.assertEqual(collector.local_candidates, {"leonardo": {"Q762"}})

    def test_taxonomy_label_batches_resume_and_budget(self):
        ae.save(self.root / "taxonomy.json", {"nodes": [
            {"source_id": "wikidata:Q" + str(i), "labels": {}} for i in range(1, 52)]})
        state = {"requests_accounted": 305, "blocked": None, "outcomes": []}
        fake = Mock()
        fake.s = Mock()
        fake.cache = Mock()
        calls = []

        def fetch(url, **kwargs):
            ids = kwargs["params"]["ids"].split("|")
            calls.append(ids)
            content = json.dumps({"entities": {q: {"labels": {"en": {"value": q}}} for q in ids}}).encode()
            return Response(url, url, 200, content, "application/json", "fixture-time",
                            hashlib.sha256(content).hexdigest(), "raw/labels.json")

        fake.get.side_effect = fetch
        with patch.object(ae, "Fetcher", return_value=fake):
            ae.collect_labels(self.root, state)
            ae.collect_labels(self.root, state)
        self.assertEqual([len(c) for c in calls], [50, 1])
        self.assertEqual(len(state["label_entities"]), 51)
        self.assertEqual(state["requests_accounted"], 307)
        self.assertEqual(state["label_entities"]["Q1"]["provenance"]["raw_path"], "raw/labels.json")
        state["label_entities"].clear()
        state["requests_accounted"] = 349
        with patch.object(ae, "Fetcher", return_value=fake):
            ae.collect_labels(self.root, state)
        self.assertEqual(len(calls), 2)

    def test_deprecated_precision_qualifiers_references(self):
        claims = ae.statements(fixture())
        self.assertEqual(ae.item_ids(claims, "P135"), ["Q4692"])
        date = claims["P569"][0]
        self.assertEqual(date["mainsnak"]["datavalue"]["value"]["precision"], 9)
        self.assertEqual(date["mainsnak"]["datavalue"]["value"]["time"], "+1452-00-00T00:00:00Z")
        self.assertEqual(date["references"][0]["hash"], "fixture-reference")
        self.assertIn("P580", date["qualifiers"])
        claims["P570"] = [{"mainsnak": {"snaktype": "novalue"}}, {"mainsnak": {"snaktype": "somevalue"}}]
        self.assertEqual(ae.value_count(claims, "P570"), 0)
        self.assertEqual(ae.value_count(claims, "P569"), 1)

    def test_duplicates_resume_and_export_counts(self):
        work = fixture("Q12418", "Mona Lisa")
        work["claims"] = {"P170": [claim("P170", {"id": "Q762"})],
                          "P195": [claim("P195", {"id": "Q19675"})]}
        ctx = FakeContext({"Q762": fixture(), "Q12418": work})
        collector = ae.Collector(ctx, self.root, self.roster)
        collector.collect(1, label_limit=0)
        self.assertEqual(len(ctx.calls), 2)
        resume = ae.Collector(ctx, self.root, self.roster)
        resume.collect(1, label_limit=0)
        self.assertEqual(len(ctx.calls), 2)
        audit = {"status": "missing", "artists": {}}
        manifest = ae.export(self.root, self.roster, resume.state, audit)
        self.assertEqual(manifest["sample_count"], 100)
        self.assertEqual(manifest["matched_unverified"], 1)
        with (self.root / "coverage.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows[0]["works_staged"], "1")
        bundle = json.loads((self.root / "import_bundle.json").read_text())
        self.assertFalse(bundle["immediately_importable"])
        self.assertTrue(bundle["schema_approval_required"])
        attrs_candidate = bundle["compatible_artist_attrs_candidates"][0]
        self.assertNotIn("attrs", attrs_candidate)
        self.assertEqual(attrs_candidate["attrs_merge_patch"]["movements"], ["Q4692"])
        self.assertTrue(all(r["existing_graph_uid"] is None for r in bundle["records"]))
        self.assertTrue(all(not r["identity_verified"] for r in bundle["records"]))
        for filename, sha in manifest["files"].items():
            self.assertEqual(hashlib.sha256((self.root / filename).read_bytes()).hexdigest(), sha)

    def test_block_stops_source_and_persists_on_resume(self):
        ctx = FakeContext({}, blocked=True)
        collector = ae.Collector(ctx, self.root, self.roster)
        collector.collect(5)
        self.assertEqual(len(ctx.calls), 1)
        resumed = ae.Collector(ctx, self.root, self.roster)
        resumed.collect(100)
        self.assertEqual(len(ctx.calls), 1)
        self.assertEqual(resumed.state["blocked"]["status"], 403)
        manifest = ae.export(self.root, self.roster, resumed.state, {"status": "missing", "artists": {}})
        self.assertEqual(manifest["sample_count"], 100)
        self.assertEqual(manifest["matched_unverified"], 0)

    def test_mismatch_never_fetches_works_or_stages_relations(self):
        ctx = FakeContext({"Q762": fixture(name="Not Leonardo")})
        collector = ae.Collector(ctx, self.root, self.roster)
        collector.collect(1, label_limit=0)
        self.assertEqual(len(ctx.calls), 2)
        ae.export(self.root, self.roster, collector.state, {"status": "missing", "artists": {}})
        bundle = json.loads((self.root / "import_bundle.json").read_text())
        self.assertEqual(bundle["records"][0]["identity_status"], "unresolved")
        self.assertEqual(bundle["edges"], [])

    def test_budget_and_changed_roster(self):
        ctx = FakeContext({"Q762": fixture()})
        collector = ae.Collector(ctx, self.root, self.roster, cap=8)
        collector.collect(100)
        self.assertLessEqual(collector.state["requests_accounted"], 8)
        altered = {**self.roster, "selection_rationale": "changed"}
        with self.assertRaises(ValueError):
            ae.Collector(ctx, self.root, altered)

    def test_unknown_id_search_candidate_requires_human_and_name(self):
        row = {**self.roster["artists"][0], "qid": None}
        ctx = FakeContext({"Q762": fixture()})
        original_fetch = ctx.fetch

        def search_fetch(url, **kwargs):
            if kwargs.get("params"):
                ctx.calls.append(url)
                ctx.stats["http_requests"] = ctx.stats.get("http_requests", 0) + 1
                content = json.dumps({"search": [{"id": "Q762", "label": "Leonardo da Vinci"}]}).encode()
                return Response(url, url, 200, content, "application/json", "fixture-time",
                                hashlib.sha256(content).hexdigest(), "raw/search.json")
            return original_fetch(url, **kwargs)

        ctx.fetch = search_fetch
        collector = ae.Collector(ctx, self.root, self.roster)
        self.assertEqual(collector.resolve_identity(row), "Q762")
        self.assertTrue(collector.state["resolutions"]["A001"]["pending_review"])
        self.assertEqual(len(ctx.calls), 2)
        self.assertEqual(collector.resolve_identity(row), "Q762")
        self.assertEqual(len(ctx.calls), 2)

    def test_scratch_is_required_and_rejects_traversal(self):
        for value in ("", "../../production", "/tmp/elsewhere"):
            with patch.dict(ae.os.environ, {"ARTREND_SCRATCH": value}):
                with self.assertRaises(ValueError):
                    ae.scratch_root()
        with patch.dict(ae.os.environ, {"ARTREND_SCRATCH": "ArtistEnrichmentTest"}), patch.object(ae.config, "DB_PATH", Path("/production/db.sqlite")):
            with self.assertRaises(ValueError):
                ae.scratch_root()

    def test_read_only_audit_requires_confirmed_external_ids(self):
        db = self.root / "production.sqlite"
        con = sqlite3.connect(db)
        con.executescript((ae.config.WORK_ROOT / "artrend_mag/schema.sql").read_text())
        con.execute("INSERT INTO entities(entity_id,entity_type,canonical_name,id_namespace,id_value,verification_status,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?)",
                    ("ent_fixture", "person", "Wrong local display name", "wikidata", "Q762", "source_asserted", "now", "now"))
        con.commit()
        con.close()
        before = db.read_bytes()
        audit = ae.audit_database(db, self.roster["artists"])
        self.assertEqual(audit["artists"]["A001"]["status"], "external_id_present_not_verified")
        self.assertEqual(db.read_bytes(), before)
        con = sqlite3.connect(db)
        con.execute("UPDATE entities SET verification_status='confirmed'")
        con.commit()
        con.close()
        before = db.read_bytes()
        audit = ae.audit_database(db, self.roster["artists"])
        self.assertEqual(audit["artists"]["A001"]["entity"]["entity_id"], "ent_fixture")
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(audit["artists"]["A002"]["status"], "external_id_not_observed")


if __name__ == "__main__":
    unittest.main()
