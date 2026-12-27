#!/usr/bin/env python3
"""Offline fixtures for scripts/ops/access_trace.py and access_trace_live.py (Issue #9).

The log lines mirror the shapes of OPA decision logs, the APISIX access_log_format in
apisix-gateway.yaml and Lakekeeper v0.15.1 audit records. No cluster access.
"""
import base64
import contextlib
import copy
import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts/ops"), str(ROOT / "scripts/common")]
import access_trace as trace  # noqa: E402
import access_trace_live as live  # noqa: E402

T0 = datetime(2026, 12, 24, 1, 0, 0, tzinfo=timezone.utc)
ALLOWED = "20261224_010001_00001_aaaaa"
DENIED = "20261224_010002_00002_aaaaa"
OTHER = "20261224_010001_00009_aaaaa"
SID = "Zm9vYmFyc2Vzc2lvbmlk0001"
HOST = "trino.local.beluga.internal"


def stamp(seconds):
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def opa(query, operation, result, table=None, user="beluga-analyst", number=1, seconds=1,
        path="trino/allow"):
    action = {"operation": operation}
    if table:
        catalog, schema, name = table.split(".")
        action["resource"] = {"table": {"catalogName": catalog, "schemaName": schema,
                                        "tableName": name, "columns": ["secretcolumn"]}}
    context = {"identity": {"user": user, "groups": ["analysts"]}}
    if query:
        context["queryId"] = query
    record = {"decision_id": "d-%s-%d" % (operation, number), "msg": "Decision Log", "path": path,
              "input": {"action": action, "context": context}, "time": stamp(seconds)}
    if result is not None:
        record["result"] = result
    return json.dumps(record)


def gateway(query, rid="0" * 32, status=200, seconds=1, host=HOST):
    when = (T0 + timedelta(seconds=seconds)).strftime("%d/%b/%Y:%H:%M:%S +0000")
    return ('10.42.0.7 - - [%s] %s "GET /v1/statement/executing/%s/slugsecret/0 HTTP/1.1" %d 512 0.012 %s'
            % (when, host, query, status, rid))


def lakekeeper(seconds=2, principal="oidc~service-account-trino"):
    return json.dumps({"event_source": "audit", "request_id": "req-1", "time": stamp(seconds),
                       "actor": {"actor_type": "principal", "principal": principal},
                       "actions": [{"action_name": "read_data"}], "decision": "allowed",
                       "entities": [{"entity_type": "table"}], "target": "lakekeeper::audit"})


OPA_GOOD = [
    opa(ALLOWED, "ExecuteQuery", True),
    opa(ALLOWED, "SelectFromColumns", True, "iceberg.lake.orders", number=2),
    opa(ALLOWED, "GetColumnMask", None, "iceberg.lake.orders", number=3, path="trino/columnMask"),
    opa(DENIED, "ExecuteQuery", True, number=4, seconds=2),
    opa(DENIED, "SelectFromColumns", False, "iceberg.lake.customers", number=5, seconds=2),
    opa(None, "ExecuteQuery", True, number=6),
]
GATEWAY_GOOD = [gateway(ALLOWED, "a" * 32), gateway(DENIED, "b" * 32, seconds=2)]
EVENT = {"time_ms": int(T0.timestamp() * 1000), "type": "LOGIN", "client": "trino", "session": SID,
         "error": None, "user": "beluga-analyst"}


def evidence(**changes):
    value = {"opa": list(OPA_GOOD), "gateway": list(GATEWAY_GOOD), "lakekeeper": [lakekeeper()],
             "events": [dict(EVENT)], "sid": SID, "user": "beluga-analyst", "host": HOST,
             "window": (T0 - timedelta(seconds=5), T0 + timedelta(seconds=10)),
             "queries": [{"kind": "allowed", "id": ALLOWED, "table": "iceberg.lake.orders", "error": None},
                         {"kind": "denied", "id": DENIED, "table": "iceberg.lake.customers",
                          "error": "PERMISSION_DENIED"}]}
    value.update(changes)
    return value


class EvaluateTests(unittest.TestCase):
    def failures(self, **changes):
        return "\n".join(trace.evaluate(evidence(**changes))[0])

    def test_allowed_and_denied_pass_and_report_is_redacted(self):
        failures, result = trace.evaluate(evidence())
        self.assertEqual(failures, [])
        report = trace.render(result)
        for text in (ALLOWED, DENIED, SID, "a" * 32, "iceberg.lake.customers", "SelectFromColumns",
                     "deny", "allow", "NOT linked to the user", "d-SelectFromColumns-5"):
            self.assertIn(text, report)
        for text in ("slugsecret", "secretcolumn", "10.42.0.7", "Decision Log"):
            self.assertNotIn(text, report)

    def test_missing_opa_lines_fail(self):
        text = self.failures(opa=[])
        self.assertIn("allowed: no OPA decision", text)
        self.assertIn("denied: no OPA decision", text)

    def test_allow_chain_without_table_select_fails(self):
        self.assertIn("allowed: no allow decision for SelectFromColumns",
                      self.failures(opa=[l for l in OPA_GOOD if "d-SelectFromColumns-2" not in l]))

    def test_missing_gateway_lines_fail(self):
        text = self.failures(gateway=[gateway(ALLOWED)])
        self.assertIn("denied: no gateway access line", text)
        self.assertNotIn("allowed: no gateway", text)

    def test_other_users_concurrent_query_is_not_counted(self):
        other_opa = OPA_GOOD + [opa(OTHER, "SelectFromColumns", False, "iceberg.lake.customers", user="eve")]
        failures, result = trace.evaluate(evidence(opa=other_opa, gateway=GATEWAY_GOOD + [gateway(OTHER)]))
        self.assertEqual(failures, [])
        self.assertNotIn(OTHER, trace.render(result))
        # the other user's lines never stand in for ours
        text = self.failures(opa=[opa(OTHER, "SelectFromColumns", True, "iceberg.lake.orders")],
                             gateway=[gateway(OTHER)])
        self.assertIn("allowed: no OPA decision", text)
        self.assertIn("allowed: no gateway access line", text)

    def test_other_identity_on_our_query_id_fails(self):
        self.assertIn("identity", self.failures(
            opa=OPA_GOOD + [opa(ALLOWED, "AccessCatalog", True, user="eve")]))

    def test_malformed_lines(self):
        self.assertEqual(self.failures(opa=OPA_GOOD + ["not json", "{"],
                                       gateway=GATEWAY_GOOD + ["garbage",
                                       "2026/12/24 01:00:01 [warn] request: \"GET /v1/statement/%s\"" % ALLOWED]), "")
        self.assertIn("OPA line naming query", self.failures(opa=OPA_GOOD + ['{"queryId":"%s"' % ALLOWED]))
        broken = json.loads(OPA_GOOD[1])
        del broken["time"]
        self.assertIn("field time", self.failures(opa=OPA_GOOD + [json.dumps(broken)]))
        self.assertIn("field result", self.failures(opa=OPA_GOOD + [opa(ALLOWED, "X", None)]))
        self.assertIn("gateway line naming query", self.failures(
            gateway=GATEWAY_GOOD + [gateway(ALLOWED).rsplit(" ", 1)[0]]))
        self.assertIn("Lakekeeper audit line", self.failures(lakekeeper=['{"event_source":"audit",']))

    def test_denied_query_wrongly_allowed_fails(self):
        allowed = [l.replace('"result": false', '"result": true') for l in OPA_GOOD]
        self.assertIn("denied: no deny decision", self.failures(opa=allowed))
        queries = copy.deepcopy(evidence()["queries"])
        queries[1]["error"] = None
        self.assertIn("denied: Trino error", self.failures(queries=queries))

    def test_deny_inside_allowed_query_fails(self):
        self.assertIn("allowed: unexpected deny", self.failures(
            opa=OPA_GOOD + [opa(ALLOWED, "AccessCatalog", False)]))

    def test_login_event_and_session(self):
        self.assertIn("no Keycloak LOGIN", self.failures(events=[]))
        self.assertIn("session", self.failures(events=[dict(EVENT, session="other")]))
        self.assertIn("user", self.failures(events=[dict(EVENT, user="eve")]))
        self.assertIn("error", self.failures(events=[dict(EVENT, error="invalid_user_credentials")]))

    def test_time_outside_window_fails(self):
        self.assertIn("outside", self.failures(gateway=GATEWAY_GOOD + [gateway(ALLOWED, "c" * 32, seconds=600)]))
        self.assertIn("outside", self.failures(events=[dict(EVENT, time_ms=EVENT["time_ms"] - 600000)]))


    def test_lakekeeper_context_is_limited_to_the_queries(self):
        records = [lakekeeper(-24), lakekeeper(0), lakekeeper(3), lakekeeper(8)]
        failures, result = trace.evaluate(evidence(lakekeeper=records))
        self.assertEqual(failures, [])
        # fixture evidence spans +1s..+2s, tolerance 2s: -24 and +8 are unrelated traffic
        self.assertEqual([r["time"].second for r in result["context"]], [0, 3])
        self.assertIn("2026-12-24T00:59:59.000Z..2026-12-24T01:00:04.123Z", trace.render(result))
        empty = trace.evaluate(evidence(lakekeeper=records, opa=[], gateway=[]))[1]
        self.assertEqual(empty["context"], [])

    def test_column_mask_resource_and_lakekeeper_entity_are_named(self):
        mask = json.loads(opa(ALLOWED, "GetColumnMask", None, number=9, path="trino/columnMask"))
        mask["input"]["action"]["resource"] = {"column": {
            "catalogName": "iceberg", "schemaName": "lake", "tableName": "orders",
            "columnName": "order_id", "columnType": "bigint"}}
        denied = json.loads(lakekeeper())
        denied.update(decision="denied", failure_reason="cannot_see_resource",
                      entities=[{"entity_type": "view", "view": "lake.orders"}])
        report = trace.render(trace.evaluate(evidence(
            opa=OPA_GOOD + [json.dumps(mask)], lakekeeper=[json.dumps(denied)]))[1])
        self.assertIn("resource=iceberg.lake.orders.order_id", report)
        self.assertNotIn("resource=column", report)
        self.assertIn("entity=view:lake.orders", report)
        self.assertIn("result=denied reason=cannot_see_resource", report)


class SourceTests(unittest.TestCase):
    marker = stamp(-100) + " start"

    def test_lakekeeper_user_and_role_names_are_not_printed(self):
        record = json.loads(lakekeeper())
        record["entities"] = [{"entity_type": "user", "user": "oidc~alice@example.com"},
                              {"entity_type": "role", "role": "alice-role"},
                              {"entity_type": "table", "table": "orders"}]
        report = trace.render(trace.evaluate(evidence(lakekeeper=[json.dumps(record)]))[1])
        self.assertNotIn("alice", report)
        self.assertIn("entity=user,role,table:orders", report)

    def test_intact_source(self):
        pods = {"opa-1": ("uid", 0)}
        self.assertEqual(trace.check_source("opa", pods, dict(pods), {"opa-1": self.marker},
                                            {"opa-1": self.marker + "\n" + stamp(1) + " x"}), [])

    def test_restart_rotation_and_empty(self):
        pods = {"opa-1": ("uid", 0)}
        logs = {"opa-1": stamp(1) + " x"}
        self.assertIn("restarted or replaced", trace.check_source(
            "opa", pods, {"opa-1": ("uid", 1)}, {"opa-1": self.marker}, logs)[0])
        self.assertIn("rotated", trace.check_source("opa", pods, pods, {"opa-1": self.marker}, logs)[0])
        self.assertIn("no log line", trace.check_source("opa", pods, pods, {"opa-1": ""}, logs)[0])
        self.assertIn("no pod", trace.check_source("opa", {}, {}, {}, {})[0])

    def test_kubelet_timestamps_are_stripped_and_offsets_parsed(self):
        self.assertEqual(trace.strip_timestamps(stamp(1) + " a b\n" + stamp(2) + " c"), ["a b", "c"])
        self.assertEqual(trace.parse_time("2026-12-24T10:00:00.5+09:00"), T0 + timedelta(seconds=0.5))


class FakeCluster:
    """Stands in for kubectl and the two HTTPS endpoints of access_trace_live."""

    def __init__(self, restart=False):
        self.restart, self.queried, self.now = restart, False, datetime.now(timezone.utc)

    def ts(self, offset=0):
        return (self.now + timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def kubectl(self, *args, input=None, timeout=60):
        joined = " ".join(args)
        if "secret" in args:
            return json.dumps({"data": {k: base64.b64encode(b"value").decode() for k in
                                        ("ca.crt", "user-password-analyst", "trino")}})
        if "exec" in args:
            assert SID in input and "READ ONLY" in input and SID not in joined
            return json.dumps(dict(EVENT, time_ms=int(self.now.timestamp() * 1000))) + "\n"
        if "cluster.postgresql.cnpg.io" in args:
            return "postgres-main-1"
        if "deployment" in args and "keycloak" in args:
            return "jdbc:postgresql://postgres-main-rw.database.svc.cluster.local:5432/keycloak"
        if "deployment" in args:
            return json.dumps({"app": args[args.index("deployment") + 1]})
        if "pods" in args:
            app = args[args.index("-l") + 1].split("=")[1]
            count = 1 if self.restart and self.queried and app == "opa" else 0
            return json.dumps({"items": [{"metadata": {"name": app + "-1", "uid": "u"},
                               "status": {"containerStatuses": [{"name": app, "restartCount": count}]}}]})
        marker = self.ts(-60) + " startup"
        if "--tail=1" in args:
            return marker + "\n"
        lines = []
        if "opa-1" in args:
            lines = OPA_GOOD
        elif "apisix-1" in args:
            lines = GATEWAY_GOOD
        elif "lakekeeper-1" in args:
            lines = [lakekeeper()]
        out = [marker]
        for line in lines:  # rebase fixture times onto the current clock
            line = line.replace(T0.strftime("%d/%b/%Y:%H:%M:%S"), self.now.strftime("%d/%b/%Y:%H:%M:%S"))
            line = line.replace(stamp(1), self.ts()).replace(stamp(2), self.ts())
            line = line.replace((T0 + timedelta(seconds=1)).strftime("%d/%b/%Y:%H:%M:%S"),
                                self.now.strftime("%d/%b/%Y:%H:%M:%S"))
            line = line.replace((T0 + timedelta(seconds=2)).strftime("%d/%b/%Y:%H:%M:%S"),
                                self.now.strftime("%d/%b/%Y:%H:%M:%S"))
            out.append(self.ts() + " " + line)
        return "\n".join(out) + "\n"

    def token(self, url, form, context=None):
        payload = base64.urlsafe_b64encode(json.dumps({"sid": SID}).encode()).decode().rstrip("=")
        return "h." + payload + ".s"

    def query(self, base, headers, context, sql):
        self.queried = True
        if "customers" in sql:
            return DENIED, "PERMISSION_DENIED"
        return ALLOWED, None


class LiveOrchestrationTests(unittest.TestCase):
    def run_live(self, cluster):
        saved = live.kubectl, live.request_token, live.run_query, live.ssl_context
        live.kubectl, live.request_token = cluster.kubectl, cluster.token
        live.run_query, live.ssl_context = cluster.query, lambda pem: None
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = live.main({"TRACE_LOG_WAIT": "0"})
        finally:
            live.kubectl, live.request_token, live.run_query, live.ssl_context = saved
        return code, out.getvalue() + err.getvalue()

    def test_pass(self):
        code, output = self.run_live(FakeCluster())
        self.assertEqual(code, 0, output)
        self.assertIn("PASS", output)
        self.assertNotIn("value", output.replace("values", ""))

    def test_restarted_pod_fails(self):
        code, output = self.run_live(FakeCluster(restart=True))
        self.assertEqual(code, 1, output)
        self.assertIn("opa: pod restarted or replaced", output)


if __name__ == "__main__":
    unittest.main()
