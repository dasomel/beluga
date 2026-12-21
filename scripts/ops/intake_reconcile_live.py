#!/usr/bin/env python3
"""Read-only live reconciliation of shop-cdc public.orders against iceberg.lake.orders (Issue #82).

Source keys: `order_id` from the CNPG primary (psql exec, `BEGIN READ ONLY`, the pipeline_e2e
pattern). Lake keys: `order_id` from iceberg.lake.orders through Trino as beluga-analyst via the
gateway (live_checks.internal_query, the tests/07 read path). Both sides are bounded by
--max-keys; a larger side fails closed. No write, restart or delete is issued anywhere.

One bracket = source, then Iceberg, then source again; every source read is kept in a short
history of (first seen, last seen, keys). The verdict comes from scripts/intake_reconcile.py
(imported, not reimplemented): one cdc run record with counts and SHA-256 checksums over the
sorted keys.
  - matched: the Iceberg keys equal a source key set that was still current within
    --settle-seconds before the Iceberg read -> COMMITTED record. The lake is then exactly the
    source as of at most that lag; `lag_seconds` is reported. Live, with the shop generator on,
    Iceberg trails the source by one delete+insert pair most of the time (the generator changes
    order keys about every 30s, the sink commits every 30s checkpoint), so comparing only with
    the source of the same bracket almost never settles.
  - mismatch: a key difference against the source of a stable bracket (source unchanged across
    it) that persisted in every stable bracket and across at least --settle-seconds of Iceberg
    reads -> COMMITTED record whose counts/checksums disagree, so the comparator returns
    missing / duplicate / checksum_mismatch.
  - otherwise, at the deadline: RECONCILING record -> `pending` (never a mismatch).
The lake read is pinned with FOR VERSION AS OF to the snapshot the catalog reader returned just
before; if that read fails the query runs unpinned (summary `pinned: false` with the reason). The
verdict stays valid either way, because one Trino query reads one snapshot.
Iceberg `total-records` and the delete counters of the current snapshot are DIAGNOSTIC only
(read from the Lakekeeper REST catalog with the manager-catalog-reader client, as tests/30 does;
beluga-analyst is denied `orders$snapshots` by the OPA default-deny). They are not put in the
run record: on this format-version 2 upsert table total-records counts rows before equality and
position deletes, and added-records is a per-commit delta, so neither equals the key count.

Exit codes follow intake_reconcile: 0 matched, 1 any other verdict (pending included),
2 cannot judge (empty side, cap exceeded, no successful read, record rejected by the contract).
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ID = "shop-cdc"
TARGET_DATASET = "lake.orders"
# gitops/charts/beluga-data/values.yaml shopGenerator.maxOrders is 1000 (a soft cap: the
# generator overshoots by one row); 100x that is still a few hundred KiB of keys per read.
DEFAULT_MAX_KEYS = 100000
# cdc_orders.sql: 'execution.checkpointing.interval' = '30s'; the Iceberg sink commits only when a
# checkpoint completes. A source change is in Iceberg after at most one interval plus Debezium/Kafka
# latency, so a difference that survives two intervals of Iceberg reads is not buffering.
CHECKPOINT_SECONDS = 30
DEFAULT_SETTLE_SECONDS = 2 * CHECKPOINT_SECONDS
# Ten checkpoint intervals: with the shop generator on, key membership changes about every 30s
# (one delete and one insert per ten ticks at the cap), so a stable, caught-up bracket needs a
# few checkpoint cycles to line up.
DEFAULT_DEADLINE_SECONDS = 10 * CHECKPOINT_SECONDS
DEFAULT_POLL_SECONDS = 5
DIAGNOSTIC_KEYS = ("total-records", "total-equality-deletes", "total-position-deletes",
                   "total-data-files", "total-delete-files", "added-records", "deleted-records",
                   "operation")


class CannotJudge(Exception):
    """Fail closed: exit 2."""


class DeadlineReached(Exception):
    """No time left for the next sub-call; the current attempt is discarded."""


def load_comparator():
    spec = importlib.util.spec_from_file_location("intake_reconcile",
                                                  ROOT / "scripts/intake_reconcile.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # stdlib only; no cluster access at import
    return module


def checksum(keys):
    """SHA-256 over the sorted keys, one decimal per line: independent of read order."""
    return hashlib.sha256("".join(f"{key}\n" for key in sorted(keys)).encode("ascii")).hexdigest()


def parse_keys(lines, side, cap):
    keys = []
    for line in lines:
        text = line.strip() if isinstance(line, str) else line
        if isinstance(text, bool) or not (isinstance(text, int) or (isinstance(text, str) and text.isascii() and text.isdecimal())):
            raise ValueError(f"{side}: non-integer key {line!r}")
        keys.append(int(text))
    if len(keys) > cap:
        raise CannotJudge(f"{side} has more than {cap} keys; refusing an unbounded comparison")
    if not keys:
        raise CannotJudge(f"{side} returned no keys; an empty side cannot be reconciled")
    return keys


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_record(attempt, status, start, end):
    source, lake = attempt["source"], attempt["lake"]
    record = {
        "run_id": str(uuid.uuid4()), "source_id": SOURCE_ID, "target_dataset": TARGET_DATASET,
        "flow_type": "cdc", "status": status,
        "window_start": utc(start), "window_end": utc(max(end, start + 1e-6)),
        "expected_count": len(source), "received_count": len(lake),
        "source_checksum": checksum(source), "platform_checksum": checksum(lake),
        "recorded_at": utc(max(end, start + 1e-6)),
    }
    if status == "COMMITTED":
        record["reconciliation_status"] = "COMMITTED"
    return record


def diagnostic(attempt):
    snapshot = attempt.get("snapshot")
    if not snapshot:
        return {"available": False, "reason": attempt.get("snapshot_error", "not read")}
    summary = snapshot.get("summary") or {}
    out = {"available": True, "snapshot_id": str(snapshot["snapshot-id"]),
           "iceberg_rows_at_snapshot": len(attempt["lake"])}
    out.update({key: summary[key] for key in DIAGNOSTIC_KEYS if key in summary})
    if str(summary.get("total-records", "")).isdecimal():
        out["total_records_minus_rows"] = int(summary["total-records"]) - len(attempt["lake"])
    return out


def run(read_source, read_lake, read_snapshot, clock=time.time, sleep=time.sleep,
        deadline_seconds=DEFAULT_DEADLINE_SECONDS, settle_seconds=DEFAULT_SETTLE_SECONDS,
        poll_seconds=DEFAULT_POLL_SECONDS, cap=DEFAULT_MAX_KEYS, log=lambda _msg: None):
    """Return (status, chosen_attempt, summary) with status COMMITTED or RECONCILING.

    read_source(budget) / read_lake(snapshot_id or None, budget) return iterables of keys;
    read_snapshot(budget) returns the current snapshot dict or raises (diagnostic only). `budget`
    is the time left before the deadline: the remaining time is checked before every sub-call
    and each transport clamps its own timeout to it, so a slow attempt cannot run minutes past
    the deadline (an attempt cut short by the deadline is discarded, never judged)."""
    start = clock()
    deadline = start + deadline_seconds
    stable, last, errors, history = [], None, [], []

    def budget():
        left = deadline - clock()
        if left <= 0:
            raise DeadlineReached()
        return left

    def observe():
        keys = sorted(parse_keys(read_source(budget()), "source", cap))
        now = clock()
        if history and history[-1]["keys"] == keys:
            history[-1]["last_seen"] = now
        else:
            history.append({"keys": keys, "first_seen": now, "last_seen": now})
        return keys

    while True:
        try:
            first = observe()
            attempt = {}
            try:
                attempt["snapshot"] = read_snapshot(budget())
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                attempt["snapshot"] = None
                attempt["snapshot_error"] = f"{type(exc).__name__}: {exc}"[:200]
            pinned = attempt["snapshot"]["snapshot-id"] if attempt["snapshot"] else None
            lake_at = clock()
            lake = sorted(parse_keys(read_lake(pinned, budget()), "iceberg", cap))
            second = observe()
            attempt.update(source=second, lake=lake, lake_at=lake_at, end=clock(),
                           stable=first == second)
        except DeadlineReached:
            log("deadline reached during an attempt; attempt discarded")
            break
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            # A transient read failure costs one attempt, never a verdict.
            errors.append(f"{type(exc).__name__}: {exc}"[:300])
            log(f"attempt failed: {errors[-1]}")
            attempt = None
        if attempt is not None:
            last = attempt
            # Newest first: prefer the smallest lag. Only states still current within the settle
            # window before the Iceberg read count; an older state would hide a stalled sink.
            for state in reversed(history):
                if state["last_seen"] >= attempt["lake_at"] - settle_seconds \
                        and state["keys"] == attempt["lake"]:
                    matched = dict(attempt, source=state["keys"])
                    lag = max(0.0, attempt["lake_at"] - state["last_seen"])
                    return "COMMITTED", matched, summarise(stable, errors, start, "matched",
                                                           lag=lag)
            if attempt["stable"]:
                stable.append(attempt)
                log(f"lake differs from every recent source state: source={len(second)} "
                    f"iceberg={len(lake)}")
            else:
                log("source moved during the bracket; retrying")
        if clock() >= deadline:
            break
        sleep(poll_seconds)
    if last is None:
        raise CannotJudge(f"no successful read before the deadline; last error: "
                          f"{errors[-1] if errors else 'none'}")
    missing, extra = persistent_difference(stable)
    span = stable[-1]["lake_at"] - stable[0]["lake_at"] if stable else 0
    if (missing or extra) and span >= settle_seconds:
        return "COMMITTED", stable[-1], summarise(stable, errors, start, "persistent difference",
                                                  missing, extra, span)
    return "RECONCILING", stable[-1] if stable else last, summarise(
        stable, errors, start, "did not settle before the deadline", missing, extra, span)


def persistent_difference(stable):
    """Keys missing from (or extra/duplicated in) Iceberg in EVERY stable bracket."""
    if not stable:
        return [], []
    missing = extra = None
    for attempt in stable:
        source, lake = set(attempt["source"]), attempt["lake"]
        gone = source - set(lake)
        surplus = (set(lake) - source) | {k for k, n in Counter(lake).items() if n > 1}
        missing = gone if missing is None else missing & gone
        extra = surplus if extra is None else extra & surplus
    return sorted(missing), sorted(extra)


def summarise(stable, errors, start, reason, missing=(), extra=(), span=0, lag=None):
    return {"reason": reason, "stable_brackets": len(stable), "read_errors": len(errors),
            "lag_seconds": None if lag is None else round(lag, 1),
            "persistent_missing": list(missing)[:20], "persistent_extra": list(extra)[:20],
            "persistent_span_seconds": round(span, 1), "started_at": utc(start)}


def judge(record):
    """Validate against the run-record contract and judge with intake_reconcile."""
    comparator = load_comparator()
    try:
        comparator.validate_record(record, 0, comparator.source_ids(ROOT))
    except ValueError as exc:
        raise CannotJudge(f"run record rejected by the contract: {exc}") from exc
    return comparator.reconcile([("live", 0, record)])[0]


def report(status, attempt, summary, start):
    record = build_record(attempt, status, start, attempt["end"])
    result = judge(record)
    # Unpinned (catalog reader failed): the lake keys come from whatever snapshot was current
    # when Trino planned the query. The verdict stays valid, because one query reads one
    # snapshot, but the diagnostic is then unavailable and cannot be tied to the keys.
    summary = dict(summary, pinned=bool(attempt.get("snapshot")))
    if not summary["pinned"]:
        summary["unpinned_reason"] = attempt.get("snapshot_error", "not read")
    return result["verdict"], {"verdict": result["verdict"], "reasons": result["reasons"],
                               "record": record, "summary": summary,
                               "diagnostic": diagnostic(attempt)}


# ---- live transports (no cluster access at import) ----

def clamp(budget, margin=0):
    """Whole seconds left for one call after `margin`, never below 1."""
    return max(1, int(budget - margin))


def psql_keys(cap, budget):
    from live_checks import kubectl
    end = time.monotonic() + budget
    cluster = json.loads(kubectl("-n", "database", "get", "cluster", "postgres-main", "-o", "json",
                                 timeout=clamp(budget)))
    out = kubectl("-n", "database", "exec", cluster["status"]["currentPrimary"], "-c", "postgres",
                  "--", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "shop",
                  "-At", "-c", "BEGIN READ ONLY", "-c", "SET LOCAL statement_timeout = '20s'",
                  "-c", f"SELECT order_id FROM public.orders ORDER BY order_id LIMIT {cap + 1}",
                  "-c", "COMMIT", timeout=clamp(end - time.monotonic()))
    return [line for line in out.splitlines() if line.strip()]


def trino_keys(cap, snapshot_id, budget):
    from live_checks import internal_query
    version = f" FOR VERSION AS OF {int(snapshot_id)}" if snapshot_id is not None else ""
    rows = internal_query(f"SELECT order_id FROM iceberg.lake.orders{version} "
                          f"ORDER BY order_id LIMIT {cap + 1}",
                          # internal_query adds 15s to its kubectl exec timeout; its two Secret
                          # reads keep kubectl's own 30s request timeout.
                          timeout=min(60, clamp(budget, 15)))
    return [row[0] for row in rows]


class CatalogReader:
    """Current lake.orders snapshot from Lakekeeper as manager-catalog-reader (tests/30 path)."""

    def __init__(self, workdir):
        from live_checks import kubectl
        self.dir = Path(workdir)
        self.domain = os.environ.get("BASE_DOMAIN", "local.beluga.internal")
        self.ip = os.environ.get("BELUGA_GATEWAY_IP", "127.0.0.1")
        ca = json.loads(kubectl("-n", "cert-manager", "get", "secret", "beluga-internal-ca-secret",
                                "-o", "json"))["data"]["ca.crt"]
        (self.dir / "ca.crt").write_bytes(base64.b64decode(ca))
        secret = json.loads(kubectl("-n", "platform-system", "get", "secret",
                                    "keycloak-manager-catalog-reader-secret", "-o", "json"))
        # The client secret only ever lives in a 0600 file read by curl; never argv or stdout.
        path = self.dir / "reader.secret"
        path.touch(mode=0o600)
        path.write_bytes(base64.b64decode(secret["data"]["manager-catalog-reader"]))

    def curl(self, end, host, url, *args):
        out = self.dir / "response.json"
        seconds = min(30, clamp(end - time.monotonic()))
        code = subprocess.check_output(
            ["curl", "-sS", "--max-time", str(seconds), "--cacert", str(self.dir / "ca.crt"),
             "--resolve", f"{host}.{self.domain}:443:{self.ip}", "-o", str(out),
             "-w", "%{http_code}", *args, f"https://{host}.{self.domain}{url}"],
            text=True, timeout=seconds + 5)
        body = out.read_text(encoding="utf-8")
        out.unlink()
        if code != "200":
            raise ValueError(f"{host}{url.split('?')[0]} returned HTTP {code}")
        return json.loads(body)

    def __call__(self, budget):
        end = time.monotonic() + budget
        token = self.curl(end, "sso", "/realms/beluga/protocol/openid-connect/token",
                          "--data-urlencode", f"client_secret@{self.dir / 'reader.secret'}",
                          "-d", "client_id=manager-catalog-reader",
                          "-d", "grant_type=client_credentials", "-d", "scope=openid")["access_token"]
        header = self.dir / "reader.header"
        header.touch(mode=0o600)
        header.write_text(f"Authorization: Bearer {token}\n", encoding="utf-8")
        auth = ("-H", f"@{header}")
        config = self.curl(end, "catalog", "/catalog/v1/config?warehouse=lake", *auth)
        prefix = config.get("overrides", {}).get("prefix", config.get("defaults", {}).get("prefix", ""))
        base = "/catalog/v1" + ("/" + urllib.parse.quote(prefix, safe="") if prefix else "")
        metadata = self.curl(end, "catalog", base + "/namespaces/lake/tables/orders?snapshots=refs",
                             *auth)["metadata"]
        current = metadata.get("current-snapshot-id")
        for snapshot in metadata.get("snapshots", []):
            if snapshot.get("snapshot-id") == current:
                return snapshot
        raise ValueError("current snapshot not in table metadata")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--deadline-seconds", type=float, default=DEFAULT_DEADLINE_SECONDS)
    parser.add_argument("--settle-seconds", type=float, default=DEFAULT_SETTLE_SECONDS)
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--max-keys", type=int, default=DEFAULT_MAX_KEYS)
    args = parser.parse_args(argv)

    def log(message):
        print(f"... {message}", file=sys.stderr, flush=True)

    with tempfile.TemporaryDirectory(prefix="intake-reconcile-") as workdir:
        os.chmod(workdir, 0o700)
        try:
            try:
                reader = CatalogReader(workdir)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                message = f"catalog reader unavailable: {type(exc).__name__}"

                def reader(_budget):
                    raise ValueError(message)
            start = time.time()
            status, attempt, summary = run(
                lambda left: psql_keys(args.max_keys, left),
                lambda sid, left: trino_keys(args.max_keys, sid, left),
                reader, deadline_seconds=args.deadline_seconds, settle_seconds=args.settle_seconds,
                poll_seconds=args.poll_seconds, cap=args.max_keys, log=log)
            verdict, doc = report(status, attempt, summary, start)
        except CannotJudge as exc:
            print(f"FAIL intake live reconciliation (cannot judge): {exc}", file=sys.stderr)
            return 2
    print(json.dumps(doc, indent=2, sort_keys=True))
    print(f"VERDICT {verdict} source={doc['record']['expected_count']} "
          f"iceberg={doc['record']['received_count']}", file=sys.stderr)
    return 0 if verdict == "matched" else 1


if __name__ == "__main__":
    sys.exit(main())
