#!/usr/bin/env python3
"""Offline behaviour and render contract of the Flink HA handle guard (issue #412, D-FHA-1)."""
import base64
import contextlib
import http.server
import importlib.util
import io
import json
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
SCRIPT = CHART / "files/flink-ha-handle-guard.py"
spec = importlib.util.spec_from_file_location("flink_ha_handle_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

CLUSTER = "flink-cluster"
HA_DIR = "s3://beluga-lake/flink-system/ha/flink-cluster"
JOB = "1f34e0c77fd06beec335b23ec5ef508c"
JOB2 = "8f4cf3a7468499fee3ea970a0e8d9a92"
KEY = "checkpointID-0000000000000000042"
BACKUP = "flink-cluster-ha-guard-backup"
ENV = {"CLUSTER_ID": CLUSTER, "HA_DIR": HA_DIR, "NAMESPACE": "streaming", "GUARD_MODE": "repair",
       "GUARD_GRACE_SECONDS": "60", "GUARD_STARTUP_WAIT_SECONDS": "120", "GUARD_PROBE_INTERVAL_SECONDS": "15"}
OK = {"completedCheckpointabc123": guard.READABLE, "submittedJobGraphdef456": guard.READABLE}
LOST = {"completedCheckpointabc123": guard.BROKEN, "submittedJobGraphdef456": guard.READABLE}

# A real value read from a live `flink-cluster-<jobid>-config-map` on 2026-11-30 (Flink 1.20,
# Kubernetes HA). It holds class names and the object path only.
LIVE_HANDLE = (
    "rO0ABXNyAGNvcmcuYXBhY2hlLmZsaW5rLmt1YmVybmV0ZXMuaGlnaGF2YWlsYWJpbGl0eS5LdWJlcm5ldGVzU3RhdGVIYW5kbGVTdG9yZSRT"
    "dGF0ZUhhbmRsZVdpdGhEZWxldGVNYXJrZXIbrUSA74YNfAIAAloAEW1hcmtlZEZvckRlbGV0aW9uTAAFaW5uZXJ0ADdMb3JnL2FwYWNoZS9m"
    "bGluay9ydW50aW1lL3N0YXRlL1JldHJpZXZhYmxlU3RhdGVIYW5kbGU7eHAAc3IAO29yZy5hcGFjaGUuZmxpbmsucnVudGltZS5zdGF0ZS5S"
    "ZXRyaWV2YWJsZVN0cmVhbVN0YXRlSGFuZGxlAAEeGPFVlysCAAFMABh3cmFwcGVkU3RyZWFtU3RhdGVIYW5kbGV0ADJMb3JnL2FwYWNoZS9m"
    "bGluay9ydW50aW1lL3N0YXRlL1N0cmVhbVN0YXRlSGFuZGxlO3hwc3IAOW9yZy5hcGFjaGUuZmxpbmsucnVudGltZS5zdGF0ZS5maWxlc3lz"
    "dGVtLkZpbGVTdGF0ZUhhbmRsZQTcddhivRuzAgACSgAJc3RhdGVTaXplTAAIZmlsZVBhdGh0AB9Mb3JnL2FwYWNoZS9mbGluay9jb3JlL2Zz"
    "L1BhdGg7eHAAAAAAAABKEHNyAB1vcmcuYXBhY2hlLmZsaW5rLmNvcmUuZnMuUGF0aAAAAAAAAAABAgABTAADdXJpdAAOTGphdmEvbmV0L1VS"
    "STt4cHNyAAxqYXZhLm5ldC5VUkmsAXguQ55JqwMAAUwABnN0cmluZ3QAEkxqYXZhL2xhbmcvU3RyaW5nO3hwdABOczM6Ly9iZWx1Z2EtbGFr"
    "ZS9mbGluay1zeXN0ZW0vaGEvZmxpbmstY2x1c3Rlci9jb21wbGV0ZWRDaGVja3BvaW50NDNmNDM2ZTBkODA2eA=="
)


def handle(uri):
    """Shape of a serialized state handle: bytes, a length-prefixed UTF path, more bytes."""
    raw = b"\xac\xed\x00\x05sr\x00\x10" + len(uri).to_bytes(2, "big") + uri.encode() + b"x\x00\x01"
    return base64.b64encode(raw).decode()


def job_cm(job, key, name):
    return {"metadata": {"name": f"{CLUSTER}-{job}-config-map"},
            "data": {key: handle(f"{HA_DIR}/completedCheckpoint{name}"), "counter": "43"}}


def cluster_cm(graph=True, key="jobGraph", kind="submittedJobGraph"):
    data = {"org.apache.flink.k8s.leader.dispatcher": "x"}
    if graph:
        data[f"{key}-{JOB}"] = handle(f"{HA_DIR}/{kind}def456")
    return {"metadata": {"name": f"{CLUSTER}-cluster-config-map"}, "data": data}


def configmaps(graph=True):
    return [job_cm(JOB, KEY, "abc123"), cluster_cm(graph)]


class FakeKube:
    def __init__(self, items, list_failures=0):
        self.items, self.calls, self.list_failures = items, [], list_failures

    def ha_configmaps(self, cluster):
        if self.list_failures:
            self.list_failures -= 1
            raise OSError("api down")
        return self.items

    def backup(self, name, cluster, entries, now):
        self.calls.append(("backup", name, entries))

    def remove_key(self, name, key, value):
        self.calls.append(("remove", name, key, value))


class FakeS3:
    """Verdict per object name; a list is consumed one probe at a time (last value repeats)."""

    def __init__(self, verdicts, clock=None, cost=0.0):
        self.verdicts, self.probes, self.clock, self.cost = dict(verdicts), [], clock, cost

    def probe(self, bucket, key):
        self.probes.append(key)
        if self.clock:
            self.clock.now += self.cost
        value = self.verdicts[key.rsplit("/", 1)[1]]
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        return value, "test"


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


def run(verdicts, items=None, kube=None, cost=0.0, **env):
    clock = Clock()
    kube = kube or FakeKube(items or configmaps())
    s3 = FakeS3(verdicts, clock, cost)
    removed = guard.run({**ENV, **env}, kube, s3, clock.sleep, clock)
    return removed, kube, s3, clock


class HandleParsingTest(unittest.TestCase):
    def test_extracts_the_length_prefixed_uri(self):
        uri = f"{HA_DIR}/completedCheckpoint4394fabc014b"
        self.assertEqual(guard.handle_path(handle(uri)), uri)

    def test_parses_a_real_flink_handle(self):
        uri = guard.handle_path(LIVE_HANDLE)
        self.assertEqual(uri, f"{HA_DIR}/completedCheckpoint43f436e0d806")
        self.assertEqual(guard.object_key(uri, HA_DIR, "completedCheckpoint"),
                         ("beluga-lake", "flink-system/ha/flink-cluster/completedCheckpoint43f436e0d806"))

    def test_rejects_garbage_and_ambiguous_handles(self):
        self.assertIsNone(guard.handle_path("not base64 !!"))
        self.assertIsNone(guard.handle_path(base64.b64encode(b"no uri here").decode()))
        two = base64.b64encode(base64.b64decode(handle("s3://a/b")) + base64.b64decode(handle("s3://c/d"))).decode()
        self.assertIsNone(guard.handle_path(two))

    def test_only_objects_directly_under_the_ha_dir_are_accepted(self):
        ok = guard.object_key(f"{HA_DIR}/completedCheckpointabc123", HA_DIR, "completedCheckpoint")
        self.assertEqual(ok, ("beluga-lake", "flink-system/ha/flink-cluster/completedCheckpointabc123"))
        self.assertEqual(guard.object_key("s3a://beluga-lake/flink-system/ha/flink-cluster/completedCheckpointab",
                                          HA_DIR, "completedCheckpoint")[0], "beluga-lake")
        for bad in ("s3://other/flink-system/ha/flink-cluster/completedCheckpointabc",
                    f"{HA_DIR}/sub/completedCheckpointabc", f"{HA_DIR}/submittedJobGraphabc",
                    f"{HA_DIR}/completedCheckpointabc/../x", ""):
            self.assertIsNone(guard.object_key(bad, HA_DIR, "completedCheckpoint"), bad)


class DecisionTest(unittest.TestCase):
    def test_readable_handles_are_left_alone_without_waiting(self):
        removed, kube, _, clock = run(OK)
        self.assertEqual((removed, kube.calls, clock.now), ([], [], 0.0))

    def test_persistently_broken_handle_is_backed_up_then_removed(self):
        removed, kube, _, clock = run(LOST)
        cm = f"{CLUSTER}-{JOB}-config-map"
        self.assertEqual(removed, [f"{cm}/{KEY}"])
        self.assertEqual([call[0] for call in kube.calls], ["backup", "remove"])
        self.assertEqual(kube.calls[0][1], BACKUP)
        (backup_key, backup_value), = kube.calls[0][2].items()
        self.assertTrue(backup_key.endswith(f".{JOB}.{KEY}"))
        self.assertEqual(kube.calls[1], ("remove", cm, KEY, backup_value))
        self.assertGreaterEqual(clock.now, 60.0)

    def test_default_mode_is_report_and_never_mutates(self):
        env = {key: value for key, value in ENV.items() if key != "GUARD_MODE"}
        for mode_env in (env, {**env, "GUARD_MODE": "report"}):
            clock, kube = Clock(), FakeKube(configmaps())
            removed = guard.run(mode_env, kube, FakeS3(LOST), clock.sleep, clock)
            self.assertEqual((removed, kube.calls), ([], []))
            self.assertGreaterEqual(clock.now, 60.0)

    def test_report_mode_logs_the_exact_recovery_command(self):
        entry = {"configmap": f"{CLUSTER}-{JOB}-config-map", "key": KEY, "cluster": CLUSTER}
        self.assertEqual(
            guard.recovery_command("streaming", entry),
            f"kubectl -n streaming patch configmap {CLUSTER}-{JOB}-config-map --type=json "
            f"-p='[{{\"op\":\"remove\",\"path\":\"/data/{KEY}\"}}]' && "
            "kubectl -n streaming delete pod -l app=flink-cluster,component=jobmanager")

    def test_off_mode_does_nothing(self):
        removed, kube, s3, _ = run({}, GUARD_MODE="off")
        self.assertEqual((removed, kube.calls, s3.probes), ([], [], []))

    def test_handle_that_recovers_during_the_grace_period_is_kept(self):
        removed, kube, _, _ = run({"completedCheckpointabc123": [guard.BROKEN, guard.BROKEN, guard.READABLE],
                                   "submittedJobGraphdef456": guard.READABLE})
        self.assertEqual((removed, kube.calls), ([], []))

    def test_two_suspects_one_recovering_removes_only_the_other(self):
        items = [job_cm(JOB, KEY, "abc123"), job_cm(JOB2, "checkpointID-0000000000000000043", "fed987"),
                 cluster_cm()]
        removed, kube, _, _ = run({**LOST, "completedCheckpointfed987": [guard.BROKEN, guard.BROKEN, guard.READABLE]},
                                  items)
        self.assertEqual(removed, [f"{CLUSTER}-{JOB}-config-map/{KEY}"])
        self.assertEqual([call[0] for call in kube.calls], ["backup", "remove"])

    def test_grace_has_a_lower_bound(self):
        _, _, _, clock = run(LOST, GUARD_GRACE_SECONDS="1")
        self.assertGreaterEqual(clock.now, guard.MIN_GRACE_SECONDS)

    def test_control_read_failing_during_the_grace_period_blocks_removal(self):
        for control in ([guard.READABLE, guard.READABLE, guard.UNKNOWN],
                        [guard.READABLE, guard.READABLE, guard.BROKEN]):
            removed, kube, _, _ = run({"completedCheckpointabc123": guard.BROKEN,
                                       "submittedJobGraphdef456": control})
            self.assertEqual((removed, kube.calls), ([], []), control)

    def test_missing_control_object_blocks_removal(self):
        removed, kube, _, _ = run({"completedCheckpointabc123": guard.BROKEN}, configmaps(graph=False))
        self.assertEqual((removed, kube.calls), ([], []))

    def test_unknown_verdict_and_foreign_handles_are_left_alone(self):
        removed, kube, _, _ = run({"completedCheckpointabc123": guard.UNKNOWN,
                                   "submittedJobGraphdef456": guard.READABLE})
        self.assertEqual((removed, kube.calls), ([], []))
        foreign = [{"metadata": {"name": f"{CLUSTER}-{JOB}-config-map"},
                    "data": {KEY: handle("s3://elsewhere/completedCheckpointabc123")}}, cluster_cm()]
        removed, kube, s3, _ = run({}, foreign)
        self.assertEqual((removed, kube.calls, s3.probes), ([], [], []))

    def test_main_exits_zero_when_the_guard_itself_fails(self):
        original = guard.run
        guard.run = lambda env: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            self.assertEqual(guard.main(), 0)
        finally:
            guard.run = original


class FlinkTwoTest(unittest.TestCase):
    """Flink 2.x names, read from the live cluster on 2026-12-27: the job reference is
    `executionPlan-<jobid>` -> `submittedExecutionPlan<hex>`, and HA ConfigMaps carry only the
    labels `app` and `type`. With the 1.x names the guard found nothing and did nothing."""

    ITEMS = [job_cm(JOB, KEY, "abc123"), cluster_cm(key="executionPlan", kind="submittedExecutionPlan")]
    LABELS = {"app": CLUSTER, "type": "flink-native-kubernetes"}

    def test_execution_plan_is_the_control_object(self):
        removed, _, s3, _ = run({"completedCheckpointabc123": guard.BROKEN,
                                 "submittedExecutionPlandef456": guard.READABLE}, self.ITEMS)
        self.assertEqual(removed, [f"{CLUSTER}-{JOB}-config-map/{KEY}"])
        self.assertIn("flink-system/ha/flink-cluster/submittedExecutionPlandef456", s3.probes)

    def test_unreadable_execution_plan_blocks_removal(self):
        for control in (guard.BROKEN, guard.UNKNOWN):
            removed, kube, _, _ = run({"completedCheckpointabc123": guard.BROKEN,
                                       "submittedExecutionPlandef456": control}, self.ITEMS)
            self.assertEqual((removed, kube.calls), ([], []), control)

    def test_mismatched_key_and_object_is_not_a_control(self):
        items = [job_cm(JOB, KEY, "abc123"), cluster_cm(key="executionPlan", kind="submittedJobGraph")]
        self.assertEqual(guard.collect(items, CLUSTER, HA_DIR)[1], [])

    def test_only_the_exact_configmap_names_count(self):
        # The selector is wide, so the names decide. Each copy holds an otherwise valid broken handle or reference.
        job, cluster = self.ITEMS
        for name in (f"pod-template-{CLUSTER}", f"{CLUSTER}-{JOB}-config-map-old", f"{CLUSTER}-abc-config-map"):
            copy = {"metadata": {"name": name}, "data": {**job["data"], **cluster["data"]}}
            self.assertEqual(guard.collect([copy], CLUSTER, HA_DIR), ([], [], []), name)

    def test_nothing_to_check_reports_what_was_listed(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            run({}, [cluster_cm(key="renamed", kind="submittedExecutionPlan")])
        self.assertIn("no checkpoint handles to check (1 ConfigMaps listed, 0 job references)", out.getvalue())

    def test_repair_through_the_api_with_flink_two_labels(self):
        # The fake API server applies the label selector, as the real one does.
        items = [{**item, "metadata": {**item["metadata"], "labels": self.LABELS}} for item in self.ITEMS]
        items.append({"metadata": {"name": f"flink-config-{CLUSTER}", "labels": self.LABELS},
                      "data": {"config.yaml": "x"}})
        api = FakeApiServer(items)
        self.addCleanup(api.close)
        clock = Clock()
        s3 = FakeS3({"completedCheckpointabc123": guard.BROKEN, "submittedExecutionPlandef456": guard.READABLE})
        self.assertEqual(guard.run(ENV, api.kube(), s3, clock.sleep, clock),
                         [f"{CLUSTER}-{JOB}-config-map/{KEY}"])
        self.assertNotIn(KEY, api.store[f"{CLUSTER}-{JOB}-config-map"]["data"])


class ColdBootTest(unittest.TestCase):
    """After a host reboot the pod can start before storage and the API server answer (#412)."""

    def test_waits_for_storage_then_classifies(self):
        control = [guard.UNKNOWN] * 4 + [guard.READABLE]
        removed, kube, _, clock = run({"completedCheckpointabc123": guard.BROKEN,
                                       "submittedJobGraphdef456": control})
        self.assertEqual(removed, [f"{CLUSTER}-{JOB}-config-map/{KEY}"])
        self.assertGreaterEqual(clock.now, 4 * 15 + 60)

    def test_waits_for_the_api_server(self):
        kube = FakeKube(configmaps(), list_failures=3)
        removed, kube, _, clock = run(LOST, kube=kube)
        self.assertEqual(removed, [f"{CLUSTER}-{JOB}-config-map/{KEY}"])
        self.assertGreaterEqual(clock.now, 3 * 15)

    def test_gives_up_after_the_startup_wait_without_touching_anything(self):
        for kube, verdicts in ((FakeKube(configmaps()), {"completedCheckpointabc123": guard.BROKEN,
                                                         "submittedJobGraphdef456": guard.UNKNOWN}),
                               (FakeKube(configmaps(), list_failures=10 ** 6), LOST)):
            removed, kube, s3, clock = run(verdicts, kube=kube)
            self.assertEqual((removed, kube.calls), ([], []))
            self.assertNotIn("flink-system/ha/flink-cluster/completedCheckpointabc123", s3.probes)
            self.assertGreaterEqual(clock.now, 120.0)
            self.assertLess(clock.now, 120.0 + 2 * 15)

    def test_overall_deadline_stops_a_slow_confirmation(self):
        # Each probe takes 200s: two confirmation rounds cannot fit in wait + grace + margin.
        removed, kube, _, clock = run(LOST, cost=200.0)
        self.assertEqual((removed, kube.calls), ([], []))
        self.assertLess(clock.now, 120 + 60 + guard.DEADLINE_MARGIN_SECONDS + 4 * 200)

    def test_a_single_sample_never_confirms(self):
        # One probe already outlasts the grace period; a second round is still required.
        _, _, s3, _ = run(LOST, cost=70.0)
        self.assertGreaterEqual(s3.probes.count("flink-system/ha/flink-cluster/completedCheckpointabc123"), 3)


class ProbeTest(unittest.TestCase):
    """Real HTTP reads against a local server: the two failure shapes measured in #412."""

    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.rsplit("/", 1)[1]
                if "authorization" not in {key.lower() for key in self.headers} or name == "forbidden":
                    self.send_error(403)
                elif name == "ok":
                    self.send_response(200)
                    self.send_header("Content-Length", "5")
                    self.end_headers()
                    self.wfile.write(b"hello")
                elif name == "truncated":
                    self.send_response(200)
                    self.send_header("Content-Length", "6640")
                    self.end_headers()
                elif name == "missing":
                    self.send_error(404)
                else:
                    self.send_error(500)

            def log_message(self, *args):
                pass

        cls.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.s3 = guard.S3({"S3_ENDPOINT": f"http://127.0.0.1:{cls.server.server_port}",
                           "AWS_ACCESS_KEY_ID": "id", "AWS_SECRET_ACCESS_KEY": "secret"})

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_classification(self):
        expected = {"ok": guard.READABLE, "truncated": guard.BROKEN, "missing": guard.BROKEN,
                    "forbidden": guard.UNKNOWN, "error": guard.UNKNOWN}
        for name, verdict in expected.items():
            self.assertEqual(self.s3.probe("bucket", f"prefix/{name}")[0], verdict, name)

    def test_unreachable_storage_is_unknown(self):
        down = guard.S3({"S3_ENDPOINT": "http://127.0.0.1:1", "AWS_ACCESS_KEY_ID": "id",
                         "AWS_SECRET_ACCESS_KEY": "secret"})
        self.assertEqual(down.probe("bucket", "key")[0], guard.UNKNOWN)

    def test_signature_is_sigv4_and_carries_no_secret(self):
        url, headers = guard.sign("GET", "http://s3.test:8333", "b", "p/k", "id", "secret", "us-east-1")
        self.assertEqual(url, "http://s3.test:8333/b/p/k")
        self.assertRegex(headers["authorization"],
                         r"^AWS4-HMAC-SHA256 Credential=id/\d{8}/us-east-1/s3/aws4_request, "
                         r"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}$")
        self.assertNotIn("secret", " ".join(headers.values()))


class FakeApiServer:
    """Minimal ConfigMap API: list, get, create, merge-patch and JSON-patch (test + remove)."""

    def __init__(self, items):
        self.store = {item["metadata"]["name"]: {"metadata": dict(item["metadata"]), "data": dict(item["data"])}
                      for item in items}
        self.requests, self.fail = [], {}
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, status, body):
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def handle_any(self):
                parsed = urllib.parse.urlsplit(self.path)
                prefix = "/api/v1/namespaces/streaming/configmaps"
                name = parsed.path[len(prefix):].lstrip("/")
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                kind = self.headers.get("Content-Type")
                api.requests.append((self.command, name, kind, body, self.headers.get("Authorization"),
                                     parsed.query))
                status = api.fail.get((self.command, name, kind)) or api.fail.get((self.command, name))
                if status:
                    return self.reply(status, {"kind": "Status", "code": status})
                if self.command == "GET" and not name:
                    wanted = urllib.parse.parse_qs(parsed.query).get("labelSelector", [""])[0]
                    pairs = [pair.split("=", 1) for pair in wanted.split(",") if pair]
                    return self.reply(200, {"items": [
                        item for item in api.store.values()
                        if all((item["metadata"].get("labels") or {}).get(key) == value for key, value in pairs)]})
                if self.command == "POST":
                    api.store[body["metadata"]["name"]] = body
                    return self.reply(201, body)
                if name not in api.store:
                    return self.reply(404, {"kind": "Status", "code": 404})
                item = api.store[name]
                if self.command == "PATCH" and kind == "application/merge-patch+json":
                    for key, value in (body.get("data") or {}).items():
                        if value is None:
                            item["data"].pop(key, None)
                        else:
                            item["data"][key] = value
                elif self.command == "PATCH":
                    for op in body:
                        key = op["path"][len("/data/"):].replace("~1", "/").replace("~0", "~")
                        if op["op"] == "test" and item["data"].get(key) != op["value"]:
                            return self.reply(422, {"kind": "Status", "code": 422})
                        if op["op"] == "remove":
                            del item["data"][key]
                return self.reply(200, item)

            do_GET = do_POST = do_PATCH = handle_any

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = tempfile.NamedTemporaryFile("w", suffix=".token", delete=False)
        self.token.write("test-token\n")
        self.token.close()

    def kube(self):
        kube = guard.Kube.__new__(guard.Kube)
        kube.base, kube.namespace = f"http://127.0.0.1:{self.server.server_port}", "streaming"
        kube.context, kube.token_path = None, self.token.name
        return kube

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        Path(self.token.name).unlink()


class KubernetesPathTest(unittest.TestCase):
    """The destructive path through the real Kube client against a fake API server."""

    def setUp(self):
        self.cm = f"{CLUSTER}-{JOB}-config-map"
        self.cm2 = f"{CLUSTER}-{JOB2}-config-map"
        self.key2 = "checkpointID-0000000000000000043"
        items = [job_cm(JOB, KEY, "abc123"), job_cm(JOB2, self.key2, "fed987"), cluster_cm()]
        for item in items:  # Flink 1.x labels
            item["metadata"]["labels"] = {"app": CLUSTER, "configmap-type": "high-availability"}
        self.api = FakeApiServer(items)
        self.addCleanup(self.api.close)
        self.verdicts = {**LOST, "completedCheckpointfed987": guard.BROKEN}

    def run_guard(self, **env):
        clock = Clock()
        return guard.run({**ENV, **env}, self.api.kube(), FakeS3(self.verdicts), clock.sleep, clock)

    def writes(self):
        return [(method, name, kind) for method, name, kind, *_ in self.api.requests if method != "GET"]

    def test_backup_is_written_before_the_guarded_removal(self):
        removed = self.run_guard()
        self.assertEqual(removed, [f"{self.cm}/{KEY}", f"{self.cm2}/{self.key2}"])
        self.assertEqual(self.writes(), [
            ("POST", "", "application/json"),
            ("PATCH", self.cm, "application/json-patch+json"),
            ("PATCH", BACKUP, "application/merge-patch+json"),
            ("PATCH", self.cm2, "application/json-patch+json"),
        ])
        self.assertEqual(self.api.store[self.cm]["data"], {"counter": "43"})
        self.assertEqual(self.api.store[self.cm2]["data"], {"counter": "43"})
        backup = self.api.store[BACKUP]
        self.assertEqual(sorted(key.split(".", 1)[1] for key in backup["data"]),
                         sorted([f"{JOB}.{KEY}", f"{JOB2}.{self.key2}"]))
        self.assertNotIn("app", backup["metadata"]["labels"])
        listing = self.api.requests[0]
        self.assertEqual(listing[4], "Bearer test-token")
        self.assertEqual(urllib.parse.unquote(listing[5]),
                         "labelSelector=app=flink-cluster")
        patch = next(body for method, name, kind, body, *_ in self.api.requests
                     if kind == "application/json-patch+json")
        value = handle(f"{HA_DIR}/completedCheckpointabc123")
        self.assertEqual(patch, [{"op": "test", "path": f"/data/{KEY}", "value": value},
                                 {"op": "remove", "path": f"/data/{KEY}"}])

    def test_json_pointer_escaping(self):
        self.api.store["odd"] = {"metadata": {"name": "odd"}, "data": {"a/b~c": "v", "keep": "1"}}
        self.api.kube().remove_key("odd", "a/b~c", "v")
        self.assertEqual(self.api.requests[-1][3][0]["path"], "/data/a~1b~0c")
        self.assertEqual(self.api.store["odd"]["data"], {"keep": "1"})

    def test_backup_failure_blocks_removal(self):
        self.api.fail[("POST", "")] = 500
        self.assertEqual(self.run_guard(), [])
        self.assertNotIn("application/json-patch+json", [kind for _, _, kind in self.writes()])
        self.assertIn(KEY, self.api.store[self.cm]["data"])
        self.assertIn(self.key2, self.api.store[self.cm2]["data"])

    def test_rejected_removal_leaves_the_handle_drops_its_backup_and_continues(self):
        for status in (409, 422, 403):
            with self.subTest(status=status):
                self.api.fail = {("PATCH", self.cm, "application/json-patch+json"): status}
                self.api.store.pop(BACKUP, None)
                self.api.store[self.cm2]["data"][self.key2] = handle(f"{HA_DIR}/completedCheckpointfed987")
                self.assertEqual(self.run_guard(), [f"{self.cm2}/{self.key2}"])
                self.assertIn(KEY, self.api.store[self.cm]["data"])
                self.assertEqual([key.split(".", 1)[1] for key in self.api.store[BACKUP]["data"]],
                                 [f"{JOB2}.{self.key2}"])

    def test_a_server_error_on_removal_keeps_the_backup(self):
        self.api.fail = {("PATCH", self.cm, "application/json-patch+json"): 504}
        self.assertEqual(self.run_guard(), [f"{self.cm2}/{self.key2}"])
        self.assertEqual(sorted(key.split(".", 1)[1] for key in self.api.store[BACKUP]["data"]),
                         sorted([f"{JOB}.{KEY}", f"{JOB2}.{self.key2}"]))

    def test_an_ambiguous_removal_keeps_the_backup_and_continues(self):
        """A timeout after the API server applied the patch must not drop the only saved copy."""
        kube = self.api.kube()
        real_remove = kube.remove_key

        def applied_then_timed_out(name, key, value):
            real_remove(name, key, value)
            if name == self.cm:
                raise TimeoutError("timed out")

        kube.remove_key = applied_then_timed_out
        clock = Clock()
        removed = guard.run(ENV, kube, FakeS3(self.verdicts), clock.sleep, clock)
        self.assertEqual(removed, [f"{self.cm2}/{self.key2}"])
        self.assertNotIn(KEY, self.api.store[self.cm]["data"])
        self.assertEqual(sorted(key.split(".", 1)[1] for key in self.api.store[BACKUP]["data"]),
                         sorted([f"{JOB}.{KEY}", f"{JOB2}.{self.key2}"]))

    def test_a_handle_changed_since_it_was_examined_is_not_removed(self):
        kube = self.api.kube()
        with self.assertRaises(OSError):
            kube.remove_key(self.cm, KEY, "some other value")
        self.assertIn(KEY, self.api.store[self.cm]["data"])

    def test_backup_keeps_only_the_newest_entries(self):
        kube = self.api.kube()
        kube.backup(BACKUP, CLUSTER, {"20260101T000000Z.a.k": "v"}, "now")
        for index in range(guard.BACKUP_KEEP + 3):
            kube.backup(BACKUP, CLUSTER, {f"20260102T0000{index:02d}Z.a.k": "v"}, "now")
        data = self.api.store[BACKUP]["data"]
        self.assertEqual(len(data), guard.BACKUP_KEEP)
        self.assertNotIn("20260101T000000Z.a.k", data)

    def test_report_mode_sends_no_write(self):
        self.assertEqual(self.run_guard(GUARD_MODE="report"), [])
        self.assertEqual(self.writes(), [])


def render(*args):
    return subprocess.run(["helm", "template", "beluga-data", str(CHART), *args],
                          capture_output=True, text=True, check=False)


class RenderTest(unittest.TestCase):
    def docs(self, *args):
        result = render(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def flink(self, docs):
        return next(doc for doc in docs if doc["kind"] == "FlinkDeployment")

    def guard_env(self, docs):
        init, = self.flink(docs)["spec"]["jobManager"]["podTemplate"]["spec"]["initContainers"]
        return init, {item["name"]: item.get("value") for item in init["env"]}

    def test_report_mode_is_passed_through_to_the_init_container(self):
        _, env = self.guard_env(self.docs("--set", "flink.haHandleGuard.mode=report"))
        self.assertEqual(env["GUARD_MODE"], "report")

    def test_default_adds_the_guard_in_repair_mode_to_the_jobmanager_only(self):
        docs = self.docs()
        deployment = self.flink(docs)["spec"]
        template = deployment["jobManager"]["podTemplate"]["spec"]
        # The operator merges pod templates array-by-index (or by name): the role template may
        # only repeat the main container's name and the shared storage bounds, at index 0.
        self.assertEqual(sorted(template), ["containers", "initContainers", "volumes"])
        shared_main = deployment["podTemplate"]["spec"]["containers"][0]
        self.assertEqual(template["containers"],
                         [{"name": shared_main["name"], "resources": shared_main["resources"]}])
        self.assertNotIn("podTemplate", deployment["taskManager"])
        self.assertNotIn("initContainers", deployment["podTemplate"]["spec"])
        init, env = self.guard_env(docs)
        # D-FHA-2: the chart default is repair; the script's own fallback stays report.
        self.assertEqual(env["GUARD_MODE"], "repair")
        self.assertEqual(env["GUARD_GRACE_SECONDS"], "300")
        self.assertEqual(env["GUARD_STARTUP_WAIT_SECONDS"], "600")
        ha_dir = deployment["flinkConfiguration"]["high-availability.storageDir"]
        self.assertEqual(env["HA_DIR"], f"{ha_dir}/{self.flink(docs)['metadata']['name']}")
        self.assertEqual(env["CLUSTER_ID"], self.flink(docs)["metadata"]["name"])
        self.assertEqual(env["S3_ENDPOINT"], deployment["flinkConfiguration"]["s3.endpoint"])
        self.assertTrue(init["securityContext"]["readOnlyRootFilesystem"])
        self.assertTrue(init["securityContext"]["runAsNonRoot"])
        script = next(doc for doc in docs
                      if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "flink-ha-handle-guard")
        self.assertEqual(script["metadata"]["namespace"], "streaming")
        self.assertEqual(script["data"]["flink-ha-handle-guard.py"].rstrip("\n"), SCRIPT.read_text().rstrip("\n"))

    def test_repair_mode_and_timings_are_passed_through(self):
        docs = self.docs("--set", "flink.haHandleGuard.mode=repair", "--set", "flink.haHandleGuard.graceSeconds=600",
                         "--set", "flink.haHandleGuard.startupWaitSeconds=0")
        _, env = self.guard_env(docs)
        self.assertEqual((env["GUARD_MODE"], env["GUARD_GRACE_SECONDS"], env["GUARD_STARTUP_WAIT_SECONDS"]),
                         ("repair", "600", "0"))

    def test_off_renders_neither_the_init_container_nor_the_script(self):
        docs = self.docs("--set", "flink.haHandleGuard.mode=off")
        self.assertNotIn("podTemplate", self.flink(docs)["spec"]["jobManager"])
        self.assertFalse([doc for doc in docs if doc["metadata"]["name"] == "flink-ha-handle-guard"])

    def test_invalid_values_fail_the_render(self):
        for setting, message in (
                ("flink.haHandleGuard.mode=auto", "flink.haHandleGuard.mode must be off, report or repair"),
                ("flink.haHandleGuard.graceSeconds=59", "flink.haHandleGuard.graceSeconds must be at least 60"),
                ("flink.haHandleGuard.startupWaitSeconds=-1",
                 "flink.haHandleGuard.startupWaitSeconds must be between 0 and 3600"),
                ("flink.haHandleGuard.startupWaitSeconds=3601",
                 "flink.haHandleGuard.startupWaitSeconds must be between 0 and 3600")):
            result = render("--set", setting)
            self.assertNotEqual(result.returncode, 0, setting)
            self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
