#!/usr/bin/env python3
"""LIVE, read-only: bound the latency of a few Trino queries as beluga-analyst (Issue #23).

Run through tests/56-query-latency.sh, which isolates the kubeconfig. Queries go through the real
gateway entry points. Warm-up runs are excluded, then the queries are sampled round-robin, one at
a time (this is not a load test). Limits and sampling come from configs/query-latency-thresholds.json.
The report is one JSON object; result rows, tokens and secrets are never printed.

Exit: 0 within limits, 1 a limit was exceeded or a query failed, 2 cannot measure.
"""
import http.client
import json
import math
import os
import ssl
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "common")]
from access_trace_live import TraceError, pin_gateway, secret  # noqa: E402
from live_checks import query, request_token  # noqa: E402

THRESHOLDS = Path(__file__).resolve().parents[2] / "configs" / "query-latency-thresholds.json"
USER = "beluga-analyst"
QUERIES = {
    "trivial": "SELECT 1",
    "orders_point": "SELECT order_id, status, total_amount FROM iceberg.lake.orders WHERE order_id = 1",
    "orders_aggregate": "SELECT status, count(*), sum(total_amount) FROM iceberg.lake.orders GROUP BY status",
    "gold_daily_revenue": "SELECT order_date, order_count, completed_revenue "
                          "FROM iceberg.gold_shop.daily_revenue ORDER BY order_date DESC LIMIT 30",
}
# Data size is recorded with every run because the limits were measured at a given size.
TABLES = ("iceberg.lake.orders", "iceberg.gold_shop.daily_revenue")


class CannotMeasure(RuntimeError):
    pass


class QueryFailed(RuntimeError):
    pass


def load_thresholds(path=THRESHOLDS):
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        numbers = [config[key] for key in
                   ("warmup", "samples", "min_samples", "budget_seconds", "query_timeout_seconds")]
        limits = config["limits_ms"]
        if not isinstance(config["profile"], str):
            raise ValueError("profile must be a string")
        if set(limits) != set(QUERIES):
            raise ValueError("limits_ms must name exactly the queries: %s" % ", ".join(sorted(QUERIES)))
        numbers += [limits[name][key] for name in limits for key in ("median", "p95")]
        if any(type(value) not in (int, float) or not 0 < value < math.inf for value in numbers):
            raise ValueError("every number must be positive and finite")
        if not all(type(config[key]) is int for key in ("warmup", "samples", "min_samples")):
            raise ValueError("warmup, samples and min_samples must be integers")
        if config["min_samples"] > config["samples"]:
            raise ValueError("min_samples exceeds samples")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise CannotMeasure("thresholds file is unusable: %s" % error)
    return config


def p95(values):
    """Nearest-rank 95th percentile."""
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def measure(run, config, clock=time.monotonic):
    """Return {name: {"ms": [measured samples], "error": str or None}}. run(sql) raises QueryFailed."""
    samples = {name: {"ms": [], "error": None} for name in QUERIES}
    deadline = clock() + config["budget_seconds"]
    for round_number in range(config["warmup"] + config["samples"]):
        for name, sql in QUERIES.items():
            if samples[name]["error"]:
                continue
            if clock() >= deadline:
                return samples
            start = clock()
            try:
                run(sql)
            except QueryFailed as error:
                samples[name]["error"] = str(error)
                continue
            if round_number >= config["warmup"]:
                samples[name]["ms"].append((clock() - start) * 1000)
    return samples


def judge(samples, config):
    """Return (exit code, {name: report}). A failure or breach (1) outranks too few samples (2)."""
    report, verdicts = {}, set()
    for name, sample in samples.items():
        values, limits = sample["ms"], config["limits_ms"][name]
        entry = {"count": len(values), "median_ms": None, "p95_ms": None, "max_ms": None,
                 "limit_median_ms": limits["median"], "limit_p95_ms": limits["p95"]}
        breaches = []
        if values:
            measured = {"median": statistics.median(values), "p95": p95(values)}
            entry.update(median_ms=round(measured["median"], 1), p95_ms=round(measured["p95"], 1),
                         max_ms=round(max(values), 1))
            # With few samples only the median says something: a p95 of 3 values is just the maximum.
            judged = ("median", "p95") if len(values) >= config["min_samples"] else ("median",)
            breaches = [key for key in judged if measured[key] > limits[key]]
        if sample["error"]:
            entry.update(status="query-failed", error=sample["error"])
        elif breaches:
            entry.update(status="over-limit", over=breaches)
        elif len(values) < config["min_samples"]:
            entry["status"] = "too-few-samples"
        else:
            entry["status"] = "pass"
        verdicts.add(entry["status"])
        report[name] = entry
    if verdicts & {"query-failed", "over-limit"}:
        return 1, report
    return (2 if "too-few-samples" in verdicts else 0), report


def connect(env, timeout):
    """Log in as the analyst through the gateway and return run(sql) -> rows."""
    domain = env.get("BASE_DOMAIN", "local.beluga.internal")
    if env.get("BELUGA_GATEWAY_IP"):
        pin_gateway(domain, env["BELUGA_GATEWAY_IP"])
    try:
        context = ssl.create_default_context(cadata=secret("cert-manager", "beluga-internal-ca-secret", "ca.crt"))
        form = {"client_id": "trino", "client_secret": secret("iam", "keycloak-client-secrets", "trino"),
                "grant_type": "password", "username": USER, "scope": "openid",
                "password": secret("platform-system", "beluga-credentials", "user-password-analyst")}
        token = request_token("https://sso.%s/realms/beluga/protocol/openid-connect/token" % domain, form, context)
    except (TraceError, subprocess.SubprocessError, http.client.HTTPException, OSError, ValueError,
            KeyError) as error:
        # The exception text can carry command output or URLs: print the class only.
        raise CannotMeasure("cannot read the secrets or log in (%s)" % type(error).__name__)
    headers = {"Authorization": "Bearer " + token, "X-Trino-User": USER}

    def run(sql):
        try:
            rows, error = query("https://trino." + domain, headers, context, sql, timeout=timeout)
        # OSError covers HTTP status, TLS and timeouts; a cut-off response (IncompleteRead) is an
        # HTTPException only.
        except (http.client.HTTPException, OSError, ValueError, KeyError) as failure:
            raise QueryFailed(type(failure).__name__)
        if error:
            raise QueryFailed(error.get("errorName") or "UNKNOWN")
        return rows

    return run


def table_rows(run):
    """{table: row count, or None when its count query failed}."""
    counts = {}
    for table in TABLES:
        try:
            counts[table] = run("SELECT count(*) FROM " + table)[0][0]
        except QueryFailed as error:
            # The table name is a constant of this file and the error is a name or class only.
            print("FAIL: row count of %s failed (%s)" % (table, error), file=sys.stderr)
            counts[table] = None
            continue
        if not counts[table]:
            raise CannotMeasure("%s is empty; a latency over no data proves nothing" % table)
    return counts


def main(env=None, connector=connect, thresholds=THRESHOLDS, clock=time.monotonic):
    env = os.environ if env is None else env
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        config = load_thresholds(thresholds)
        run = connector(env, config["query_timeout_seconds"])
        rows = table_rows(run)
        code, report = judge(measure(run, config, clock), config)
    except CannotMeasure as error:
        print("CANNOT MEASURE: %s" % error, file=sys.stderr)
        return 2
    if None in rows.values():
        code = 1
    print(json.dumps({"started_utc": started, "profile": config["profile"], "user": USER, "warmup": config["warmup"],
                      "rows": rows, "queries": report}, indent=2))
    label = {0: "PASS: every query is within its limits",
             1: "FAIL: a query failed or exceeded its limit",
             2: "CANNOT MEASURE: too few samples within the time budget"}[code]
    print(label, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
