#!/usr/bin/env python3
"""Offline intake run-record validator and reconciliation comparator (Issue #82 slice).

Input: JSON files holding a list of run records (contracts/intake/run-record.schema.json,
docs/source-onboarding-and-intake.md section 4.5). Output: one deterministic verdict per
record. No cluster, no Iceberg query, no clock: every timestamp is data in the record.

Verdicts: matched | partial | pending | quarantined | mismatch_flagged | duplicate |
checksum_mismatch | snapshot_mismatch | missing | unverified (see PRECEDENCE; a record with
several findings gets the first verdict in that order and lists every reason).
Only a COMMITTED record whose reconciliation_status is COMMITTED, whose counts agree and
that carries verification evidence (both checksums, or the snapshot triple; 4.5.2 item 3)
is `matched`. A record that does not satisfy the contract (bad UUID, unknown source id,
illegal status/reconciliation_status pair, ...) is not judged: the run fails closed with
exit code 2. Exit 0 = all matched, 1 = at least one non-matched verdict, 2 = malformed.

Tolerance defaults to 0 (OD-INT-4 Option A, still a proposal pending owner confirmation).
It is a plain decimal percentage, at most MAX_TOLERANCE_PERCENT, forgives only
under-delivery (received < expected) and only for cdc flows; over-delivery stays
`duplicate`, batch/api/file stay at 0, checksums and snapshot counts are always exact.
When it changes a verdict the output lists the run in `tolerance_applied`.
"""

import argparse
import json
import re
import sys
from datetime import datetime
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES_DIR = Path("sources")
SCHEMA = Path("contracts/intake/run-record.schema.json")

STATUSES = ("PLANNED", "EXTRACTING", "INGESTING", "LANDED_BRONZE",
            "RECONCILING", "COMMITTED", "QUARANTINED", "FAILED")
RECONCILIATION_STATUSES = ("COMMITTED", "QUARANTINED", "MISMATCH_FLAGGED")
FLOW_TYPES = ("batch", "api", "cdc", "file")
# Runs that never reached Bronze (or aborted) are partial transfers (4.5.3).
PARTIAL_STATUSES = ("PLANNED", "EXTRACTING", "INGESTING", "FAILED")
# Landed but not yet reconciled: not a final outcome, so never `matched`.
PENDING_STATUSES = ("LANDED_BRONZE", "RECONCILING")
# Legal reconciliation_status per status (None = field must be absent). Anything else is
# malformed. COMMITTED must carry reconciliation_status COMMITTED; QUARANTINED must carry
# QUARANTINED or MISMATCH_FLAGGED; RECONCILING may already carry MISMATCH_FLAGGED.
LEGAL_RECONCILIATION = {
    "PLANNED": (None,), "EXTRACTING": (None,), "INGESTING": (None,), "FAILED": (None,),
    "LANDED_BRONZE": (None,),
    "RECONCILING": (None, "MISMATCH_FLAGGED"),
    "COMMITTED": ("COMMITTED",),
    "QUARANTINED": ("QUARANTINED", "MISMATCH_FLAGGED"),
}
MAX_TOLERANCE_PERCENT = Fraction(5)
TOLERANCE_FLOWS = ("cdc",)
REQUIRED = ("run_id", "source_id", "target_dataset", "flow_type", "status", "window_start",
            "window_end", "expected_count", "received_count", "recorded_at")
OPTIONAL = ("reconciliation_status", "source_checksum", "platform_checksum", "snapshot_id",
            "snapshot_added_records", "snapshot_total_records", "expected_total_records")
INT_FIELDS = ("expected_count", "received_count", "snapshot_added_records",
              "snapshot_total_records", "expected_total_records")
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.ASCII)
DECIMAL = re.compile(r"[0-9]+", re.ASCII)
PLAIN_PERCENT = re.compile(r"[0-9]+(?:\.[0-9]+)?", re.ASCII)
SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)
DATASET = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", re.ASCII)
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", re.ASCII)
PRECEDENCE = ("partial", "pending", "mismatch_flagged", "quarantined", "duplicate",
              "checksum_mismatch", "snapshot_mismatch", "missing", "unverified", "matched")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_timestamp(value, label):
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        raise ValueError(f"{label} must be a UTC timestamp YYYY-MM-DDTHH:MM:SS[.ffffff]Z")
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ" if "." in value else "%Y-%m-%dT%H:%M:%SZ"
    try:
        return datetime.strptime(value, fmt)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid timestamp: {value}") from exc


def source_ids(root):
    """Names of all source manifests under sources/ (the registered source ids)."""
    ids = set()
    for path in sorted((root / SOURCES_DIR).rglob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError(f"cannot read source manifest {path}: {exc}") from exc
        if isinstance(doc, dict) and doc.get("kind") == "SourceRegistration" \
                and isinstance(doc.get("name"), str) and doc["name"]:
            ids.add(doc["name"])
    if not ids:
        raise ValueError("no source manifests found; cannot validate source_id")
    return ids


def validate_record(record, index, known_sources):
    """Raise ValueError('record[i]: reason') unless the record meets the contract."""
    def fail(message):
        raise ValueError(f"record[{index}]: {message}")

    if not isinstance(record, dict):
        fail("must be an object")
    for key in REQUIRED:
        if key not in record:
            fail(f"missing required field {key}")
    extra = sorted(set(record) - set(REQUIRED) - set(OPTIONAL))
    if extra:
        fail(f"unsupported fields: {', '.join(extra)}")
    run_id = record["run_id"]
    if not isinstance(run_id, str) or not UUID4.fullmatch(run_id):
        fail(f"run_id is not a lowercase UUIDv4: {run_id!r}")
    source = record["source_id"]
    if not isinstance(source, str) or source not in known_sources:
        fail(f"unknown source_id {source!r}; registered: {', '.join(sorted(known_sources))}")
    dataset = record["target_dataset"]
    if not isinstance(dataset, str) or not DATASET.fullmatch(dataset):
        fail(f"target_dataset must be <schema>.<table>: {dataset!r}")
    if record["flow_type"] not in FLOW_TYPES:
        fail(f"invalid flow_type {record['flow_type']!r}; expected one of {', '.join(FLOW_TYPES)}")
    if record["status"] not in STATUSES:
        fail(f"invalid status {record['status']!r}; expected one of {', '.join(STATUSES)}")
    if "reconciliation_status" in record and \
            record["reconciliation_status"] not in RECONCILIATION_STATUSES:
        fail(f"invalid reconciliation_status {record['reconciliation_status']!r}")
    legal = LEGAL_RECONCILIATION[record["status"]]
    if record.get("reconciliation_status") not in legal:
        fail(f"status {record['status']} is inconsistent with reconciliation_status "
             f"{record.get('reconciliation_status')!r}; legal: "
             f"{', '.join(repr(v) for v in legal)}")
    for key in INT_FIELDS:
        if key in record and (not is_int(record[key]) or record[key] < 0):
            fail(f"{key} must be a non-negative integer")
    start = parse_timestamp(record["window_start"], f"record[{index}]: window_start")
    end = parse_timestamp(record["window_end"], f"record[{index}]: window_end")
    parse_timestamp(record["recorded_at"], f"record[{index}]: recorded_at")
    if not start < end:
        fail("window_start must be before window_end")
    if ("source_checksum" in record) != ("platform_checksum" in record):
        fail("source_checksum and platform_checksum must be given together")
    for key in ("source_checksum", "platform_checksum"):
        if key in record and (not isinstance(record[key], str) or not SHA256.fullmatch(record[key])):
            fail(f"{key} must be a lowercase SHA-256 hex digest")
    snapshot = ("snapshot_id", "snapshot_added_records", "snapshot_total_records")
    present = [key in record for key in snapshot]
    if any(present) and not all(present):
        fail("snapshot_id, snapshot_added_records and snapshot_total_records must be given together")
    if "snapshot_id" in record and (not isinstance(record["snapshot_id"], str)
                                    or not DECIMAL.fullmatch(record["snapshot_id"])):
        fail("snapshot_id must be a decimal string")
    if "expected_total_records" in record and "snapshot_id" not in record:
        fail("expected_total_records requires snapshot fields")


def load_records(paths, known_sources):
    """Read and validate every file; returns [(file, index, record)] in input order."""
    loaded = []
    for path in paths:
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"),
                             object_pairs_hook=unique_object)
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError(f"cannot read run records {path}: {exc}") from exc
        if isinstance(doc, dict) and set(doc) == {"records"}:
            doc = doc["records"]
        if not isinstance(doc, list) or not doc:
            raise ValueError(f"{path}: expected a non-empty list of run records")
        for index, record in enumerate(doc):
            try:
                validate_record(record, index, known_sources)
            except ValueError as exc:
                raise ValueError(f"{path}: {exc}") from exc
            loaded.append((str(path), index, record))
    return loaded


def parse_tolerance(value):
    if not isinstance(value, str) or not PLAIN_PERCENT.fullmatch(value):
        raise ValueError(f"invalid tolerance percent (plain decimal expected): {value!r}")
    tolerance = Fraction(value)
    if tolerance > MAX_TOLERANCE_PERCENT:
        raise ValueError(f"tolerance percent {value} exceeds the maximum "
                         f"{float(MAX_TOLERANCE_PERCENT)}")
    return tolerance


def judge(record, tolerance, replays):
    """Return (findings, tolerance_applied) for one validated record."""
    findings = []
    applied = False
    status = record["status"]
    run_id = record["run_id"]
    reconciliation = record.get("reconciliation_status")
    if status in PARTIAL_STATUSES:
        findings.append(("partial", f"run did not land in Bronze (status {status})"))
    if status in PENDING_STATUSES:
        findings.append(("pending", f"run is not reconciled yet (status {status})"))
    if status == "QUARANTINED":
        findings.append(("quarantined", "run is quarantined (reconciliation_status "
                         f"{reconciliation})"))
    if reconciliation == "MISMATCH_FLAGGED":
        findings.append(("mismatch_flagged", f"reconciliation flagged a mismatch (status {status})"))
    group = replays[run_id]
    if len(group) > 1:
        same = all((r["expected_count"], r["received_count"]) ==
                   (record["expected_count"], record["received_count"]) for r in group)
        if same:
            findings.append(("duplicate", f"run_id {run_id} appears {len(group)} times"))
        else:
            findings.append(("duplicate", f"replay of run_id {run_id} with different counts "
                             f"({sorted({(r['expected_count'], r['received_count']) for r in group})})"))
    expected, received = record["expected_count"], record["received_count"]
    if status not in PARTIAL_STATUSES:
        variance = abs(expected - received)
        if received > expected:
            findings.append(("duplicate", f"received {received} > expected {expected} "
                             f"(variance {variance}; tolerance never forgives over-delivery)"))
        elif received < expected:
            allowed = Fraction(0)
            if record["flow_type"] in TOLERANCE_FLOWS:
                allowed = Fraction(expected) * tolerance / 100
            if variance > allowed:
                findings.append(("missing", f"received {received} < expected {expected} "
                                 f"(variance {variance}, tolerance {float(tolerance)}%, "
                                 f"flow_type {record['flow_type']})"))
            else:
                applied = True
    if "source_checksum" in record and record["source_checksum"] != record["platform_checksum"]:
        findings.append(("checksum_mismatch", "source checksum differs from platform checksum"))
    if "snapshot_id" in record:
        if record["snapshot_added_records"] != received:
            findings.append(("snapshot_mismatch",
                             f"snapshot {record['snapshot_id']} added-records "
                             f"{record['snapshot_added_records']} != received_count {received}"))
        if "expected_total_records" in record and \
                record["snapshot_total_records"] != record["expected_total_records"]:
            findings.append(("snapshot_mismatch",
                             f"snapshot {record['snapshot_id']} total-records "
                             f"{record['snapshot_total_records']} != expected "
                             f"{record['expected_total_records']}"))
    if status == "COMMITTED" and "source_checksum" not in record \
            and "snapshot_id" not in record:
        findings.append(("unverified", "COMMITTED without verification evidence: need both "
                         "checksums or snapshot_id with snapshot counts (4.5.2 item 3)"))
    if applied:
        findings.append(("tolerance", f"under-delivery {expected - received} forgiven by "
                         f"tolerance {float(tolerance)}% (cdc only)"))
    return findings, applied


def reconcile(loaded, tolerance=Fraction(0)):
    replays = {}
    for _, _, record in loaded:
        replays.setdefault(record["run_id"], []).append(record)
    results = []
    for path, index, record in loaded:
        findings, applied = judge(record, tolerance, replays)
        verdicts = {verdict for verdict, _ in findings}
        verdict = next((v for v in PRECEDENCE if v in verdicts), "matched")
        results.append({
            "file": path, "index": index, "run_id": record["run_id"],
            "source_id": record["source_id"], "target_dataset": record["target_dataset"],
            "verdict": verdict,
            "reasons": [reason for _, reason in sorted(findings)],
            "tolerance_applied": applied,
        })
    results.sort(key=lambda r: (r["source_id"], r["target_dataset"], r["run_id"],
                                r["file"], r["index"]))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("records", nargs="+", type=Path, help="run record JSON file(s)")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--tolerance-percent", default="0",
                        help="count variance allowed as percent of expected_count (default 0)")
    args = parser.parse_args(argv)
    try:
        tolerance = parse_tolerance(args.tolerance_percent)
        loaded = load_records(args.records, source_ids(args.root))
    except ValueError as exc:
        print(f"FAIL intake run records: {exc}", file=sys.stderr)
        return 2
    results = reconcile(loaded, tolerance)
    forgiven = sorted(r["run_id"] for r in results if r["tolerance_applied"])
    if forgiven:
        print("WARNING tolerance applied to: " + ", ".join(forgiven), file=sys.stderr)
    print(json.dumps({"tolerance_percent": float(tolerance), "tolerance_applied": forgiven,
                      "results": results},
                     indent=2, sort_keys=True))
    return 0 if all(r["verdict"] == "matched" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
