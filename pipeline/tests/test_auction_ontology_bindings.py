import contextlib
import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from artrend_mag import auction_ontology_bindings as B
from artrend_mag import auction_ontology_import as receipts
from artrend_mag import auction_records


def node(class_name, uid, **properties):
    return dict(labels=["_Entity", class_name], properties=dict(properties, uid=uid))


class FakeClient:
    """Simulate only installed RPC boundaries; never import osmcp or contact a graph."""

    def __init__(self, latest, nodes):
        self.latest = latest
        self.nodes = copy.deepcopy(nodes)
        self.calls = []
        self.writes = []
        self.before_receipts = {}
        self.init_count = 0
        self.update_count = None
        self.update_enabled = True
        self.create_enabled = True
        self.create_response = None
        self.before_update = None
        self.after_update = None
        self.after_create = None

    def init(self):
        self.init_count += 1

    def _before_write(self, tool, arguments):
        report = json.loads(self.latest.read_text(encoding="utf-8"))
        receipt = Path(report["receipt"])
        if (report["mode"] != "apply" or report["phase"] != "before_apply"
                or report["applied"] or receipt.read_bytes() != self.latest.read_bytes()):
            raise AssertionError("An immutable complete before-apply receipt must precede writes")
        self.before_receipts[receipt] = receipt.read_bytes()
        self.writes.append((tool, copy.deepcopy(arguments)))

    def find(self, class_name=None, **criteria):
        return [item for item in self.nodes if (class_name is None or class_name in item["labels"])
                and all(item["properties"].get(key) == value for key, value in criteria.items())]

    def call(self, tool, **arguments):
        self.calls.append((tool, copy.deepcopy(arguments)))
        if tool == "entity_create":
            self._before_write(tool, arguments)
            if (arguments["class_name"] != "Institution" or not isinstance(arguments["properties"], str)
                    or not isinstance(arguments["match_keys"], str)
                    or json.loads(arguments["match_keys"]) != ["uid"]):
                raise AssertionError("Only an Institution UID-only create is permitted")
            properties = json.loads(arguments["properties"])
            if properties != dict(B.HOUSE_PROPERTIES, uid=B.house_uid(B.HOUSE_PROPERTIES["house_code"])):
                raise AssertionError("Only the verified NY house may be created")
            if self.create_enabled:
                if self.find(uid=properties["uid"]):
                    raise AssertionError("UID collision was not checked before creation")
                self.nodes.append(dict(labels=["_Entity", "Institution"],
                                       properties=dict(properties, created_at="server-created", updated_at="server-created")))
            if self.after_create:
                self.after_create(self)
            response = self.create_response if self.create_response is not None else dict(status="ok", entity=properties)
            return json.dumps(response, ensure_ascii=False)
        if tool != "neo4j_cypher" or not isinstance(arguments.get("params"), str):
            raise AssertionError("Only installed JSON-string Cypher parameters are permitted")
        query, params = arguments["query"], json.loads(arguments["params"])
        if query == B.ARTIST_UPDATE:
            self._before_write(tool, arguments)
            for guard in ("a.artist_key IS NULL", "a.name = $name", "a.birth_year = $birth_year",
                          "a.aliases = $aliases", "a.external_ids = $external_ids"):
                if guard not in query:
                    raise AssertionError("Missing exact update guard: " + guard)
            if self.before_update:
                self.before_update(self)
            candidates = [item for item in self.find("Artist", uid=params["uid"])
                          if item["properties"].get("artist_key") is None
                          and item["properties"].get("name") == params["name"]
                          and item["properties"].get("birth_year") == params["birth_year"]
                          and item["properties"].get("aliases") == params["aliases"]
                          and item["properties"].get("external_ids") == params["external_ids"]]
            changed = 0
            if len(candidates) == 1 and self.update_enabled:
                candidates[0]["properties"]["artist_key"] = params["artist_key"]
                changed = 1
            if self.after_update:
                self.after_update(self)
            return json.dumps([dict(updated=self.update_count if self.update_count is not None else changed)])
        if any(word in query.upper().split() for word in ("SET", "CREATE", "MERGE", "DELETE", "REMOVE")):
            raise AssertionError("Unexpected graph mutation")
        if query == "MATCH (n) WHERE n.uid = $uid RETURN count(n) AS count":
            return json.dumps([dict(count=len(self.find(uid=params["uid"])))])
        if "RETURN labels(n) AS labels, " in query:
            class_name = query.split("(n:", 1)[1].split(")", 1)[0]
            fields = [part.split(" AS ", 1)[1] for part in query.split("RETURN labels(n) AS labels, ", 1)[1].split(", ")]
            if any(field not in (*B.ARTIST_FIELDS, *B.HOUSE_FIELDS) for field in fields):
                raise AssertionError("Unrelated properties must not be fetched")
            rows = [dict(labels=copy.deepcopy(item["labels"]), **{field: copy.deepcopy(item["properties"].get(field))
                    for field in fields}) for item in self.find(class_name, uid=params["uid"])]
            return json.dumps(rows, ensure_ascii=False)
        if query.startswith("MATCH (n:") and "WHERE n." in query:
            class_name = query.split("(n:", 1)[1].split(")", 1)[0]
            field = query.split("WHERE n.", 1)[1].split(" =", 1)[0]
            matches = self.find(class_name, **{field: params["value"]})
            if query.endswith("RETURN count(n) AS count"):
                return json.dumps([dict(count=len(matches))])
            if query.endswith("RETURN n.uid AS uid ORDER BY n.uid LIMIT 10"):
                matches.sort(key=lambda item: item["properties"].get("uid") or "")
                return json.dumps([dict(uid=item["properties"].get("uid")) for item in matches[:10]])
        raise AssertionError("Unexpected query: " + query)


class AuctionOntologyBindingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.latest = self.root / "work/audit/bindings.json"
        self.config_path = self.root / "bindings.json"
        self.registry_path = self.root / "registry.json"
        self.config = json.loads(B.CONFIG.read_text(encoding="utf-8"))
        self.config_path.write_text(json.dumps(self.config, ensure_ascii=False), encoding="utf-8")
        for module in (B, receipts):
            root_patch = patch.object(module, "ROOT", self.root)
            root_patch.start()
            self.addCleanup(root_patch.stop)
        # Official-domain validation is exercised without depending on a concurrent registry edit.
        domains = patch.dict(auction_records.OFFICIAL_DOMAINS,
                             {"Sotheby's New York": ("sothebys.com",), "Sotheby's Hong Kong": ("sothebys.com",)})
        domains.start()
        self.addCleanup(domains.stop)
        self.records = [self.record("kim", B.ARTIST_KEY, "Christie's"),
                        self.record("basquiat-ny", "jean-michel basquiat", "Sotheby's New York"),
                        self.record("hockney-london", "david hockney", "Sotheby's London")]
        self.write_registry()
        self.nodes = [
            node("Artist", B.ARTIST_UID, name="Whanki Kim", aliases=["Kim Whanki"],
                 external_ids=["wikidata:Q10855929"], birth_year=1913, death_year=None,
                 artist_key=None, match_status="wikidata", attrs='{"keep": "original"}'),
            node("Artist", B.PROTECTED_ARTIST["uid"], name="김환기", artist_key="김환기", attrs="keep Korean node"),
            node("Institution", B.PROTECTED_HOUSE["uid"], name="Sotheby's London", house_code="Sotheby's London",
                 kind="auction_house", country="GB", region="Europe", attrs='{"city":"London"}'),
            node("Institution", "ar_inst_christies", name="Christie's", house_code="Christie's", kind="auction_house"),
            node("Artist", "ar_artist_q155407", name="Jean-Michel Basquiat", artist_key="jean-michel basquiat"),
            node("Artist", "ar_artist_legacy_basquiat", name="Jean-Michel Basquiat", artist_key="jeanmichel basquiat"),
            node("Artist", "ar_artist_hockney", name="David Hockney", artist_key="david hockney"),
        ]
        self.client = FakeClient(self.latest, self.nodes)

    @staticmethod
    def record(record_id, artist_key, house):
        host = "www.christies.com" if house == "Christie's" else "www.sothebys.com"
        url = f"https://{host}/en/auctions/offline-fixture-{record_id}"
        excerpt = "Official offline fixture: documented historical result, including buyer's premium."
        timestamp = "2026-11-27T09:00:00+09:00"
        return dict(record_id=record_id, house=house, sale_id=record_id, lot_number="1",
                    sale_name="Offline fixture", location="Documented location", sale_date="2017-05-18",
                    artist_raw="Fixture name is not an identity key", artist_key=artist_key, title="Fixture work",
                    medium=None, currency="USD", price_native=100, price_basis="hammer_plus_premium",
                    url=url, verified_at=timestamp, evidence=[dict(url=url, checked_at=timestamp, excerpt=excerpt,
                    sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())],
                    record_scope="documented_historical_result", reported_usd=100, notes="Offline fixture only.")

    def write_registry(self):
        self.registry_path.write_text(json.dumps(dict(version=1, records=self.records), ensure_ascii=False), encoding="utf-8")

    def plan(self):
        return B.build_plan(self.client, self.config, self.records)

    def before_receipt(self, plan):
        return receipts.persist_report(dict(mode="apply", applied=False, phase="before_apply", plan=plan,
                                            config=self.config, registry_records=self.records), self.latest)

    def apply(self, plan=None):
        plan = self.plan() if plan is None else plan
        receipt = self.before_receipt(plan)
        return B.apply_plan(self.client, plan, self.config, self.records, receipt)

    def cli(self, *args):
        spec = SimpleNamespace(name="installed_auction_bindings_osmcp", loader=Mock())
        with (patch.object(B.importlib.util, "spec_from_file_location", return_value=spec) as load,
              patch.object(B.importlib.util, "module_from_spec", return_value=self.client),
              patch.dict(sys.modules), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            code = B.main(["--registry", str(self.registry_path), "--config", str(self.config_path),
                           "--report", str(self.latest), *args])
        return code, load, spec

    def test_verified_actions_use_exact_guards_and_preserve_unrelated_nodes(self):
        plan = self.plan()
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual([item["action"] for item in plan["actions"]], ["fill_artist_key", "create_institution"])
        self.assertEqual(plan["actions"][0]["changes"], {"artist_key": "kim whanki"})
        self.assertEqual(plan["actions"][0]["before"], {field: self.nodes[0]["properties"].get(field)
                                                       for field in B.ARTIST_FIELDS})
        uid = "ar_inst_house_" + hashlib.sha1(b"Sotheby's New York").hexdigest()[:12]
        self.assertEqual(plan["actions"][1]["uid"], uid)
        self.assertNotEqual(uid, B.PROTECTED_HOUSE["uid"])
        self.assertEqual(len(plan["registry_links"]["unresolved"]), 2)
        original = copy.deepcopy(self.client.nodes)
        result = self.apply(plan)
        self.assertTrue(result["verified"])
        self.assertEqual((result["updated_artists"], result["created_institutions"]), (1, 1))
        self.assertEqual(result["registry_links"]["unresolved"], [])
        self.assertEqual(result["registry_links"]["ambiguous"], [])
        expected = copy.deepcopy(original)
        expected[0]["properties"]["artist_key"] = "kim whanki"
        self.assertEqual(self.client.nodes[:-1], expected)
        self.assertEqual(self.client.nodes[-1]["properties"]["uid"], uid)
        self.assertEqual(len(self.client.writes), 2)
        self.assertEqual(self.client.writes[1][1]["class_name"], "Institution")
        self.assertEqual(json.loads(self.client.writes[1][1]["match_keys"]), ["uid"])
        self.assertTrue(all(isinstance(args["params"], str) for tool, args in self.client.calls if tool == "neo4j_cypher"))
        self.assertFalse(any("name:" in args.get("query", "") for _, args in self.client.calls))
        self.assertFalse(any("properties(" in args.get("query", "") for _, args in self.client.calls))
        self.assertNotIn("attrs", plan["actions"][0]["before"])
        self.assertNotIn("content", plan["actions"][0]["before"])

    def test_exact_repeats_are_noops_with_no_timestamp_or_property_updates(self):
        self.apply()
        before = copy.deepcopy(self.client.nodes)
        writes = len(self.client.writes)
        plan = self.plan()
        self.assertEqual(plan["actions"], [])
        self.assertEqual(len(plan["already_applied"]), 2)
        result = self.apply(plan)
        self.assertTrue(result["verified"])
        self.assertEqual(result["already_applied"], 2)
        self.assertEqual((result["updated_artists"], result["created_institutions"]), (0, 0))
        self.assertEqual(len(self.client.writes), writes)
        self.assertEqual(self.client.nodes, before)

    def test_missing_artist_never_creates_a_stub_or_merges_same_name(self):
        self.client.nodes = [item for item in self.client.nodes if item["properties"]["uid"] != B.ARTIST_UID]
        self.client.nodes.append(node("Artist", "same-name-different-qid", name="Whanki Kim",
                                      aliases=["Kim Whanki"], external_ids=["wikidata:Q999"], birth_year=1913))
        plan = self.plan()
        self.assertIn("missing_artist", [item["kind"] for item in plan["conflicts"]])
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.assertEqual(self.client.writes, [])

    def test_wrong_or_missing_artist_metadata_blocks_both_actions(self):
        base = copy.deepcopy(self.client.nodes)
        for changes in ({"name": "Kim Whanki"}, {"name": None}, {"birth_year": 1914}, {"birth_year": "1913"},
                        {"birth_year": None}, {"aliases": []}, {"aliases": "Kim Whanki"}, {"aliases": None},
                        {"external_ids": []}, {"external_ids": ["wikidata:Q999"]}, {"external_ids": None},
                        {"external_ids": ["wikidata:Q10855929", "wikidata:Q999"]}):
            with self.subTest(changes=changes):
                self.client.nodes = copy.deepcopy(base)
                self.client.nodes[0]["properties"].update(changes)
                plan = self.plan()
                self.assertIn("artist_metadata", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.writes, [])

    def test_additional_nonconflicting_ids_aliases_and_properties_are_preserved(self):
        artist = self.client.nodes[0]["properties"]
        artist["external_ids"].append("ulan:123")
        artist["aliases"].append("Whan-Ki Kim")
        artist["new_future_property"] = "retain exactly"
        before = copy.deepcopy(artist)
        self.apply()
        self.assertEqual(artist, dict(before, artist_key="kim whanki"))

    def test_non_null_contrary_keys_are_never_rewritten(self):
        for key in ("", "김환기", "kim whan-ki", "KIM WHANKI", 0, False):
            with self.subTest(key=key):
                self.client.nodes[0]["properties"]["artist_key"] = key
                plan = self.plan()
                self.assertIn("non_null_artist_key", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
        self.assertEqual(self.client.writes, [])

    def test_competing_and_duplicate_artist_key_owners_block_apply(self):
        for already_set in (False, True):
            with self.subTest(already_set=already_set):
                client = FakeClient(self.latest, self.nodes)
                if already_set:
                    client.nodes[0]["properties"]["artist_key"] = B.ARTIST_KEY
                client.nodes.append(node("Artist", "competing-key-owner", name="Not the verified artist", artist_key=B.ARTIST_KEY))
                self.client = client
                plan = self.plan()
                self.assertIn("artist_key_ownership", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(client.writes, [])

    def test_artist_uid_collisions_in_any_class_and_duplicate_uids_block_apply(self):
        for extra in (node("Institution", B.ARTIST_UID, name="Wrong class"), copy.deepcopy(self.nodes[0])):
            with self.subTest(extra=extra):
                self.client = FakeClient(self.latest, [*self.nodes, extra])
                plan = self.plan()
                self.assertIn("uid_collision", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.writes, [])

    def test_house_ownership_and_uid_collisions_never_relabel_an_existing_house(self):
        uid = B.house_uid(B.HOUSE_PROPERTIES["house_code"])
        cases = [node("Institution", "other-ny-owner", **B.HOUSE_PROPERTIES),
                 node("Institution", uid, name="Sotheby's London", house_code="Sotheby's London"),
                 node("Artist", uid, name="Wrong class")]
        for extra in cases:
            with self.subTest(extra=extra):
                self.client = FakeClient(self.latest, [*self.nodes, extra])
                before = copy.deepcopy(self.client.nodes)
                plan = self.plan()
                self.assertTrue(plan["conflicts"])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.nodes, before)
                self.assertEqual(self.client.writes, [])
        self.client = FakeClient(self.latest, [*self.nodes, node("Institution", uid, **B.HOUSE_PROPERTIES),
                                              node("Institution", "duplicate-house", **B.HOUSE_PROPERTIES)])
        plan = self.plan()
        self.assertIn("house_ownership", [item["kind"] for item in plan["conflicts"]])
        self.assertTrue(plan["registry_links"]["ambiguous"])

    def test_existing_house_must_match_every_authorized_property(self):
        uid = B.house_uid(B.HOUSE_PROPERTIES["house_code"])
        for field in B.HOUSE_PROPERTIES:
            with self.subTest(field=field):
                properties = dict(B.HOUSE_PROPERTIES)
                properties.pop(field)
                self.client = FakeClient(self.latest, [*self.nodes, node("Institution", uid, **properties)])
                plan = self.plan()
                self.assertIn("institution_uid_collision", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.writes, [])

    def test_protected_korean_and_london_nodes_are_checked_without_relabelling(self):
        for uid, field, value in ((B.PROTECTED_ARTIST["uid"], "artist_key", "kim whanki"),
                                  (B.PROTECTED_HOUSE["uid"], "house_code", "Sotheby's New York")):
            with self.subTest(uid=uid):
                self.client = FakeClient(self.latest, self.nodes)
                self.client.find(uid=uid)[0]["properties"][field] = value
                plan = self.plan()
                self.assertIn("protected_node_conflict", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.writes, [])

    def test_missing_protected_nodes_are_not_silently_accepted(self):
        for uid in (B.PROTECTED_ARTIST["uid"], B.PROTECTED_HOUSE["uid"]):
            with self.subTest(uid=uid):
                self.client = FakeClient(self.latest, [item for item in self.nodes if item["properties"]["uid"] != uid])
                plan = self.plan()
                self.assertIn("protected_node_conflict", [item["kind"] for item in plan["conflicts"]])
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(self.client.writes, [])

    def test_preview_is_read_only_even_when_it_reports_known_missing_links(self):
        before = copy.deepcopy(self.client.nodes)
        code, load, spec = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual(self.client.nodes, before)
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.client.init_count, 1)
        self.assertEqual(load.call_args.args[1], B.IMPORTER.parent.parent / "osmcp.py")
        spec.loader.exec_module.assert_called_once_with(self.client)
        report = json.loads(self.latest.read_text(encoding="utf-8"))
        self.assertEqual(report["phase"], "preview")
        self.assertFalse(report["applied"])
        self.assertEqual(len(report["plan"]["actions"]), 2)
        self.assertEqual(report["config"], self.config)
        self.assertEqual(report["registry_records"], sorted(self.records, key=lambda item: item["record_id"]))

    def test_apply_preserves_preview_before_after_and_unarchived_receipts(self):
        self.latest.parent.mkdir(parents=True)
        original = b'{"unarchived_previous_report": true}\n'
        self.latest.write_bytes(original)
        self.cli()
        preview = json.loads(self.latest.read_text(encoding="utf-8"))
        preview_path = Path(preview["receipt"])
        preview_bytes = preview_path.read_bytes()
        unarchived = Path(preview["superseded_report_receipt"])
        self.assertEqual(unarchived.read_bytes(), original)
        self.assertEqual(self.cli("--apply")[0], 0)
        applied = json.loads(self.latest.read_text(encoding="utf-8"))
        applied_path = Path(applied["receipt"])
        applied_bytes = applied_path.read_bytes()
        before_path = Path(applied["before_apply_receipt"])
        before = json.loads(before_path.read_text(encoding="utf-8"))
        self.assertEqual(before["phase"], "before_apply")
        self.assertEqual(before["plan"]["actions"][0]["before"], {field: self.nodes[0]["properties"].get(field)
                                                                 for field in B.ARTIST_FIELDS})
        self.assertEqual(before["plan"]["before"]["sothebys-new-york-house"]["protected"]["nodes"][0]["properties"],
                         {"uid": B.PROTECTED_HOUSE["uid"], "house_code": "Sotheby's London"})
        self.assertTrue(applied["apply_result"]["verified"])
        self.assertTrue(applied["applied"])
        self.assertEqual(self.cli("--apply")[0], 0)
        repeated = json.loads(self.latest.read_text(encoding="utf-8"))
        self.assertEqual(repeated["apply_result"]["updated_artists"], 0)
        self.assertEqual(repeated["apply_result"]["created_institutions"], 0)
        self.assertEqual(preview_path.read_bytes(), preview_bytes)
        self.assertEqual(applied_path.read_bytes(), applied_bytes)
        self.assertEqual(unarchived.read_bytes(), original)
        for path, data in self.client.before_receipts.items():
            self.assertEqual(path.read_bytes(), data)

    def test_unknown_future_and_hong_kong_links_remain_unresolved_and_fail_apply_cli(self):
        self.records.append(self.record("future-hk", "future unverified artist", "Sotheby's Hong Kong"))
        self.write_registry()
        before = copy.deepcopy(self.client.nodes)
        self.assertEqual(self.cli("--apply")[0], 1)
        report = json.loads(self.latest.read_text(encoding="utf-8"))
        self.assertTrue(report["applied"])
        unresolved = {(item["property"], item["value"]) for item in report["registry_links"]["unresolved"]}
        self.assertEqual(unresolved, {("artist_key", "future unverified artist"), ("house_code", "Sotheby's Hong Kong")})
        self.assertEqual(len(self.client.nodes), len(before) + 1)
        self.assertEqual(len(self.client.find("Artist")), sum("Artist" in item["labels"] for item in before))
        self.assertFalse(self.client.find("Institution", house_code="Sotheby's Hong Kong"))
        self.assertFalse(self.client.find("Artist", artist_key="future unverified artist"))

    def test_duplicate_unrelated_registry_bindings_are_reported_not_repaired(self):
        self.client.nodes.append(node("Artist", "other-basquiat", name="A different record", artist_key="jean-michel basquiat"))
        self.client.nodes.append(node("Institution", "other-christies", house_code="Christie's"))
        self.assertEqual(self.cli("--apply")[0], 1)
        report = json.loads(self.latest.read_text(encoding="utf-8"))
        values = {item["value"] for item in report["registry_links"]["ambiguous"]}
        self.assertEqual(values, {"jean-michel basquiat", "Christie's"})
        self.assertEqual(len(self.client.writes), 2)
        self.assertEqual(len(self.client.find("Artist", artist_key="jeanmichel basquiat")), 1)

    def test_stale_receipts_and_preflight_drift_prevent_all_writes(self):
        plan = self.plan()
        path = self.before_receipt(plan)
        self.client.nodes[0]["properties"]["aliases"].append("changed after preview")
        with self.assertRaises(B.BindingApplyError) as caught:
            B.apply_plan(self.client, plan, self.config, self.records, path)
        self.assertIn("preconditions changed", str(caught.exception))
        self.assertEqual(caught.exception.result["attempts"], [])
        self.assertEqual(self.client.writes, [])
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["phase"] = "preview"
        path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaises(ValueError):
            B.apply_plan(self.client, plan, self.config, self.records, path)
        self.assertEqual(self.client.writes, [])

    def test_guarded_update_detects_preimage_drift_and_competing_owner_at_write_time(self):
        for change in ("metadata", "owner"):
            with self.subTest(change=change):
                self.client = FakeClient(self.latest, self.nodes)
                def drift(client):
                    if change == "metadata":
                        client.find("Artist", uid=B.ARTIST_UID)[0]["properties"]["aliases"].append("concurrent alias")
                    else:
                        client.nodes.append(node("Artist", "concurrent-owner", artist_key=B.ARTIST_KEY))
                self.client.before_update = drift
                with self.assertRaises(B.BindingApplyError) as caught:
                    self.apply()
                self.assertIn("exactly one" if change == "metadata" else "post-state conflict", str(caught.exception))
                actual_key = self.client.find("Artist", uid=B.ARTIST_UID)[0]["properties"]["artist_key"]
                self.assertEqual(actual_key, None if change == "metadata" else B.ARTIST_KEY)
                self.assertEqual(len(self.client.writes), 1)
                self.assertFalse(self.client.find("Institution", house_code="Sotheby's New York"))

    def test_zero_duplicate_missing_and_malformed_update_results_fail_closed(self):
        for returned in (0, 2, True, "1"):
            with self.subTest(returned=returned):
                self.client = FakeClient(self.latest, self.nodes)
                self.client.update_count = returned
                self.assertEqual(self.cli("--apply")[0], 2)
                report = json.loads(self.latest.read_text(encoding="utf-8"))
                self.assertEqual(report["phase"], "failed")
                self.assertFalse(report["applied"])
                self.assertTrue(report["may_have_written"])
                self.assertIn("post_state", report["apply_result"])
                self.assertEqual(report["apply_result"]["created_institutions"], 0)
                self.assertFalse(self.client.find("Institution", house_code="Sotheby's New York"))

    def test_missing_or_duplicate_update_rows_preserve_actual_failure_response(self):
        for rows in ([], [{}], [{"updated": 1}, {"updated": 1}]):
            with self.subTest(rows=rows):
                self.client = FakeClient(self.latest, self.nodes)
                original = self.client.call
                def response(tool, **args):
                    actual = original(tool, **args)
                    return json.dumps(rows) if args.get("query") == B.ARTIST_UPDATE else actual
                with patch.object(self.client, "call", side_effect=response):
                    self.assertEqual(self.cli("--apply")[0], 2)
                report = json.loads(self.latest.read_text(encoding="utf-8"))
                self.assertEqual(json.loads(report["apply_result"]["attempts"][0]["raw_response"]), rows)
                self.assertFalse(report["apply_result"]["verified"])

    def test_successful_update_count_without_actual_post_state_is_not_success(self):
        self.client.update_count = 1
        self.client.update_enabled = False
        with self.assertRaises(B.BindingApplyError) as caught:
            self.apply()
        self.assertIn("final state was not observed", str(caught.exception))
        self.assertEqual(caught.exception.result["updated_artists"], 0)
        self.assertEqual(len(self.client.writes), 1)

    def test_entity_create_status_only_is_valid_only_after_unique_post_read(self):
        self.client.create_response = {"status": "ok"}
        result = self.apply()
        self.assertEqual(result["created_institutions"], 1)
        self.assertTrue(result["verified"])
        self.client = FakeClient(self.latest, self.nodes)
        self.client.create_response = {"status": "ok"}
        self.client.create_enabled = False
        with self.assertRaises(B.BindingApplyError) as caught:
            self.apply()
        self.assertIn("final state was not observed", str(caught.exception))
        self.assertEqual(caught.exception.result["created_institutions"], 0)

    def test_explicit_create_error_wrong_entity_and_wrong_post_properties_fail(self):
        for response in ({"error": "tool refused creation"}, {"status": "failed"},
                         {"status": "ok", "entity": {"uid": "wrong-uid"}}):
            with self.subTest(response=response):
                self.client = FakeClient(self.latest, self.nodes)
                self.client.create_response = response
                self.assertEqual(self.cli("--apply")[0], 2)
                report = json.loads(self.latest.read_text(encoding="utf-8"))
                self.assertFalse(report["apply_result"]["verified"])
                self.assertEqual(report["apply_result"]["created_institutions"], 0)
                self.assertIn("before_apply_receipt", report)
        self.client = FakeClient(self.latest, self.nodes)
        self.client.after_create = lambda client: client.find("Institution", house_code="Sotheby's New York")[0]["properties"].update(country="GB")
        with self.assertRaises(B.BindingApplyError):
            self.apply()

    def test_property_preservation_and_protected_node_post_validation(self):
        for damage in ("artist", "london", "korean"):
            with self.subTest(damage=damage):
                self.client = FakeClient(self.latest, self.nodes)
                def corrupt(client):
                    uid = {"artist": B.ARTIST_UID, "london": B.PROTECTED_HOUSE["uid"],
                           "korean": B.PROTECTED_ARTIST["uid"]}[damage]
                    field, value = {"artist": ("birth_year", 1914), "london": ("house_code", "Sotheby's New York"),
                                    "korean": ("artist_key", "kim whanki")}[damage]
                    client.find(uid=uid)[0]["properties"][field] = value
                self.client.after_update = corrupt
                with self.assertRaises(B.BindingApplyError) as caught:
                    self.apply()
                self.assertFalse(caught.exception.result["verified"])
                self.assertEqual(len(self.client.writes), 1)

    def test_immediate_house_collision_recheck_stops_the_second_write(self):
        def concurrent_house(client):
            client.nodes.append(node("Institution", "concurrent-ny", **B.HOUSE_PROPERTIES))
        self.client.after_update = concurrent_house
        with self.assertRaises(B.BindingApplyError):
            self.apply()
        self.assertEqual(len(self.client.writes), 1)
        self.assertEqual(self.client.writes[0][0], "neo4j_cypher")

    def test_truncated_error_and_inconsistent_read_counts_never_write(self):
        original = self.client.call
        cases = ['[{"count": 1', '{"error": "read failed"}', '[{"count": true}]',
                 '[{"count": 1}, {"count": 1}]', '[{"count": NaN}]', '[{"count": 1e309}]']
        for raw in cases:
            with self.subTest(raw=raw), patch.object(self.client, "call", return_value=raw):
                self.assertEqual(self.cli("--apply")[0], 2)
                self.assertEqual(self.client.writes, [])
        def inconsistent(tool, **args):
            if "RETURN n.uid AS uid" in args.get("query", ""):
                return "[]"
            return original(tool, **args)
        with patch.object(self.client, "call", side_effect=inconsistent):
            self.assertEqual(self.cli("--apply")[0], 2)
        self.assertEqual(self.client.writes, [])

    def test_config_cannot_expand_write_scope_or_change_the_verified_identity(self):
        variants = []
        for change in ("key", "uid", "qid", "house", "protected", "extra", "duplicate", "version"):
            data = copy.deepcopy(self.config)
            if change == "key":
                data["records"][0]["artist_key"] = "another artist"
            elif change == "uid":
                data["records"][0]["uid"] = B.PROTECTED_ARTIST["uid"]
            elif change == "qid":
                data["records"][0]["expected"]["external_ids_contains"] = ["wikidata:Q999"]
            elif change == "house":
                data["records"][1]["properties"]["house_code"] = "Sotheby's Hong Kong"
            elif change == "protected":
                data["records"][1]["protected"]["uid"] = "some-other-house"
            elif change == "extra":
                data["records"].append(copy.deepcopy(data["records"][0]))
            elif change == "duplicate":
                data["records"][1] = copy.deepcopy(data["records"][0])
            else:
                data["version"] = True
            variants.append(data)
        for data in variants:
            with self.subTest(data=data):
                self.config_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                code, load, _ = self.cli("--apply")
                self.assertEqual(code, 2)
                load.assert_not_called()
                self.assertEqual(self.client.writes, [])

    def test_reports_cannot_escape_the_project_or_replace_inputs(self):
        outside = self.root.parent / "not-an-authorized-bindings-report.json"
        with (patch.object(B.importlib.util, "spec_from_file_location") as load,
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(B.main(["--report", str(outside)]), 2)
        load.assert_not_called()
        self.assertFalse(outside.exists())
        self.assertEqual(self.client.writes, [])

        shared = self.latest.parent / "input.json"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text(json.dumps(self.config), encoding="utf-8")
        original = shared.read_bytes()
        for option in ("--registry", "--config"):
            with (patch.object(B.importlib.util, "spec_from_file_location") as load,
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(B.main([option, str(shared), "--report", str(shared)]), 2)
            load.assert_not_called()
            self.assertEqual(shared.read_bytes(), original)

    def test_replaceable_report_cannot_overwrite_an_immutable_receipt(self):
        path = self.before_receipt(self.plan())
        original = path.read_bytes()
        with (patch.object(B.importlib.util, "spec_from_file_location") as load,
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(B.main(["--report", str(path)]), 2)
        load.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.client.writes, [])

    def test_symlinked_audit_directory_cannot_write_artifacts_outside_project(self):
        with tempfile.TemporaryDirectory() as folder:
            self.latest.parent.parent.mkdir(parents=True)
            self.latest.parent.symlink_to(Path(folder), target_is_directory=True)
            with (patch.object(B.importlib.util, "spec_from_file_location") as load,
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(B.main(["--report", str(self.latest)]), 2)
            load.assert_not_called()
            self.assertFalse((Path(folder) / self.latest.name).exists())
            self.assertEqual(self.client.writes, [])


if __name__ == "__main__":
    unittest.main()
