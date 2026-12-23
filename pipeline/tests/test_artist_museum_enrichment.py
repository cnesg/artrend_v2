"""Offline museum supplement contracts; no network or production database access."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from artrend_mag import artist_museum_enrichment as museum
from artrend_mag.http import Blocked, FetchError, Response
from artrend_mag.runner import RunContext


ARTIST = {"sample_id": "artist-1", "name": "Claude Monet", "expected_names": ["Oscar-Claude Monet"],
          "qid": "Q296", "editorial_region": "Europe", "period": "modern", "selection_rationale": "Fixture"}
ROSTER = {"sample_type": "purposive", "selection_rationale": "Fixture", "artists": [ARTIST]}


def object_data(**updates):
    return {"objectID": 437104, "title": "Fixture work", "artistDisplayName": "Claude Monet",
            "artistWikidata_URL": "https://www.wikidata.org/wiki/Q296",
            "repository": "Metropolitan Museum of Art, New York, NY", "objectDate": "ca. 1890",
            "objectBeginDate": 1885, "objectEndDate": 1895, **updates}


def state():
    return {"roster_sha256": "fixture", "status": "pending", "request_attempts": 0,
            "artists": {}, "works": {}, "errors": [], "limit": 100}


class FakeFetcher:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []
        self._robots_state = {"collectionapi.metmuseum.org": "fixture"}

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = next(self.results)
        if isinstance(item, Exception):
            raise item
        content = json.dumps(item).encode()
        return Response(url, url, 200, content, "application/json", "2026-12-15T17:00:00+09:00",
                        hashlib.sha256(content).hexdigest(), None)


def context(fetcher):
    return RunContext(None, "fixture", museum.SOURCE, "incremental", {}, fetcher)


class MuseumIdentityTests(unittest.TestCase):
    def test_explicit_id_not_ambiguous_name(self):
        verified = museum.identity(ARTIST, object_data(artistDisplayName="Different transliteration"))
        self.assertEqual(verified["status"], "verified_id")
        candidate = museum.identity(ARTIST, object_data(artistWikidata_URL=None))
        self.assertEqual(candidate["status"], "candidate")
        self.assertTrue(candidate["manual_review"])
        mismatch = museum.identity(ARTIST, object_data(artistWikidata_URL="https://www.wikidata.org/wiki/Q999"))
        self.assertEqual(mismatch["status"], "conflicting_id")
        spoof = museum.identity(ARTIST, object_data(artistWikidata_URL="https://evil.example/wiki/Q296"))
        self.assertEqual(spoof["status"], "candidate")

    def test_attribution_and_all_constituents_are_preserved(self):
        constituents = [{"name": "Claude Monet", "role": "Artist"}, {"name": "A workshop", "role": "Maker"}]
        obj = object_data(artistPrefix="After", artistSuffix="Workshop of", artistRole="Designer",
                          constituents=constituents, tags=[{"term": "Trees", "AAT_URL": "http://vocab.getty.edu/aat/1"}])
        work = museum.normalize_object(obj, ARTIST, {"sha256": "fixture"})
        bundle = museum.import_bundle([work])
        self.assertEqual(bundle["mappings"][0]["attribution_status"], "pending_review")
        attribution = bundle["mappings"][0]["attribution"]
        self.assertEqual(attribution["artistPrefix"], "After")
        self.assertEqual(attribution["artistSuffix"], "Workshop of")
        self.assertEqual(attribution["artistRole"], "Designer")
        self.assertEqual(attribution["constituents"], constituents)
        self.assertEqual(work["tags"], obj["tags"])
        self.assertEqual(work["objectDate"], "ca. 1890")
        self.assertEqual(work["objectBeginDate"], 1885)
        self.assertFalse(work["representative_work"])
        self.assertIsNone(work["uid"])

    def test_missing_fields_and_no_unsupported_mappings(self):
        work = museum.normalize_object({"objectID": 1}, ARTIST, {})
        self.assertIsNone(work["title"])
        self.assertIsNone(work["objectBeginDate"])
        self.assertIsNone(work["rightsAndReproduction"])
        self.assertEqual(museum.import_bundle([work])["mappings"], [])
        candidate = museum.normalize_object(object_data(artistWikidata_URL=None), ARTIST, {})
        self.assertEqual([m["type"] for m in museum.import_bundle([candidate])["mappings"]], ["HELD_BY"])
        with self.assertRaises(ValueError):
            museum.normalize_object({"objectID": "../escape"}, ARTIST, {})

    def test_stable_ids(self):
        first = museum.normalize_object(object_data(), ARTIST, {})
        second = museum.normalize_object(object_data(title="Changed"), ARTIST, {})
        other = museum.normalize_object(object_data(objectID=2), ARTIST, {})
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["id"], other["id"])


class MuseumCollectionTests(unittest.TestCase):
    def test_cli_accepts_resolved_roster_without_retrying_block(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            roster_path = root / "resolved_roster.json"
            roster_path.write_text(json.dumps(ROSTER), encoding="utf-8")
            current = state()
            current["status"] = "blocked"
            current["roster_sha256"] = hashlib.sha256(
                json.dumps(ROSTER, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            museum.save_json(root, "checkpoint.json", current)
            with patch.object(museum, "output_root", return_value=root), patch.object(
                    museum, "Fetcher") as fetcher, patch("builtins.print"):
                museum.main(["--limit", "1", "--roster", str(roster_path)])
            fetcher.assert_not_called()
            manifest = json.loads((root / "source_manifest.json").read_text())
            self.assertEqual(manifest["state"], "blocked")
            self.assertEqual(manifest["limit"], 1)

    def test_bounded_search_exports_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current = state()
            fetcher = FakeFetcher([{"total": 41, "objectIDs": [437104, 437104, 2, 3]},
                                   object_data(), object_data(objectID=2)])
            with patch.object(museum.config, "WORK_ROOT", root):
                museum.collect(context(fetcher), root, ROSTER, current)
                resumed = FakeFetcher([])
                museum.collect(context(resumed), root, ROSTER, current)
            self.assertEqual(len(fetcher.calls), 3)
            self.assertEqual(resumed.calls, [])
            self.assertEqual(fetcher.calls[0][0], museum.SEARCH)
            self.assertEqual(fetcher.calls[0][1]["params"],
                             {"q": "Claude Monet", "artistOrCulture": "true", "limit": 3, "offset": 0})
            self.assertEqual(len(current["works"]), 2)
            for name in ("museum_works.json", "source_manifest.json", "import_bundle.json", "coverage.csv"):
                self.assertTrue((root / name).exists())
            self.assertIn("sample_not_exhaustive", (root / "coverage.csv").read_text())
            for work in current["works"].values():
                self.assertTrue((root / work["evidence"]["raw_path"]).exists())

    def test_block_stops_entire_source_and_resume_does_not_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current = state()
            fetcher = FakeFetcher([{"total": 3, "objectIDs": [437104, 2]}, object_data(),
                                   Blocked("http_block", museum.DETAIL + "2", 403)])
            roster = {**ROSTER, "artists": [ARTIST, {**ARTIST, "sample_id": "artist-2"}]}
            with patch.object(museum.config, "WORK_ROOT", root):
                museum.collect(context(fetcher), root, roster, current)
                resumed = FakeFetcher([])
                museum.collect(context(resumed), root, roster, current)
            self.assertEqual(current["status"], "blocked")
            self.assertEqual(len(current["works"]), 1)
            self.assertEqual(len(fetcher.calls), 3)
            self.assertEqual(resumed.calls, [])
            self.assertNotIn("artist-2", current["artists"])
            self.assertEqual(current["errors"][-1]["status"], 403)

    def test_duplicate_object_across_artists_has_one_node(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current = state()
            roster = {**ROSTER, "artists": [ARTIST, {**ARTIST, "sample_id": "artist-2"}]}
            fetcher = FakeFetcher([{"objectIDs": [437104]}, object_data(), {"objectIDs": [437104]}])
            with patch.object(museum.config, "WORK_ROOT", root):
                museum.collect(context(fetcher), root, roster, current)
            self.assertEqual(len(current["works"]), 1)
            self.assertEqual(len(next(iter(current["works"].values()))["artist_matches"]), 2)
            self.assertEqual(len(fetcher.calls), 3)

    def test_transport_cap_counts_robots_retries_and_redirects(self):
        current = state()
        current["request_attempts"] = 348
        persisted = []
        sleeps = []
        guard = museum.RequestBudget(current, lambda: persisted.append(current["request_attempts"]),
                                     clock=lambda: 100.0, sleep=sleeps.append)
        sent = []

        def transport(request, **kwargs):
            sent.append(request.url)
            return SimpleNamespace(status_code=200)

        send = guard.wrap(transport)
        send(SimpleNamespace(url="https://collectionapi.metmuseum.org/robots.txt"))
        send(SimpleNamespace(url=museum.SEARCH))
        with self.assertRaises(FetchError):
            send(SimpleNamespace(url=museum.SEARCH))
        self.assertEqual(len(sent), 2)
        self.assertEqual(persisted, [349, 350])
        self.assertEqual(sleeps, [3.0])
        with self.assertRaises(Blocked):
            send(SimpleNamespace(url="https://unapproved.example/redirect"))

    def test_transport_failed_attempt_consumes_budget(self):
        current = state()
        guard = museum.RequestBudget(current, lambda: None)

        def transport(request, **kwargs):
            raise OSError("connection failed")

        with self.assertRaises(OSError):
            guard.wrap(transport)(SimpleNamespace(url=museum.SEARCH))
        self.assertEqual(current["request_attempts"], 1)

    def test_safe_paths_and_required_scratch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for unsafe in ("", "..", "../outside", "/absolute", "a/b", "a\\b"):
                with self.assertRaises(ValueError):
                    museum.safe_child(root, unsafe)
            (root / "link").symlink_to(root / "elsewhere")
            with self.assertRaises(ValueError):
                museum.safe_child(root, "link")
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaises(ValueError):
                    museum.output_root()


if __name__ == "__main__":
    unittest.main()
