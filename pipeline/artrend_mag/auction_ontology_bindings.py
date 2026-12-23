"""Preview two verified ontology metadata bindings; graph writes require --apply.

Registry coverage is checked by exact Artist.artist_key / Institution.house_code,
which are the installed OF_ARTIST / OFFERED_AT join keys. No names are resolved,
no Artists are created, and auction facts and relationship schemas are untouched.
Exit 1 reports conflicts or unresolved/ambiguous links; exit 2 reports execution failure.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

from . import auction_records
from .auction_ontology_import import IMPORTER, persist_report
from .config import WORK_ROOT, iso_now

ROOT = WORK_ROOT
CONFIG = ROOT / "editorial/auction_ontology_bindings.json"
REPORT = ROOT / "work/audit/verified_auction_ontology_bindings.json"
ARTIST_UID = "ar_artist_q10855929"
ARTIST_KEY = "kim whanki"
ARTIST_EXPECTED = dict(name="Whanki Kim", aliases_contains=["Kim Whanki"],
                       external_ids_contains=["wikidata:Q10855929"], birth_year=1913, artist_key=None)
HOUSE_PROPERTIES = dict(name="Sotheby's New York", kind="auction_house", country="US", region="Americas",
                        house_code="Sotheby's New York", url="https://www.sothebys.com/en/")
PROTECTED_ARTIST = dict(uid="ar_artist_2453201063d8", artist_key="김환기")
PROTECTED_HOUSE = dict(uid="ar_inst_house_1271b8e45da6", house_code="Sotheby's London")
ARTIST_FIELDS = ("uid", "name", "aliases", "external_ids", "birth_year", "artist_key")
HOUSE_FIELDS = ("uid", "name", "kind", "country", "region", "house_code", "url")

# Target identity is compared atomically. Cross-node key ownership is checked
# before and after each write; concurrent external changes remain explicit errors.
ARTIST_UPDATE = """MATCH (a:Artist {uid: $uid})
WHERE a.artist_key IS NULL AND a.name = $name AND a.birth_year = $birth_year
  AND a.aliases = $aliases AND a.external_ids = $external_ids
SET a.artist_key = $artist_key
RETURN count(a) AS updated"""


def house_uid(house):
    return "ar_inst_house_" + hashlib.sha1(house.encode("utf-8")).hexdigest()[:12]


def load_config(path=CONFIG):
    """The fixture/config option cannot authorize additional identities or writes."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    json.dumps(data, allow_nan=False)
    if (not isinstance(data, dict) or set(data) != {"version", "records"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["records"], list) or len(data["records"]) != 2):
        raise ValueError("Binding config must contain the two authorized version-1 records")
    authorized = {
        "kim-whanki-artist-key": dict(record_id="kim-whanki-artist-key", action="fill_artist_key",
                                     uid=ARTIST_UID, expected=ARTIST_EXPECTED, artist_key=ARTIST_KEY,
                                     protected=PROTECTED_ARTIST),
        "sothebys-new-york-house": dict(record_id="sothebys-new-york-house", action="create_institution",
                                       properties=HOUSE_PROPERTIES, protected=PROTECTED_HOUSE),
    }
    seen = set()
    for record in data["records"]:
        if not isinstance(record, dict):
            raise ValueError("Invalid binding record")
        record_id = record.get("record_id")
        if record_id not in authorized or record_id in seen:
            raise ValueError("Only the two distinct verified bindings are authorized")
        core = {key: value for key, value in record.items() if key != "evidence"}
        if core != authorized[record_id]:
            raise ValueError(f"{record_id}: binding facts differ from the authorized scope")
        evidence = record.get("evidence")
        if not isinstance(evidence, list) or not evidence or not all(isinstance(e, dict) and e for e in evidence):
            raise ValueError(f"{record_id}: evidence is required")
        seen.add(record_id)
    return data


def _decoded(raw, tool):
    def invalid_constant(value):
        raise ValueError(f"Non-finite JSON constant: {value}")

    try:
        value = json.loads(raw, parse_constant=invalid_constant)
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid or truncated {tool} JSON; no result may be assumed") from exc
    if isinstance(value, dict) and "error" in value:
        raise RuntimeError(f"{tool}: {value['error']}")
    return value


def _query(client, query, params, audit=None):
    # Both installed tool parameters are strings, not native RPC objects.
    raw = client.call("neo4j_cypher", query=query, params=json.dumps(params, ensure_ascii=False, allow_nan=False))
    if audit is not None:
        audit["raw_response"] = raw
    rows = _decoded(raw, "neo4j_cypher")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("neo4j_cypher must return a complete row list")
    return rows


def _count(rows, key="count"):
    if (len(rows) != 1 or set(rows[0]) != {key} or type(rows[0][key]) is not int or rows[0][key] < 0):
        raise ValueError(f"Expected exactly one nonnegative integer {key} result")
    return rows[0][key]


def _snapshot(client, class_name, uid, protected=False):
    if class_name not in ("Artist", "Institution"):
        raise ValueError("Unsupported binding class")
    fields = ARTIST_FIELDS if class_name == "Artist" else HOUSE_FIELDS
    if protected:
        fields = ("uid", "artist_key" if class_name == "Artist" else "house_code")
    count = _count(_query(client, "MATCH (n) WHERE n.uid = $uid RETURN count(n) AS count", dict(uid=uid)))
    # The installed tool truncates responses at 3000 characters. Unchanged attrs,
    # content and other unrelated properties are neither fetched nor sent back.
    projection = ", ".join(f"n.{field} AS {field}" for field in fields)
    rows = _query(client, f"MATCH (n:{class_name}) WHERE n.uid = $uid "
                  "RETURN labels(n) AS labels, " + projection, dict(uid=uid))
    nodes = []
    for row in rows:
        if (set(row) != {"labels", *fields} or not isinstance(row["labels"], list)
                or not all(isinstance(label, str) for label in row["labels"])
                or class_name not in row["labels"] or row["uid"] != uid):
            raise ValueError(f"Invalid {class_name} binding preimage for {uid}")
        nodes.append(dict(labels=sorted(row["labels"]), properties={field: row[field] for field in fields}))
    nodes.sort(key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return dict(uid=uid, class_name=class_name, uid_count=count, nodes=nodes)


def _binding(client, class_name, field, value):
    if (class_name, field) not in (("Artist", "artist_key"), ("Institution", "house_code")):
        raise ValueError("Unsupported registry join")
    match = f"MATCH (n:{class_name}) WHERE n.{field} = $value "
    count = _count(_query(client, match + "RETURN count(n) AS count", dict(value=value)))
    rows = _query(client, match + "RETURN n.uid AS uid ORDER BY n.uid LIMIT 10", dict(value=value)) if count else []
    if len(rows) != min(count, 10) or any(set(row) != {"uid"} for row in rows):
        raise ValueError(f"Inconsistent {class_name}.{field} owner count for {value!r}")
    owners = [row["uid"] for row in rows]
    status = "ambiguous" if count > 1 else "unresolved"
    if count == 1 and isinstance(owners[0], str) and owners[0]:
        status = "unique"
    return dict(class_name=class_name, property=field, value=value, count=count, owner_uids=owners, status=status)


def audit_registry(client, records, cache=None):
    """Audit all exact registry keys, including future additions; never infer aliases."""
    cache = {} if cache is None else cache
    links = []
    for class_name, field, source in (("Artist", "artist_key", "artist_key"),
                                      ("Institution", "house_code", "house")):
        for value in sorted({record[source] for record in records}):
            key = (class_name, field, value)
            if key not in cache:
                cache[key] = _binding(client, class_name, field, value)
            links.append(dict(cache[key], record_ids=sorted(record["record_id"] for record in records
                                                            if record[source] == value)))
    return dict(links=links, unresolved=[link for link in links if link["status"] == "unresolved"],
                ambiguous=[link for link in links if link["status"] == "ambiguous"],
                unique_count=sum(link["status"] == "unique" for link in links))


def _artist_metadata(properties):
    errors = []
    for field in ("name", "birth_year"):
        if properties.get(field) != ARTIST_EXPECTED[field] or type(properties.get(field)) is not type(ARTIST_EXPECTED[field]):
            errors.append(field)
    for field in ("aliases", "external_ids"):
        values = properties.get(field)
        required = ARTIST_EXPECTED[field + "_contains"]
        if (not isinstance(values, list) or not all(isinstance(value, str) for value in values)
                or not all(value in values for value in required)):
            errors.append(field)
    ids = properties.get("external_ids")
    if isinstance(ids, list) and any(isinstance(value, str) and value.startswith("wikidata:")
                                     and value != "wikidata:Q10855929" for value in ids):
        errors.append("conflicting Wikidata ID")
    return errors


def build_plan(client, config, records):
    actions, unchanged, conflicts = [], [], []
    before, cache = {}, {}

    def conflict(record_id, kind, detail):
        conflicts.append(dict(record_id=record_id, kind=kind, detail=detail))

    def binding(class_name, field, value):
        key = (class_name, field, value)
        cache[key] = _binding(client, class_name, field, value)
        return cache[key]

    for record in sorted(config["records"], key=lambda item: item["record_id"]):
        record_id = record["record_id"]
        artist = record["action"] == "fill_artist_key"
        class_name = "Artist" if artist else "Institution"
        uid = ARTIST_UID if artist else house_uid(HOUSE_PROPERTIES["house_code"])
        snapshot = _snapshot(client, class_name, uid)
        protected = record["protected"]
        protection = _snapshot(client, class_name, protected["uid"], protected=True)
        before[record_id] = dict(target=snapshot, protected=protection)
        protected_field = "artist_key" if artist else "house_code"
        if (protection["uid_count"] != 1 or len(protection["nodes"]) != 1
                or any(node["properties"].get(protected_field) != protected[protected_field]
                       for node in protection["nodes"])):
            conflict(record_id, "protected_node_conflict", "Protected UID or join key differs; it cannot be relabelled")
        owner = binding(class_name, protected_field, ARTIST_KEY if artist else HOUSE_PROPERTIES["house_code"])
        if snapshot["uid_count"] != len(snapshot["nodes"]) or len(snapshot["nodes"]) > 1:
            conflict(record_id, "uid_collision", f"UID is not owned by exactly one {class_name} or is duplicated")
            continue
        properties = snapshot["nodes"][0]["properties"] if snapshot["nodes"] else None
        item = dict(record_id=record_id, action=record["action"], class_name=class_name, uid=uid,
                    before=copy.deepcopy(properties))
        if artist:
            if properties is None:
                conflict(record_id, "missing_artist", "The verified Artist must exist; creating an Artist is forbidden")
                continue
            metadata_errors = _artist_metadata(properties)
            if metadata_errors:
                conflict(record_id, "artist_metadata", "Exact metadata failed: " + ", ".join(metadata_errors))
                continue
            key = properties.get("artist_key")
            if key is not None and key != ARTIST_KEY:
                conflict(record_id, "non_null_artist_key", "A non-null contrary artist_key may not be replaced")
            elif key == ARTIST_KEY and owner["count"] == 1 and owner["owner_uids"] == [uid]:
                unchanged.append(item)
            elif key is None and owner["count"] == 0:
                actions.append(dict(item, changes=dict(artist_key=ARTIST_KEY)))
            else:
                conflict(record_id, "artist_key_ownership", "The exact artist_key has competing or inconsistent ownership")
        else:
            expected = dict(HOUSE_PROPERTIES, uid=uid)
            if properties is not None and any(properties.get(field) != value for field, value in expected.items()):
                conflict(record_id, "institution_uid_collision", "Existing UID has contrary properties; no relabelling is authorized")
            elif properties is not None and owner["count"] == 1 and owner["owner_uids"] == [uid]:
                unchanged.append(item)
            elif properties is None and owner["count"] == 0:
                actions.append(dict(item, properties=expected))
            else:
                conflict(record_id, "house_ownership", "The exact house_code has competing or inconsistent ownership")
    return dict(before=before, actions=actions, already_applied=unchanged, conflicts=conflicts,
                registry_links=audit_registry(client, records, cache))


def _create_institution(client, properties, audit):
    """Installed entity_create uses JSON strings for properties and match_keys, and has no count field."""
    raw = client.call("entity_create", class_name="Institution",
                      properties=json.dumps(properties, ensure_ascii=False, allow_nan=False),
                      match_keys=json.dumps(["uid"]))
    audit["raw_response"] = raw
    response = _decoded(raw, "entity_create")
    if not isinstance(response, dict) or response.get("status") != "ok":
        raise ValueError("entity_create did not return an explicit successful result")
    entity = response.get("entity")
    if entity is not None and (not isinstance(entity, dict)
                               or any(entity.get(key) != value for key, value in properties.items())):
        raise ValueError("entity_create returned a different Institution")
    # {status: ok} is valid on this API. The mandatory post-read, not the wording,
    # establishes that exactly one intended Institution actually exists.
    return response


def _validate_receipt(plan, config, records, before_receipt):
    path = Path(before_receipt)
    (ROOT / "work/audit").resolve().relative_to(ROOT.resolve())
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (path.parent.resolve() != (ROOT / "work/audit").resolve() or saved.get("receipt") != str(path)
            or saved.get("plan") != plan or saved.get("config") != config
            or saved.get("registry_records") != records or saved.get("mode") != "apply"
            or saved.get("phase") != "before_apply" or saved.get("applied") is not False):
        raise ValueError("An immutable project before-apply receipt of this exact plan and inputs is required")


def _preserved(plan, after):
    for record_id, snapshots in plan["before"].items():
        actual = after["before"][record_id]
        if actual["protected"] != snapshots["protected"]:
            raise RuntimeError(f"{record_id}: protected node changed")
        target = copy.deepcopy(snapshots["target"])
        if target["class_name"] == "Artist":
            target["nodes"][0]["properties"]["artist_key"] = ARTIST_KEY
        if target["nodes"] and actual["target"] != target:
            raise RuntimeError(f"{record_id}: existing properties or UID ownership changed unexpectedly")


class BindingApplyError(RuntimeError):
    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


def apply_plan(client, plan, config, records, before_receipt):
    """Recheck every precondition before the first write; validate counts and actual final state."""
    _validate_receipt(plan, config, records, before_receipt)
    if plan["conflicts"]:
        raise ValueError("Conflicting bindings may not be applied")
    result = dict(updated_artists=0, created_institutions=0, already_applied=len(plan["already_applied"]),
                  attempts=[], verified=False)
    try:
        if build_plan(client, config, records) != plan:
            raise ValueError("Binding preconditions changed since the before-apply receipt; no writes authorized")
        for item in plan["actions"]:
            attempt = dict(record_id=item["record_id"], action=item["action"], uid=item["uid"], verified=False)
            result["attempts"].append(attempt)
            if item["action"] == "fill_artist_key":
                params = dict(uid=ARTIST_UID, name=ARTIST_EXPECTED["name"], birth_year=1913,
                              artist_key=ARTIST_KEY, aliases=item["before"]["aliases"],
                              external_ids=item["before"]["external_ids"])
                attempt["response"] = _query(client, ARTIST_UPDATE, params, audit=attempt)
                if _count(attempt["response"], "updated") != 1:
                    raise RuntimeError("Guarded Artist update did not return exactly one updated row")
            else:
                # entity_create is a UID-only MERGE API, not a guarded CREATE API.
                # Repeat collision checks immediately before invoking it; never use names as keys.
                current = _snapshot(client, "Institution", item["uid"])
                owner = _binding(client, "Institution", "house_code", HOUSE_PROPERTIES["house_code"])
                if current["uid_count"] or current["nodes"] or owner["count"]:
                    raise ValueError("Institution UID/house collision appeared before creation")
                attempt["response"] = _create_institution(client, item["properties"], audit=attempt)
            post = build_plan(client, config, records)
            attempt["post_state"] = post
            if any(conflict["record_id"] == item["record_id"] for conflict in post["conflicts"]):
                raise RuntimeError(f"{item['record_id']}: post-state conflict")
            if not any(done["record_id"] == item["record_id"] for done in post["already_applied"]):
                raise RuntimeError(f"{item['record_id']}: intended final state was not observed")
            _preserved(plan, post)
            attempt["verified"] = True
            result["updated_artists" if item["action"] == "fill_artist_key" else "created_institutions"] += 1
        after = build_plan(client, config, records)
        result["post_state"] = after
        if after["actions"] or after["conflicts"] or len(after["already_applied"]) != len(config["records"]):
            raise RuntimeError("Not every authorized binding reached its exact final state")
        _preserved(plan, after)
        result["registry_links"] = after["registry_links"]
        result["verified"] = True
        return result
    except Exception as exc:
        result["error"] = str(exc)
        try:
            result["post_state"] = build_plan(client, config, records)
        except Exception as post_error:
            result["post_state_error"] = str(post_error)
        raise BindingApplyError(str(exc), result) from exc


def _report_path(path):
    path = Path(path).resolve()
    try:
        audit_root = (ROOT / "work/audit").resolve()
        audit_root.relative_to(ROOT.resolve())
        path.relative_to(audit_root)
    except ValueError as exc:
        raise ValueError("Binding reports must stay in the project's work/audit directory") from exc
    if path.suffix != ".json":
        raise ValueError("Binding report must be a JSON file")
    if path.is_file():
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            previous = None
        reference = previous.get("receipt") if isinstance(previous, dict) else None
        if isinstance(reference, str) and Path(reference).resolve() == path:
            raise ValueError("An immutable receipt may not be used as the replaceable report path")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--registry", type=Path, default=auction_records.REGISTRY_PATH)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    report = dict(mode="apply" if args.apply else "preview", applied=False, checked_at=iso_now(),
                  phase="before_apply" if args.apply else "preview", registry=str(args.registry.resolve()),
                  config_path=str(args.config.resolve()), scope="two verified ontology metadata bindings only",
                  coverage_note="Unique exact join keys are checked; no name-only identity resolution is performed.")
    receipt = None
    report_path = None
    try:
        report_path = _report_path(args.report)
        if report_path in (args.registry.resolve(), args.config.resolve()):
            report_path = None
            raise ValueError("Report may not replace registry or config inputs")
        config = load_config(args.config)
        _, records = auction_records._load_registry(args.registry)
        report.update(config=config, registry_records=records)
        # Importing this project module never imports or initializes the installed client.
        spec = importlib.util.spec_from_file_location("installed_auction_bindings_osmcp", IMPORTER.parent.parent / "osmcp.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("Installed ontology MCP client is unavailable")
        client = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = client
        spec.loader.exec_module(client)
        client.init()
        plan = build_plan(client, config, records)
        report["plan"] = plan
        report["registry_links"] = plan["registry_links"]
        receipt = persist_report(report, report_path)
        if args.apply and not plan["conflicts"]:
            report["before_apply_receipt"] = str(receipt)
            result = apply_plan(client, plan, config, records, receipt)
            report.update(applied=True, phase="applied", applied_at=iso_now(), apply_result=result,
                          registry_links=result["registry_links"])
            receipt = persist_report(report, report_path)
        links = report["registry_links"]
        print(json.dumps(dict(mode=report["mode"], applied=report["applied"], actions=len(plan["actions"]),
                              already_applied=len(plan["already_applied"]), conflicts=len(plan["conflicts"]),
                              unresolved=len(links["unresolved"]), ambiguous=len(links["ambiguous"]),
                              report=str(report_path), receipt=str(receipt)), ensure_ascii=False))
        return 1 if plan["conflicts"] or links["unresolved"] or links["ambiguous"] else 0
    except Exception as exc:
        report.update(phase="failed", error=str(exc), error_type=type(exc).__name__)
        if isinstance(exc, BindingApplyError):
            report["apply_result"] = exc.result
        report["may_have_written"] = bool(report.get("apply_result", {}).get("attempts"))
        if report_path is not None:
            try:
                receipt = persist_report(report, report_path)
            except OSError as receipt_error:
                report["receipt_error"] = str(receipt_error)
        print(json.dumps(dict(error=report["error"], applied=report["applied"],
                              may_have_written=report.get("may_have_written", False),
                              before_apply_receipt=report.get("before_apply_receipt"),
                              receipt=str(receipt) if receipt else None,
                              receipt_error=report.get("receipt_error")), ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
