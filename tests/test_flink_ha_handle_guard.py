#!/usr/bin/env python3
"""Offline behaviour and render contract of the Flink HA handle guard (issue #412, D-FHA-1)."""
import base64
import http.server
import importlib.util
import subprocess
import threading
import unittest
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
ENV = {"CLUSTER_ID": CLUSTER, "HA_DIR": HA_DIR, "GUARD_GRACE_SECONDS": "60", "GUARD_PROBE_INTERVAL_SECONDS": "15"}


def handle(uri):
    """Shape of a serialized state handle: bytes, a length-prefixed UTF path, more bytes."""
    raw = b"\xac\xed\x00\x05sr\x00\x10" + len(uri).to_bytes(2, "big") + uri.encode() + b"x\x00\x01"
    return base64.b64encode(raw).decode()


def configmaps(checkpoint_uri=f"{HA_DIR}/completedCheckpointabc123", graph=True):
    items = [{"metadata": {"name": f"{CLUSTER}-{JOB}-config-map"},
              "data": {"checkpointID-0000000000000000042": handle(checkpoint_uri), "counter": "43"}}]
    data = {"org.apache.flink.k8s.leader.dispatcher": "x"}
    if graph:
        data[f"jobGraph-{JOB}"] = handle(f"{HA_DIR}/submittedJobGraphdef456")
    items.append({"metadata": {"name": f"{CLUSTER}-cluster-config-map"}, "data": data})
    return items


class FakeKube:
    def __init__(self, items):
        self.items, self.calls = items, []

    def ha_configmaps(self, cluster):
        return self.items

    def backup(self, name, cluster, entries, now):
        self.calls.append(("backup", name, entries))

    def remove_key(self, name, key, value):
        self.calls.append(("remove", name, key, value))


class FakeS3:
    """Verdict per object key; a list is consumed one probe at a time (last value repeats)."""

    def __init__(self, verdicts):
        self.verdicts, self.probes = verdicts, []

    def probe(self, bucket, key):
        self.probes.append(key)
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


def run(verdicts, items=None, **env):
    kube, s3, clock = FakeKube(items or configmaps()), FakeS3(verdicts), Clock()
    removed = guard.run({**ENV, **env}, kube, s3, clock.sleep, clock)
    return removed, kube, s3, clock


class HandleParsingTest(unittest.TestCase):
    def test_extracts_the_length_prefixed_uri(self):
        uri = f"{HA_DIR}/completedCheckpoint4394fabc014b"
        self.assertEqual(guard.handle_path(handle(uri)), uri)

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
        removed, kube, _, clock = run({"completedCheckpointabc123": guard.READABLE,
                                       "submittedJobGraphdef456": guard.READABLE})
        self.assertEqual((removed, kube.calls, clock.now), ([], [], 0.0))

    def test_persistently_broken_handle_is_backed_up_then_removed(self):
        removed, kube, _, clock = run({"completedCheckpointabc123": guard.BROKEN,
                                       "submittedJobGraphdef456": guard.READABLE})
        cm, key = f"{CLUSTER}-{JOB}-config-map", "checkpointID-0000000000000000042"
        self.assertEqual(removed, [f"{cm}/{key}"])
        self.assertEqual([call[0] for call in kube.calls], ["backup", "remove"])
        self.assertEqual(kube.calls[0][1], "flink-cluster-ha-guard-backup")
        (backup_key, backup_value), = kube.calls[0][2].items()
        self.assertTrue(backup_key.endswith(f".{JOB}.{key}"))
        self.assertEqual(kube.calls[1], ("remove", cm, key, backup_value))
        self.assertGreaterEqual(clock.now, 60.0)

    def test_report_mode_never_mutates(self):
        removed, kube, _, _ = run({"completedCheckpointabc123": guard.BROKEN,
                                   "submittedJobGraphdef456": guard.READABLE}, GUARD_MODE="report")
        self.assertEqual((removed, kube.calls), ([], []))

    def test_off_mode_does_nothing(self):
        removed, kube, s3, _ = run({}, GUARD_MODE="off")
        self.assertEqual((removed, kube.calls, s3.probes), ([], [], []))

    def test_handle_that_recovers_during_the_grace_period_is_kept(self):
        removed, kube, _, _ = run({"completedCheckpointabc123": [guard.BROKEN, guard.BROKEN, guard.READABLE],
                                   "submittedJobGraphdef456": guard.READABLE})
        self.assertEqual((removed, kube.calls), ([], []))

    def test_failing_control_read_blocks_removal(self):
        for control in (guard.BROKEN, guard.UNKNOWN,
                        [guard.READABLE, guard.READABLE, guard.UNKNOWN]):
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
        removed, kube, s3, _ = run({}, configmaps("s3://elsewhere/completedCheckpointabc123"))
        self.assertEqual((removed, kube.calls, s3.probes), ([], [], []))

    def test_main_exits_zero_when_the_guard_itself_fails(self):
        original = guard.run
        guard.run = lambda env: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            self.assertEqual(guard.main(), 0)
        finally:
            guard.run = original


class ProbeTest(unittest.TestCase):
    """Real HTTP reads against a local server: the two failure shapes measured in #412."""

    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.rsplit("/", 1)[1]
                if "authorization" not in {key.lower() for key in self.headers}:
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
        expected = {"ok": guard.READABLE, "truncated": guard.BROKEN, "missing": guard.BROKEN, "error": guard.UNKNOWN}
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

    def test_default_adds_the_guard_to_the_jobmanager_only(self):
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
        init, = template["initContainers"]
        env = {item["name"]: item.get("value") for item in init["env"]}
        self.assertEqual(env["GUARD_MODE"], "repair")
        self.assertEqual(env["GUARD_GRACE_SECONDS"], "300")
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

    def test_report_mode_and_grace_are_passed_through(self):
        docs = self.docs("--set", "flink.haHandleGuard.mode=report", "--set", "flink.haHandleGuard.graceSeconds=600")
        init, = self.flink(docs)["spec"]["jobManager"]["podTemplate"]["spec"]["initContainers"]
        env = {item["name"]: item.get("value") for item in init["env"]}
        self.assertEqual((env["GUARD_MODE"], env["GUARD_GRACE_SECONDS"]), ("report", "600"))

    def test_off_renders_neither_the_init_container_nor_the_script(self):
        docs = self.docs("--set", "flink.haHandleGuard.mode=off")
        self.assertNotIn("podTemplate", self.flink(docs)["spec"]["jobManager"])
        self.assertFalse([doc for doc in docs if doc["metadata"]["name"] == "flink-ha-handle-guard"])

    def test_unknown_mode_fails_the_render(self):
        result = render("--set", "flink.haHandleGuard.mode=auto")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("flink.haHandleGuard.mode must be off, report or repair", result.stderr)


if __name__ == "__main__":
    unittest.main()
