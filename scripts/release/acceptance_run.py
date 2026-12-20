#!/usr/bin/env python3
"""Release acceptance run and report (Issue #23, criterion 5): run the run-all.sh entries of the release
verification matrix one by one against a named commit, record per-test evidence, and render the QA report
with the existing generator. Fail closed.

  make acceptance-report RELEASE_REV=<40-hex sha> [ACCEPTANCE_OUT=<dir>] [ACCEPTANCE_OWNER=<name>]
                         [ACCEPTANCE_ENV=<text>] [ACCEPTANCE_TIMEOUT=<seconds>] [PREFLIGHT_META=<path>]
                                                                                   (KUBECONFIG must be set)
      Omitting PREFLIGHT_META always ends in exit 1: make:release-preflight is release-critical, so it is
      recorded as not run and counts as a fail check, however every test turns out.
  scripts/release/acceptance_run.py --from-results <results.json> [--out-dir <dir>]   (no cluster, no git)

Run mode (default), preconditions; any failure exits 2 before a test runs:
  1. --rev is a full 40-hex lowercase SHA (no prefix, no ref name)
  2. KUBECONFIG is set and non-empty (the shared ~/.kube/config context changes)
  3. the working tree is clean (untracked files included) and HEAD == --rev
  4. the matrix loads and passes its own gate (scripts/ci/check-release-verification-matrix.py, docs not
     checked), and its `run-all.sh` entries are exactly the scripts tests/run-all.sh invokes
  5. PREFLIGHT_META, when given, is a readable JSON object
  6. cluster identity from local kubeconfig reads (same calls as scripts/release/preflight.py)
  7. the output directory is new or empty and writable
Then every matrix entry whose invoked_by includes run-all.sh runs as `bash tests/NN-*.sh` from the repo root,
in run-all order, without stopping at a failure. Each test gets a timeout (default 1800 s); combined
stdout/stderr goes to <out>/logs/<NN-name>.log. Pass = exit 0; non-zero exit or timeout = fail. Nothing else
decides a result: the matrix's skip conditions are documentation and the scripts already exit 0 on allowed
skips; a `SKIP` word in the log is recorded as skip_seen, information only. A live-opt-in entry runs only when
its matrix `opt_in` flag is set exactly as written (`NAME=VALUE`: the variable equals VALUE; bare `NAME`, e.g.
DBT_RUN_ID: the variable is non-empty, as the script's own `-z` test); otherwise it is recorded as
`not-run (opt-in flag unset)` and is not a QA check (opt-in entries are never release-critical).

make:release-preflight: with PREFLIGHT_META the preflight `.meta.json` is a check that passes only when its
result is PASS, release_rev equals --rev and context/server equal the identity recorded by this run; anything
else fails it; a missing or unreadable file exits 2. Its finished_utc and drift_report are recorded in
results.json (`preflight_meta`, with the meta file's path and sha256 and, when the drift report file exists, its
sha256) and in the evidence. Without PREFLIGHT_META it is recorded as not-run; being release-critical, it still
becomes a `fail` QA check whose evidence says why (a release-critical entry that was not run never vanishes from
the report), so the run exits 1.

--from-results re-checks the preflight against the meta file itself when the recorded path still exists: its
sha256 must equal the recorded one, the recorded fields must equal the file's, and the verdict is re-derived from
the file with the same rule as run mode (preflight_verdict); a recorded drift report sha256 is re-checked when that
file exists, and when it is gone the evidence says "[drift report not available, not re-checked]". Any mismatch
exits 2, and so does a recorded path (meta, drift report or log) that exists but is not a regular file (directory,
FIFO, device). When the meta file is gone, the stored fields are still checked, and the preflight check's evidence
and the output say "preflight verified from stored fields only (meta file not available)". results.json schema v2 adds preflight_meta.drift_report_sha256; v1 records are still read (no drift
report hash); any other schema exits 2.

The default executor runs each test in its own process group. After the test exits, and after a timeout
(SIGTERM, then SIGKILL once the grace period is over, whether or not the leader has exited), every process left
in the group is killed before the log is hashed.

Outputs in <out> (default dist/acceptance/<sha12>-<UTC>/, gitignored via dist/):
  results.json   run metadata and every entry (rewritten after each test; "complete": true at the end);
                 schema beluga-acceptance-results/v2
  qa-input.json  input for scripts/generate_release_qa_report.py: one check per executed entry plus a `fail`
                 check per release-critical entry not run; evidence = `<log> sha256:<hex>`, with a SKIP note when
                 the log has SKIP lines; no waivers
  qa-report.md   rendered by the generator itself; readiness (READY / NOT READY) is the generator's verdict,
                 e.g. NOT READY when a category such as performance has no executed check.

Exit codes describe the execution, not readiness (both are printed):
  0 every release-critical entry ran and passed; 1 a release-critical entry failed or was not run;
  2 unverifiable run (preconditions, identity, matrix, preflight meta, write failure, malformed --from-results,
  or a results.json that does not match the current matrix, its own preflight meta values, or the preflight meta
  file / drift report when they still exist, or has an unknown schema).
Through `make` any failure is make's exit 2; the script's own code is printed in `ACCEPTANCE ... (exit N)`.
This tool never fabricates waivers, approvals or results.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX = "tests/release-verification-matrix.yaml"
DEFAULT_OUT = "dist/acceptance"
DEFAULT_TIMEOUT = 1800
PHASE = "release-acceptance"
SCHEMA_V1 = "beluga-acceptance-results/v1"
SCHEMA = "beluga-acceptance-results/v2"  # v2: preflight_meta.drift_report_sha256
PREFLIGHT_ID = "make:release-preflight"
SHA_RE = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
OPT_IN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:=(\S+))?")
SKIP_RE = re.compile(rb"\bSKIP\b")
NOT_RUN_OPT_IN = "not-run (opt-in flag unset)"
NOT_RUN_PREFLIGHT = "not-run (PREFLIGHT_META not supplied)"
KILL_GRACE = 10  # seconds between SIGTERM and SIGKILL of a timed-out test's process group
SKIP_NOTE = "(SKIP lines present: verify the skip was allowed by the matrix pass criterion)"
META_FIELDS_V1 = ("path", "sha256", "result", "release_rev", "context", "server", "finished_utc", "drift_report",
                  "preflight_exit")
META_FIELDS = META_FIELDS_V1 + ("drift_report_sha256",)
META_FIELDS_BY_SCHEMA = {SCHEMA_V1: META_FIELDS_V1, SCHEMA: META_FIELDS}
# Copied verbatim from the preflight .meta.json into results.json preflight_meta.
META_COPIED = ("result", "release_rev", "context", "server", "finished_utc", "drift_report", "preflight_exit")
STORED_ONLY_NOTE = "[preflight verified from stored fields only (meta file not available)]"
DRIFT_MISSING_NOTE = "[drift report not available, not re-checked]"
NO_PREFLIGHT_META_HELP = ("omitting it always gives exit 1: make:release-preflight is release-critical, so it is "
                          "recorded as not run and counts as a fail check")
EXIT_PASS, EXIT_FAIL, EXIT_UNVERIFIABLE = 0, 1, 2


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight = _load("beluga_release_preflight", "scripts/release/preflight.py")
qa = _load("beluga_release_qa_report", "scripts/generate_release_qa_report.py")

Runner = preflight.Runner  # runner(cmd, capture) for git / kubectl config reads, injectable
# exec_test(cmd, log_path, timeout_seconds, env) -> exit code, or None on timeout. Injectable for tests.
TestExecutor = Callable[[list, Path, int, dict], "int | None"]
# matrix_loader() -> (matrix data, run-all.sh invocation order as tests/NN-*.sh paths). Injectable for tests.
MatrixLoader = Callable[[], "tuple[dict, list[str]]"]


class Unverifiable(Exception):
    pass


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


iso = preflight.iso


def say(msg: str) -> None:
    print(f"acceptance: {msg}", flush=True)


def fail(code: int, msg: str) -> int:
    print(f"ACCEPTANCE UNVERIFIABLE (exit {code}): {msg}", file=sys.stderr, flush=True)
    return code


def default_exec_test(cmd: list, log_path: Path, timeout: int, env: dict) -> int | None:
    """Run cmd from the repo root in its own process group, combined output to log_path. On timeout: SIGTERM to
    the group, then SIGKILL to the group after KILL_GRACE seconds even if the leader already exited. After a
    normal exit, leftover processes of the group are SIGKILLed too, so nothing writes the log after it is hashed."""
    def killpg(pgid: int, sig: int) -> bool:
        try:
            os.killpg(pgid, sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False

    log_path.write_bytes(b"")
    # Append mode: the runner's own notes land after the test's output, never over it.
    with open(log_path, "ab") as log:
        try:
            proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT, env=env,
                                    start_new_session=True)
        except OSError as exc:
            log.write(f"acceptance_run: cannot start {cmd[0]}: {exc}\n".encode())
            return 127
        pgid = proc.pid  # start_new_session: the leader's pid is the group id
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=KILL_GRACE)
            except subprocess.TimeoutExpired:
                pass
            sigkilled = killpg(pgid, signal.SIGKILL)
            proc.wait()
            log.flush()
            log.write(f"\nacceptance_run: killed after timeout {timeout}s"
                      f"{' (SIGKILL sent to the process group)' if sigkilled else ''}\n".encode())
            return None
        if killpg(pgid, signal.SIGKILL):
            log.flush()
            log.write(b"\nacceptance_run: killed processes left in the test's process group after it exited\n")
        return code


def default_matrix_loader() -> tuple[dict, list[str]]:
    """The matrix after its own gate passes (docs not checked), plus tests/run-all.sh invocation order."""
    try:
        gate = _load("beluga_release_matrix_gate", "scripts/ci/check-release-verification-matrix.py")
    except SystemExit as exc:  # the gate exits 2 at import when PyYAML is missing
        raise Unverifiable(f"cannot load the matrix gate (PyYAML missing?): exit {exc.code}") from exc
    try:
        data = gate.check(REPO_ROOT, docs=False)
    except gate.MatrixError as exc:
        raise Unverifiable("the release verification matrix fails its gate:\n  " + "\n  ".join(exc.errors)) from exc
    except Exception as exc:  # OSError, YAMLError, ValueError: unreadable either way
        raise Unverifiable(f"cannot read the release verification matrix: {exc}") from exc
    order: list[str] = []
    for line in (REPO_ROOT / gate.RUN_ALL).read_text(encoding="utf-8").splitlines():
        match = gate.INVOCATION.fullmatch(line)
        if match and not line.lstrip().startswith("#"):
            order.append(f"tests/{match.group(1)}")
    return data, order


def select_entries(data: dict, order: list[str]) -> list[dict]:
    """run-all.sh entries in run-all order; each carries its qa_category. Inconsistency is Unverifiable."""
    categories = data.get("categories")
    verifications = data.get("verifications")
    if not isinstance(categories, dict) or not isinstance(verifications, list):
        raise Unverifiable("matrix has no categories mapping or verifications list")
    by_id = {}
    for entry in verifications:
        if isinstance(entry, dict) and isinstance(entry.get("invoked_by"), list) and "run-all.sh" in entry["invoked_by"]:
            by_id[entry.get("id")] = entry
    if len(order) != len(set(order)):
        raise Unverifiable("tests/run-all.sh invokes a script more than once")
    if set(by_id) != set(order):
        missing = sorted(set(order) - set(by_id))
        extra = sorted(str(i) for i in set(by_id) - set(order))
        raise Unverifiable(f"matrix run-all.sh entries differ from tests/run-all.sh (not in matrix: {missing}, "
                           f"not in run-all: {extra})")
    selected = []
    for vid in order:
        entry = by_id[vid]
        spec = categories.get(entry.get("category"))
        qa_category = spec.get("qa_category") if isinstance(spec, dict) else None
        if qa_category not in qa.REQUIRED_CATEGORIES:
            raise Unverifiable(f"{vid}: category {entry.get('category')!r} has no QA report category")
        if not isinstance(entry.get("release_critical"), bool):
            raise Unverifiable(f"{vid}: release_critical is not a bool")
        opt_in = entry.get("opt_in")
        if entry.get("environment") == "live-opt-in" and not (isinstance(opt_in, str) and OPT_IN.fullmatch(opt_in)):
            raise Unverifiable(f"{vid}: live-opt-in entry has no usable opt_in flag ({opt_in!r})")
        selected.append({**entry, "qa_category": qa_category})
    return selected


def matrix_entry(data: dict, vid: str) -> dict:
    for entry in data.get("verifications") or []:
        if isinstance(entry, dict) and entry.get("id") == vid:
            spec = data["categories"].get(entry.get("category"))
            qa_category = spec.get("qa_category") if isinstance(spec, dict) else None
            if qa_category not in qa.REQUIRED_CATEGORIES or not isinstance(entry.get("release_critical"), bool):
                raise Unverifiable(f"{vid}: matrix entry has no QA report category or release_critical")
            return {**entry, "qa_category": qa_category}
    raise Unverifiable(f"{vid}: no matrix entry")


def opt_in_set(flag: str, env) -> bool:
    """Exactly as the matrix writes it: NAME=VALUE needs env[NAME] == VALUE; bare NAME needs it non-empty."""
    name, value = OPT_IN.fullmatch(flag).groups()
    current = env.get(name)
    return current == value if value is not None else bool(current)


class NotRegularFile(OSError):
    """The path exists but is not a regular file (directory, FIFO, device, socket)."""


def read_regular(path: Path) -> bytes:
    """Bytes of a regular file (symlinks to a regular file are fine). A directory, FIFO, device or socket raises
    NotRegularFile without reading or blocking: the open is non-blocking and the type is checked on the opened
    descriptor, so the path cannot be swapped between the check and the read. A missing path raises
    FileNotFoundError. Paths in a --from-results results.json are untrusted (e.g. /dev/zero must not hang)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotRegularFile(f"{path} exists but is not a regular file")
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(read_regular(path)).hexdigest()


def parse_meta(raw: bytes, path: Path) -> dict:
    try:
        meta = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Unverifiable(f"PREFLIGHT_META {path} is unreadable: {exc}") from exc
    if not isinstance(meta, dict):
        raise Unverifiable(f"PREFLIGHT_META {path} is not a JSON object")
    return meta


def read_meta(path: Path) -> tuple[dict, str]:
    """(meta, sha256) of a PREFLIGHT_META file, both from one read of a regular file."""
    try:
        raw = read_regular(path)
    except OSError as exc:
        raise Unverifiable(f"PREFLIGHT_META {path} is missing, not a regular file or unreadable: {exc}") from exc
    return parse_meta(raw, path), hashlib.sha256(raw).hexdigest()


def preflight_verdict(meta: dict, rev: str, context: str, server: str) -> tuple[str, str]:
    problems = []
    if meta.get("result") != "PASS":
        problems.append(f"result {meta.get('result')!r} != 'PASS'")
    if meta.get("release_rev") != rev:
        problems.append(f"release_rev {meta.get('release_rev')!r} != {rev}")
    if meta.get("context") != context:
        problems.append(f"context {meta.get('context')!r} != this run's {context!r}")
    if meta.get("server") != server:
        problems.append(f"server {meta.get('server')!r} != this run's {server!r}")
    return ("fail", "; ".join(problems)) if problems else ("pass", "PASS for this rev and cluster identity")


def drift_report_sha256(meta: dict) -> str | None:
    """sha256 of the drift report the meta names, or None when it names none or the file is not there."""
    report = meta.get("drift_report")
    if not isinstance(report, str) or not report.strip():
        return None
    try:
        return sha256_file(resolve(report))
    except OSError:  # missing, not a regular file, unreadable: nothing to pin
        return None


def preflight_record(meta: dict, meta_path: str, meta_sha: str, drift_sha: str | None) -> dict:
    """results.json preflight_meta for a meta file (schema v2)."""
    return {"path": meta_path, "sha256": meta_sha, "drift_report_sha256": drift_sha,
            **{k: meta.get(k) for k in META_COPIED}}


def preflight_entry_fields(meta: dict) -> dict:
    """exit and finished_utc of the make:release-preflight entry, derived from the meta file."""
    finished = meta.get("finished_utc")
    return {"exit": meta.get("preflight_exit") if _is_int(meta.get("preflight_exit")) else None,
            "finished_utc": finished if isinstance(finished, str) and ISO_RE.fullmatch(finished) else None}


def verify_preflight_file(results: dict) -> str | None:
    """--from-results: re-check a validated results' preflight against the meta file itself. Returns None when
    everything recorded was re-checked and agrees (or the preflight was not run), STORED_ONLY_NOTE when the meta
    file is gone, DRIFT_MISSING_NOTE when a recorded drift report is gone. A path that exists but is not a
    regular file, and any disagreement, is Unverifiable. Mismatch messages name the recorded sha256 only, not
    the hash of whatever file now sits at the (untrusted) path."""
    pf = next(e for e in results["entries"] if e["id"] == PREFLIGHT_ID)
    stored = results["preflight_meta"]
    if pf["result"] == "not-run":
        return None
    path = resolve(stored["path"])
    try:
        raw = read_regular(path)
    except FileNotFoundError:
        print(f"acceptance: WARNING preflight meta {path} is not available: {STORED_ONLY_NOTE}", flush=True)
        return STORED_ONLY_NOTE
    except OSError as exc:
        raise Unverifiable(f"preflight meta {path} cannot be verified: {exc}") from exc
    actual = hashlib.sha256(raw).hexdigest()
    if actual != stored["sha256"]:
        raise Unverifiable(f"preflight meta {path} sha256 mismatch: the file does not hash to the recorded "
                           f"{stored['sha256']} (the meta file changed after the run)")
    meta = parse_meta(raw, path)
    expected = preflight_record(meta, stored["path"], actual, stored.get("drift_report_sha256"))
    for key in META_COPIED:
        if stored[key] != expected[key]:
            raise Unverifiable(f"preflight_meta.{key} {stored[key]!r} != {expected[key]!r} in the meta file {path}")
    verdict, reason = preflight_verdict(meta, results["release_rev"], results["context"], results["server"])
    if (pf["result"], pf["reason"]) != (verdict, reason):
        raise Unverifiable(f"{PREFLIGHT_ID}: recorded {pf['result']!r} ({pf['reason']}) != {verdict!r} ({reason}) "
                           f"re-derived from the meta file {path}")
    for key, value in preflight_entry_fields(meta).items():
        if pf[key] != value:
            raise Unverifiable(f"{PREFLIGHT_ID}: {key} {pf[key]!r} != {value!r} from the meta file {path}")
    drift_sha = stored.get("drift_report_sha256")
    if drift_sha is None:
        say(f"preflight meta verified from {path} (no drift report sha256 recorded)")
        return None
    report = resolve(meta["drift_report"])
    try:
        actual = sha256_file(report)
    except FileNotFoundError:
        print(f"acceptance: WARNING preflight meta verified from {path}; drift report {report}: "
              f"{DRIFT_MISSING_NOTE}", flush=True)
        return DRIFT_MISSING_NOTE
    except OSError as exc:
        raise Unverifiable(f"drift report {report} cannot be verified: {exc}") from exc
    if actual != drift_sha:
        raise Unverifiable(f"drift report {report} sha256 mismatch: the file does not hash to the recorded "
                           f"{drift_sha}")
    say(f"preflight meta and drift report verified from {path}")
    return None


def log_name(vid: str) -> str:
    base = Path(vid).name
    return (base[:-3] if base.endswith(".sh") else base) + ".log"


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


# --- report building (shared by run mode and --from-results) --------------------------------------

RESULT_KEYS = {"schema", "complete", "release_rev", "kubeconfig", "context", "server", "started_utc",
               "finished_utc", "owner", "environment", "timeout_seconds", "matrix", "tree_clean_after", "entries",
               "preflight_meta"}
ENTRY_KEYS = {"id", "category", "qa_category", "release_critical", "environment", "opt_in", "result", "reason",
              "exit", "timed_out", "started_utc", "finished_utc", "duration_seconds", "log", "log_sha256",
              "skip_seen"}
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_results(results, base: Path | None = None, matrix: tuple[dict, list[str]] | None = None) -> None:
    """Strict schema check of a results.json; base (its directory) also verifies the log hashes; matrix (data,
    run-all order) requires the entries to be exactly make:release-preflight plus the run-all entries, in order,
    with the matrix's category, qa_category and release_critical."""
    def bad(msg: str):
        raise Unverifiable(f"malformed results: {msg}")

    if not isinstance(results, dict):
        bad("top level must be an object")
    if set(results) != RESULT_KEYS:
        bad(f"keys must be exactly {sorted(RESULT_KEYS)}; missing {sorted(RESULT_KEYS - set(results))}, "
            f"unknown {sorted(set(results) - RESULT_KEYS)}")
    if results["schema"] not in META_FIELDS_BY_SCHEMA:
        bad(f"unknown schema {results['schema']!r}; this tool reads {sorted(META_FIELDS_BY_SCHEMA)}")
    meta_fields = META_FIELDS_BY_SCHEMA[results["schema"]]
    if results["complete"] is not True:
        bad("complete is not true (the run did not finish)")
    if not isinstance(results["release_rev"], str) or not SHA_RE.fullmatch(results["release_rev"]):
        bad("release_rev must be a 40-hex lowercase SHA")
    for key in ("kubeconfig", "context", "server", "owner", "environment", "matrix"):
        if not isinstance(results[key], str) or not results[key].strip():
            bad(f"{key} must be a non-empty string")
    for key in ("started_utc", "finished_utc"):
        if not isinstance(results[key], str) or not ISO_RE.fullmatch(results[key]):
            bad(f"{key} must be YYYY-MM-DDTHH:MM:SSZ")
    if not (_is_int(results["timeout_seconds"]) and results["timeout_seconds"] > 0):
        bad("timeout_seconds must be a positive integer")
    if not isinstance(results["tree_clean_after"], bool):
        bad("tree_clean_after must be a bool")
    entries = results["entries"]
    if not isinstance(entries, list) or not entries:
        bad("entries must be a non-empty list")
    seen = set()
    for index, e in enumerate(entries):
        where = f"entries[{index}]"
        if not isinstance(e, dict) or set(e) != ENTRY_KEYS:
            bad(f"{where} must be an object with exactly {sorted(ENTRY_KEYS)}")
        if not isinstance(e["id"], str) or not e["id"].strip() or e["id"] in seen:
            bad(f"{where}.id must be a unique non-empty string")
        seen.add(e["id"])
        where = e["id"]
        if not isinstance(e["category"], str) or not e["category"]:
            bad(f"{where}: category must be a non-empty string")
        if e["qa_category"] not in qa.REQUIRED_CATEGORIES:
            bad(f"{where}: qa_category {e['qa_category']!r} is not a QA report category")
        for key in ("release_critical", "timed_out", "skip_seen"):
            if not isinstance(e[key], bool):
                bad(f"{where}: {key} must be a bool")
        if not isinstance(e["environment"], str) or e["opt_in"] is not None and not isinstance(e["opt_in"], str):
            bad(f"{where}: environment must be a string and opt_in a string or null")
        if not isinstance(e["reason"], str):
            bad(f"{where}: reason must be a string")
        result = e["result"]
        if result not in ("pass", "fail", "not-run"):
            bad(f"{where}: result must be pass, fail or not-run")
        if result == "not-run":
            if any(e[k] is not None for k in ("exit", "started_utc", "finished_utc", "duration_seconds", "log",
                                               "log_sha256")) or e["timed_out"] or e["skip_seen"]:
                bad(f"{where}: a not-run entry must not carry exit, times, log or flags")
            continue
        if not isinstance(e["log"], str) or not e["log"] or not isinstance(e["log_sha256"], str) \
                or not HEX64.fullmatch(e["log_sha256"]):
            bad(f"{where}: an executed entry needs log and a 64-hex log_sha256")
        if e["id"] != PREFLIGHT_ID:
            for key in ("started_utc", "finished_utc"):
                if not isinstance(e[key], str) or not ISO_RE.fullmatch(e[key]):
                    bad(f"{where}: {key} must be YYYY-MM-DDTHH:MM:SSZ")
            if not isinstance(e["duration_seconds"], (int, float)) or isinstance(e["duration_seconds"], bool) \
                    or e["duration_seconds"] < 0:
                bad(f"{where}: duration_seconds must be a non-negative number")
            if e["timed_out"]:
                if e["exit"] is not None or result != "fail":
                    bad(f"{where}: a timed-out entry has exit null and result fail")
            elif not _is_int(e["exit"]) or (result == "pass") != (e["exit"] == 0):
                bad(f"{where}: result must be pass exactly when exit is 0")
        if base is not None and e["id"] != PREFLIGHT_ID:  # the meta file: verify_preflight_file
            path = Path(e["log"]) if Path(e["log"]).is_absolute() else base / e["log"]
            try:
                actual = sha256_file(path)
            except OSError as exc:
                bad(f"{where}: cannot read log {path} (missing, not a regular file or unreadable): {exc}")
            if actual != e["log_sha256"]:
                bad(f"{where}: log {path} sha256 mismatch: the file does not hash to the recorded {e['log_sha256']}")

    by_id = {e["id"]: e for e in entries}
    if PREFLIGHT_ID not in by_id:
        bad(f"no {PREFLIGHT_ID} entry")
    pf, meta = by_id[PREFLIGHT_ID], results["preflight_meta"]
    if pf["result"] == "not-run":
        if meta is not None:
            bad(f"{PREFLIGHT_ID} is not-run but preflight_meta is recorded")
        if pf["reason"] != NOT_RUN_PREFLIGHT:
            bad(f"{PREFLIGHT_ID}: not-run reason must be {NOT_RUN_PREFLIGHT!r}")
    else:
        if not isinstance(meta, dict) or set(meta) != set(meta_fields):
            bad(f"preflight_meta must be an object with exactly {list(meta_fields)} ({results['schema']})")
        drift_sha = meta.get("drift_report_sha256")
        if drift_sha is not None and not (isinstance(drift_sha, str) and HEX64.fullmatch(drift_sha)):
            bad("preflight_meta.drift_report_sha256 must be a 64-hex string or null")
        if (meta["path"], meta["sha256"]) != (pf["log"], pf["log_sha256"]):
            bad("preflight_meta path/sha256 differ from the make:release-preflight entry")
        verdict, _ = preflight_verdict(meta, results["release_rev"], results["context"], results["server"])
        if verdict != pf["result"]:
            bad(f"{PREFLIGHT_ID}: recorded result {pf['result']!r} != verdict {verdict!r} re-derived from "
                "preflight_meta against release_rev/context/server")
    for e in entries:
        if e["result"] == "not-run" and e["id"] != PREFLIGHT_ID and e["reason"] != NOT_RUN_OPT_IN:
            bad(f"{e['id']}: not-run reason must be {NOT_RUN_OPT_IN!r}")

    if matrix is not None:
        data, order = matrix
        expected = [matrix_entry(data, PREFLIGHT_ID)] + select_entries(data, order)
        if [e["id"] for e in entries] != [m["id"] for m in expected]:
            bad("entries are not exactly make:release-preflight plus the matrix run-all.sh entries in run-all order")
        for e, m in zip(entries, expected):
            for key in ("category", "qa_category", "release_critical", "environment"):
                if e[key] != m[key]:
                    bad(f"{e['id']}: {key} {e[key]!r} != matrix {m[key]!r}")
            if e["opt_in"] != m.get("opt_in"):
                bad(f"{e['id']}: opt_in {e['opt_in']!r} != matrix {m.get('opt_in')!r}")
            if e["result"] == "not-run" and e["id"] != PREFLIGHT_ID and m["environment"] != "live-opt-in":
                bad(f"{e['id']}: only a live-opt-in entry can be not-run for an unset flag")


def evidence_of(e: dict, results: dict, preflight_note: str | None = None) -> str:
    if e["result"] == "not-run":
        return f"{e['reason']}: release-critical entry not executed, counted as fail"
    text = f"{e['log']} sha256:{e['log_sha256']}"
    meta = results["preflight_meta"]
    if e["id"] == PREFLIGHT_ID and isinstance(meta, dict):
        text += f" (preflight finished {meta['finished_utc']}, drift report {meta['drift_report']})"
        if preflight_note:
            text += f" {preflight_note}"
    if e["skip_seen"]:
        text += f" {SKIP_NOTE}"
    return text


def reported(e: dict) -> bool:
    """Executed entries, and release-critical entries that were not run (as fail)."""
    return e["result"] in ("pass", "fail") or e["release_critical"]


def build_qa_input(results: dict, preflight_note: str | None = None) -> dict:
    rev = results["release_rev"]
    checks = [{
        "name": e["id"], "category": e["qa_category"], "phase": PHASE, "owner": results["owner"],
        "evidence": evidence_of(e, results, preflight_note), "result": "fail" if e["result"] == "not-run" else e["result"],
    } for e in results["entries"] if reported(e)]
    return {"report": {"name": f"acceptance-{rev[:12]}", "type": "release", "commit": rev,
                       "report_date": results["finished_utc"][:10], "environment": results["environment"],
                       "owner": results["owner"]},
            "checks": checks}


def execution_exit(results: dict) -> int:
    failed = [e for e in results["entries"] if e["result"] != "pass" and e["release_critical"]]
    return EXIT_FAIL if failed else EXIT_PASS


def emit_report(results: dict, out: Path, preflight_note: str | None = None) -> int:
    """Write qa-input.json and qa-report.md via the generator, print both verdicts, return the exit code."""
    qa_input = build_qa_input(results, preflight_note)
    if not qa_input["checks"]:
        raise Unverifiable("no entry was executed, so there is no QA check to report")
    try:
        _, _, missing, ready = qa.validate_input(copy.deepcopy(qa_input))
        report = qa.render_report(copy.deepcopy(qa_input))
    except qa.ReportInputError as exc:
        raise Unverifiable(f"the QA generator rejected the generated input: {exc}") from exc
    try:
        write_json(out / "qa-input.json", qa_input)
        (out / "qa-report.md").write_text(report, encoding="utf-8")
    except OSError as exc:
        raise Unverifiable(f"cannot write the QA report into {out}: {exc}") from exc
    entries = results["entries"]
    count = {r: sum(1 for e in entries if e["result"] == r) for r in ("pass", "fail", "not-run")}
    code = execution_exit(results)
    say(f"qa input {out / 'qa-input.json'}")
    say(f"qa report {out / 'qa-report.md'}")
    print(f"EXECUTION: {count['pass']} pass, {count['fail']} fail, {count['not-run']} not-run")
    for e in entries:
        tag = "release-critical" if e["release_critical"] else "not release-critical"
        if e["result"] == "fail":
            print(f"  FAIL {e['id']} ({tag}): {e['reason']}")
        elif e["result"] == "not-run":
            extra = " - counted as a FAIL check" if e["release_critical"] else ""
            print(f"  NOT-RUN {e['id']} ({tag}): {e['reason']}{extra}")
    reasons = []
    if missing:
        reasons.append("missing categories (no executed check): " + ", ".join(missing))
    failed_checks = sum(1 for c in qa_input["checks"] if c["result"] == "fail")
    if failed_checks:
        reasons.append(f"{failed_checks} failed check(s)")
    verdict = "READY" if ready else "NOT READY"
    print(f"READINESS (generator verdict): {verdict}" + (f" - {'; '.join(reasons)}" if reasons and not ready else ""))
    if code == EXIT_PASS:
        print("ACCEPTANCE EXECUTION PASS (exit 0): every release-critical entry ran and passed")
    else:
        print("ACCEPTANCE EXECUTION FAIL (exit 1): a release-critical entry failed or was not run")
    return code


# --- run mode -------------------------------------------------------------------------------------

def resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else REPO_ROOT / p


def acceptance(rev: str, out_dir: str | None = None, owner: str | None = None, environment: str | None = None,
               preflight_meta: str | None = None, timeout: int = DEFAULT_TIMEOUT,
               run: Runner = preflight.default_runner, exec_test: TestExecutor = default_exec_test,
               matrix_loader: MatrixLoader = default_matrix_loader,
               now: Callable[[], dt.datetime] = utc_now, env: dict | None = None) -> int:
    env = dict(os.environ if env is None else env)
    started = now()
    say(f"1/7 RELEASE_REV format: {rev!r}")
    if not SHA_RE.fullmatch(rev or ""):
        return fail(EXIT_UNVERIFIABLE, "RELEASE_REV must be a full 40-hex lowercase commit SHA (no prefix, no ref name)")
    say("2/7 KUBECONFIG set")
    kubeconfig = env.get("KUBECONFIG") or ""
    if not kubeconfig.strip():
        return fail(EXIT_UNVERIFIABLE, "KUBECONFIG is unset or empty: the shared ~/.kube/config current-context changes "
                                       "often (AGENTS.md); point KUBECONFIG at an isolated copy of the target cluster")
    say("3/7 working tree clean and HEAD == RELEASE_REV")
    problem = preflight.tree_problem(rev, run)
    if problem:
        return fail(EXIT_UNVERIFIABLE, problem)
    if not (_is_int(timeout) and timeout > 0):
        return fail(EXIT_UNVERIFIABLE, f"timeout must be a positive whole number of seconds, got {timeout!r}")
    try:
        say(f"4/7 matrix {MATRIX} (its gate must pass) and tests/run-all.sh order")
        data, order = matrix_loader()
        selected = select_entries(data, order)
        pf_entry = matrix_entry(data, PREFLIGHT_ID)
        meta = meta_path = None
        say("5/7 preflight meta " + (preflight_meta if preflight_meta else "(not given: make:release-preflight not-run)"))
        if preflight_meta:
            meta_path = resolve(preflight_meta)
            meta, meta_sha = read_meta(meta_path)
    except Unverifiable as exc:
        return fail(EXIT_UNVERIFIABLE, str(exc))

    say(f"6/7 cluster identity (local kubeconfig reads, KUBECONFIG={kubeconfig})")
    identity = preflight.cluster_identity(run, env.get("KUBECTL") or "kubectl")
    if isinstance(identity, str):
        return fail(EXIT_UNVERIFIABLE, f"cannot read the cluster identity: {identity}")
    context, server = identity
    print(f"acceptance: context={context} server={server}", flush=True)

    out = resolve(out_dir) if out_dir else REPO_ROOT / DEFAULT_OUT / f"{rev[:12]}-{started.strftime('%Y%m%dT%H%M%SZ')}"
    say(f"7/7 output directory {out}")
    try:
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            return fail(EXIT_UNVERIFIABLE, f"output directory {out} exists and is not empty (no mixing with older evidence)")
        (out / "logs").mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot create output directory {out}: {exc}")

    results = {"schema": SCHEMA, "complete": False, "release_rev": rev, "kubeconfig": kubeconfig,
               "context": context, "server": server, "started_utc": iso(started), "finished_utc": iso(started),
               "owner": (owner or "").strip() or env.get("USER") or "unassigned",
               "environment": (environment or "").strip() or f"kube-context {context} ({server})",
               "timeout_seconds": timeout,
               "matrix": MATRIX, "tree_clean_after": False, "entries": [], "preflight_meta": None}

    def base(entry: dict) -> dict:
        return {"id": entry["id"], "category": entry["category"], "qa_category": entry["qa_category"],
                "release_critical": entry["release_critical"], "environment": entry["environment"],
                "opt_in": entry.get("opt_in"), "result": "not-run", "reason": "", "exit": None,
                "timed_out": False, "started_utc": None, "finished_utc": None, "duration_seconds": None,
                "log": None, "log_sha256": None, "skip_seen": False}

    def save() -> None:
        results["finished_utc"] = iso(now())
        write_json(out / "results.json", results)

    record = base(pf_entry)
    if meta is None:
        record["reason"] = NOT_RUN_PREFLIGHT
    else:
        record["result"], record["reason"] = preflight_verdict(meta, rev, context, server)
        record.update(preflight_entry_fields(meta))
        record["log"], record["log_sha256"] = str(meta_path), meta_sha
        drift_sha = drift_report_sha256(meta)
        results["preflight_meta"] = preflight_record(meta, str(meta_path), meta_sha, drift_sha)
        say(f"{PREFLIGHT_ID}: {record['result'].upper()} ({record['reason']})"
            + ("" if drift_sha else "; drift report file not found, its sha256 not recorded"))
    results["entries"].append(record)

    try:
        save()
        total = len(selected)
        for number, entry in enumerate(selected, 1):
            record = base(entry)
            results["entries"].append(record)
            flag = entry.get("opt_in")
            if entry["environment"] == "live-opt-in" and not opt_in_set(flag, env):
                record["reason"] = NOT_RUN_OPT_IN
                say(f"[{number}/{total}] {entry['id']}: {NOT_RUN_OPT_IN} ({flag})")
                save()
                continue
            log = out / "logs" / log_name(entry["id"])
            t0 = now()
            code = exec_test(["bash", entry["id"]], log, timeout, env)
            t1 = now()
            data_bytes = log.read_bytes() if log.exists() else b""
            if not log.exists():
                log.write_bytes(b"")
            record.update({
                "exit": code, "timed_out": code is None, "started_utc": iso(t0), "finished_utc": iso(t1),
                "duration_seconds": round((t1 - t0).total_seconds(), 3),
                "log": f"logs/{log.name}", "log_sha256": hashlib.sha256(data_bytes).hexdigest(),
                "skip_seen": bool(SKIP_RE.search(data_bytes)),
                "result": "pass" if code == 0 else "fail",
                "reason": f"timed out after {timeout}s" if code is None else f"exit {code}",
            })
            say(f"[{number}/{total}] {entry['id']}: {record['result'].upper()} ({record['reason']}, "
                f"{record['duration_seconds']}s{', SKIP seen' if record['skip_seen'] else ''})")
            save()
        problem = preflight.tree_problem(rev, run)
        results["tree_clean_after"] = problem is None
        if problem:
            print(f"acceptance: WARNING the tree changed during the run (recorded tree_clean_after=false): {problem}",
                  file=sys.stderr, flush=True)
        results["complete"] = True
        save()
    except OSError as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot write evidence into {out}: {exc}")
    say(f"results {out / 'results.json'}")
    try:
        return emit_report(results, out)
    except Unverifiable as exc:
        return fail(EXIT_UNVERIFIABLE, str(exc))


def from_results(path: str, out_dir: str | None = None, matrix_loader: MatrixLoader = default_matrix_loader) -> int:
    source = Path(path)
    try:
        results = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot read {source}: {exc}")
    try:
        validate_results(results, source.parent, matrix_loader())
        if results["schema"] == SCHEMA_V1:
            say(f"{source} is schema {SCHEMA_V1} (no drift report sha256 recorded)")
        note = verify_preflight_file(results)
        out = Path(out_dir) if out_dir else source.parent
        out.mkdir(parents=True, exist_ok=True)
        return emit_report(results, out, note)
    except Unverifiable as exc:
        return fail(EXIT_UNVERIFIABLE, str(exc))
    except OSError as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot write into {out_dir}: {exc}")


def main(argv: list[str] | None = None, run: Runner = preflight.default_runner,
         exec_test: TestExecutor = default_exec_test) -> int:
    ap = argparse.ArgumentParser(description="Release acceptance run (Issue #23): run the matrix run-all.sh entries "
                                             "against --rev and render the QA report; or --from-results to re-render",
                                 epilog="Exit 0: every release-critical entry ran and passed; 1: one failed or was not "
                                        "run; 2: unverifiable. Without --preflight-meta (PREFLIGHT_META) the exit is "
                                        "always 1: make:release-preflight is release-critical, so it counts as not "
                                        "run -> fail.",
                                 allow_abbrev=False)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--rev", help="full 40-hex lowercase SHA checked out and deployed (KUBECONFIG must be set)")
    mode.add_argument("--from-results", help="re-render qa-input.json/qa-report.md from a recorded results.json")
    ap.add_argument("--out-dir", default="", help=f"output directory (default {DEFAULT_OUT}/<sha12>-<UTC>/, "
                                                  "repo-relative; with --from-results the results.json directory)")
    ap.add_argument("--owner", default="", help="report/check owner (default $USER)")
    ap.add_argument("--environment", default="", help="report environment (default: kube context and server)")
    ap.add_argument("--preflight-meta", default="",
                    help="make release-preflight .meta.json for this rev and cluster; " + NO_PREFLIGHT_META_HELP)
    ap.add_argument("--timeout", default="", help=f"per-test timeout in seconds (default {DEFAULT_TIMEOUT})")
    args = ap.parse_args(argv)
    if args.from_results is not None:
        if args.owner or args.environment or args.preflight_meta or args.timeout:
            ap.error("--from-results takes only --out-dir")
        return from_results(args.from_results, args.out_dir or None)
    try:
        timeout = int(args.timeout, 10) if args.timeout.strip() else DEFAULT_TIMEOUT
    except ValueError:
        return fail(EXIT_UNVERIFIABLE, f"ACCEPTANCE_TIMEOUT must be a whole number of seconds, got {args.timeout!r}")
    return acceptance(args.rev, args.out_dir or None, args.owner, args.environment, args.preflight_meta or None,
                      timeout, run, exec_test)


if __name__ == "__main__":
    sys.exit(main())
