#!/usr/bin/env python3
"""D-AIRFLOW-RLOG-1 (#408): static checks for Airflow remote task logging to SeaweedFS S3.

For every shipped beluga-data value profile (chart default, Vagrant default Application, full profile,
Kakao Application) the render must have, and with airflow.remoteLogging.enabled=false must not have:
1. Airflow: remote logging env (s3://<bucket>/logs, conn id), the S3 endpoint as the seaweedfs-s3 Service
   FQDN, the key pair only through secretKeyRef to orchestration/airflow-s3-log-credential (never rendered),
   the connection built at container start (aws, endpoint_url, path style), local logs and /clean-logs kept,
   the probe DAG for tests/38 in the ConfigMap and mounted.
2. SeaweedFS: identity airflow-log-service with exactly Read/Write/List on the bucket, no other identity on
   that bucket except the provisioner's Admin; init container placeholders substituted from optional keys,
   with the random-key fallback (run here with the host sh) keeping the identities file valid JSON.
3. Bucket hook creates the bucket; SeaweedFS ingress from orchestration/app=airflow on the S3 port only.
4. Bootstrap/live procedure, credential inventory, run-all registration.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "gitops/charts/beluga-data"
VALUES = ROOT / "gitops/values"
BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
BUCKET = "airflow-logs"
IDENTITY = "airflow-log-service"
SECRET = "airflow-s3-log-credential"
CONN_ENV = "AIRFLOW_CONN_BELUGA_S3_LOGS"
ENDPOINT = "http://seaweedfs-s3.storage.svc.cluster.local:8333"

PROFILES = {
    "chart default": [],
    "vagrant (gitops/apps/beluga-data.yaml)": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml")],
    "full": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "profile-full.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-data.yaml)": [
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml"), "-f", str(VALUES / "profile-full.yaml")],
}


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(DATA), "--namespace", "storage", *args],
                                  text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    if len(found) != 1:
        raise AssertionError(f"expected one {kind}/{name}, found {len(found)}")
    return found[0]


def airflow_container(docs):
    dep = one(docs, "Deployment", "airflow-webserver")
    return next(c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "airflow")


def identities(docs):
    cm = one(docs, "ConfigMap", "seaweedfs-s3-identities-template")
    return {i["name"]: i for i in json.loads(cm["data"]["identities.json"])["identities"]}


def render_init(docs):
    sts = one(docs, "StatefulSet", "seaweedfs")
    return next(c for c in sts["spec"]["template"]["spec"]["initContainers"] if c["name"] == "render-s3-identities")


class RemoteLoggingRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(*args) for name, args in PROFILES.items()}
        cls.off = render("--set", "airflow.remoteLogging.enabled=false")

    def test_airflow_env_and_secret_refs(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                c = airflow_container(docs)
                env = {e["name"]: e for e in c["env"]}
                self.assertEqual(env["AIRFLOW__LOGGING__REMOTE_LOGGING"]["value"], "True")
                self.assertEqual(env["AIRFLOW__LOGGING__REMOTE_BASE_LOG_FOLDER"]["value"], f"s3://{BUCKET}/logs")
                self.assertEqual(env["AIRFLOW__LOGGING__REMOTE_LOG_CONN_ID"]["value"], "beluga_s3_logs")
                self.assertEqual(env["BELUGA_S3_LOG_ENDPOINT"]["value"], ENDPOINT)
                for var, key in (("BELUGA_S3_LOG_ACCESS_KEY", "access-key"), ("BELUGA_S3_LOG_SECRET_KEY", "secret-key")):
                    self.assertNotIn("value", env[var])
                    ref = env[var]["valueFrom"]["secretKeyRef"]
                    self.assertEqual((ref["name"], ref["key"]), (SECRET, key))
                    self.assertFalse(ref.get("optional", False), "a missing credential must block the new pod")
                # The connection is assembled at start, never rendered as an env value.
                self.assertNotIn(CONN_ENV, env)
                # Kept: local log folder, /clean-logs retention, delete_local_logs left at its False default.
                self.assertEqual(env["AIRFLOW__LOGGING__BASE_LOG_FOLDER"]["value"], "/opt/airflow/logs")
                self.assertEqual(env["AIRFLOW__LOG_RETENTION_DAYS"]["value"], "3")
                self.assertNotIn("AIRFLOW__LOGGING__DELETE_LOCAL_LOGS", env)

    def test_connection_built_at_start(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                script = airflow_container(docs)["command"][2]
                start = script.index(f'{CONN_ENV}="$(python3 -c ')
                self.assertIn(f"export {CONN_ENV}", script)
                self.assertLess(script.index("airflow fab-db migrate"), start)
                self.assertLess(start, script.index("airflow scheduler &"))
                self.assertIn("/clean-logs &", script)
                block = script[start:script.index(f"export {CONN_ENV}")]
                for token in ('"conn_type": "aws"', 'os.environ["BELUGA_S3_LOG_ACCESS_KEY"]',
                              'os.environ["BELUGA_S3_LOG_SECRET_KEY"]', '"endpoint_url": os.environ["BELUGA_S3_LOG_ENDPOINT"]',
                              '"addressing_style": "path"', "|| exit 1"):
                    self.assertIn(token, block)
                self.assertNotRegex(block, r"\b(echo|printf|set -x)\b", "the connection must never be printed")

    def test_connection_json_is_valid(self):
        # Execute the rendered python -c body with fake values: it must emit the JSON Airflow parses.
        script = airflow_container(self.profiles["chart default"])["command"][2]
        body = re.search(r"python3 -c '(.*?)'\)\"", script, re.S).group(1)
        out = subprocess.check_output(["python3", "-c", body], text=True, env={
            **os.environ, "BELUGA_S3_LOG_ACCESS_KEY": "ak\"x", "BELUGA_S3_LOG_SECRET_KEY": "sk\\y",
            "BELUGA_S3_LOG_ENDPOINT": ENDPOINT})
        conn = json.loads(out)
        self.assertEqual(conn, {"conn_type": "aws", "login": "ak\"x", "password": "sk\\y",
                                "extra": {"endpoint_url": ENDPOINT, "region_name": "us-east-1",
                                          "config_kwargs": {"s3": {"addressing_style": "path"}}}})

    def test_credential_never_rendered(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                self.assertFalse([d for d in docs if d["kind"] == "Secret" and d["metadata"]["name"] == SECRET])

    def test_probe_dag_shipped_and_mounted(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                cm = one(docs, "ConfigMap", "airflow-dags")
                self.assertIn('"beluga_remote_log_probe"', cm["data"]["remote_log_probe.py"])
                mounts = {(m["mountPath"], m.get("subPath")) for m in airflow_container(docs)["volumeMounts"]}
                self.assertIn(("/opt/airflow/dags/remote_log_probe.py", "remote_log_probe.py"), mounts)

    def test_identity_scope(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                ids = identities(docs)
                self.assertEqual(sorted(ids[IDENTITY]["actions"]), sorted(f"{a}:{BUCKET}" for a in ("Read", "Write", "List")))
                self.assertEqual(ids[IDENTITY]["credentials"],
                                 [{"accessKey": "__AIRFLOW_LOG_ACCESS_KEY__", "secretKey": "__AIRFLOW_LOG_SECRET_KEY__"}])
                for other, ident in ids.items():
                    touching = [a for a in ident["actions"] if a.endswith(f":{BUCKET}")]
                    if other == "postgres-backup-provisioner":
                        self.assertEqual(touching, [f"Admin:{BUCKET}"])
                    elif other != IDENTITY:
                        self.assertEqual(touching, [], other)

    def test_init_container_substitutes_optional_keys(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                init = render_init(docs)
                refs = {e["valueFrom"]["secretKeyRef"]["key"]: e["valueFrom"]["secretKeyRef"]
                        for e in init["env"] if "valueFrom" in e}
                for key in ("airflow-log-access-key", "airflow-log-secret-key"):
                    self.assertEqual(refs[key]["name"], "seaweedfs-s3-credentials")
                    self.assertTrue(refs[key].get("optional"), f"{key} must be optional (SeaweedFS must still start)")
                # Every pre-existing key stays mandatory.
                self.assertFalse([k for k, r in refs.items() if r.get("optional") and not k.startswith("airflow-log-")])
                script = init["command"][2]
                for ph in ("__AIRFLOW_LOG_ACCESS_KEY__", "__AIRFLOW_LOG_SECRET_KEY__"):
                    self.assertIn(f"sed_sub {ph} ", script)

    def test_init_script_runs_with_and_without_keys(self):
        docs = self.profiles["chart default"]
        cm = one(docs, "ConfigMap", "seaweedfs-s3-identities-template")
        init = render_init(docs)
        names = [e["name"] for e in init["env"]]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "template.json").write_text(cm["data"]["identities.json"])
            script = init["command"][2].replace("/identities-template/identities.json", f"{tmp}/template.json") \
                                       .replace("/identities/identities.json", f"{tmp}/out.json")
            for with_airflow in (True, False):
                env = {"PATH": os.environ["PATH"]}
                env.update({n: f"k{i:030d}" for i, n in enumerate(names)
                            if with_airflow or not n.startswith("AIRFLOW_LOG_")})
                proc = subprocess.run(["sh", "-c", script], env=env, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rendered = Path(tmp, "out.json").read_text()
                self.assertNotRegex(rendered, r"__[A-Z0-9_]+__")
                cred = {i["name"]: i for i in json.loads(rendered)["identities"]}[IDENTITY]["credentials"][0]
                if with_airflow:
                    self.assertEqual(proc.stderr, "")
                    self.assertEqual(cred["accessKey"], f"k{names.index('AIRFLOW_LOG_S3_ACCESS_KEY'):030d}")
                else:
                    self.assertIn("WARN: airflow-log keys missing", proc.stderr)
                    self.assertRegex(cred["accessKey"], r"^[0-9a-f]{32}$")
                    self.assertRegex(cred["secretKey"], r"^[0-9a-f]{64}$")

    def test_bucket_hook_and_ingress(self):
        for name, docs in self.profiles.items():
            with self.subTest(profile=name):
                job = one(docs, "Job", "postgres-backup-bucket")
                self.assertRegex(job["spec"]["template"]["spec"]["containers"][0]["args"][0],
                                 rf"for b in beluga-postgres-backups beluga-manager-db-backups {BUCKET}; do")
                pol = one(docs, "NetworkPolicy", "seaweedfs-data-plane-restrict")
                rules = [r for r in pol["spec"]["ingress"] if any(
                    f.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "orchestration"
                    for f in r["from"])]
                self.assertEqual(rules, [{
                    "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "orchestration"}},
                              "podSelector": {"matchLabels": {"app": "airflow"}}}],
                    "ports": [{"protocol": "TCP", "port": 8333}],
                }])

    def test_disabled_removes_everything(self):
        docs = self.off
        env = {e["name"] for e in airflow_container(docs)["env"]}
        self.assertFalse({n for n in env if n.startswith(("AIRFLOW__LOGGING__REMOTE", "BELUGA_S3_LOG_"))})
        self.assertNotIn(CONN_ENV, airflow_container(docs)["command"][2])
        self.assertNotIn(IDENTITY, identities(docs))
        self.assertNotIn(f"Admin:{BUCKET}", identities(docs)["postgres-backup-provisioner"]["actions"])
        self.assertNotIn("remote_log_probe.py", one(docs, "ConfigMap", "airflow-dags")["data"])
        self.assertNotIn(BUCKET, one(docs, "Job", "postgres-backup-bucket")["spec"]["template"]["spec"]["containers"][0]["args"][0])
        self.assertFalse([e for e in render_init(docs)["env"] if e["name"].startswith("AIRFLOW_LOG_")])
        pol = one(docs, "NetworkPolicy", "seaweedfs-data-plane-restrict")
        self.assertNotIn("orchestration", json.dumps(pol["spec"]["ingress"]))

    def test_invalid_values_fail_closed(self):
        for args in (["--set", "airflow.remoteLogging.bucket=beluga-lake"],
                     ["--set", "airflow.remoteLogging.bucket=Bad_Bucket"],
                     ["--set", "airflow.remoteLogging.connId=bad-id"]):
            with self.subTest(args=args):
                proc = subprocess.run(["helm", "template", "beluga-data", str(DATA), *args], text=True,
                                      capture_output=True, env={**os.environ, "KUBECONFIG": os.devnull})
                self.assertNotEqual(proc.returncode, 0)


class BootstrapAndInventory(unittest.TestCase):
    def test_bootstrap_creates_and_merges_credential(self):
        fn = re.search(r"^ensure_airflow_log_secrets\(\) \{\n(.*?)^\}", BOOTSTRAP, re.S | re.M)
        self.assertIsNotNone(fn)
        body = fn.group(1)
        for token in ("ensure_cred seaweedfs-airflow-log-access-key", "ensure_cred seaweedfs-airflow-log-secret-key",
                      f"name: {SECRET}", "namespace: orchestration", "access-key:", "secret-key:",
                      '"airflow-log-access-key":"%s","airflow-log-secret-key":"%s"',
                      "patch secret seaweedfs-s3-credentials --type merge --patch-file /dev/stdin"):
            self.assertIn(token, body)
        # Keys only through stdin manifests/patches, never as kubectl argv in this function.
        self.assertNotIn("--from-literal", body)
        self.assertIn('if [[ "${1:-}" == "--airflow-log-secrets-only" ]]; then', BOOTSTRAP)
        self.assertRegex(BOOTSTRAP, r"--airflow-log-secrets-only.*?\n(?:.*\n)*?  ensure_airflow_log_secrets\n  log_success")
        # Full bootstrap: the aggregate carries the pair and the function runs after it exists.
        self.assertIn("--from-file=airflow-log-access-key=<(printf '%s' \"${SEAWEEDFS_AIRFLOW_LOG_ACCESS_KEY}\")", BOOTSTRAP)
        self.assertIn("--from-file=airflow-log-secret-key=<(printf '%s' \"${SEAWEEDFS_AIRFLOW_LOG_SECRET_KEY}\")", BOOTSTRAP)
        aggregate = BOOTSTRAP.index("kubectl create secret generic seaweedfs-s3-credentials -n storage")
        self.assertLess(aggregate, BOOTSTRAP.rindex("\nensure_airflow_log_secrets\n"))

    def test_credential_inventory(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts/ci"))
        from certificate_endpoints import BOOTSTRAP_KEYS
        self.assertEqual(BOOTSTRAP_KEYS[SECRET], ("orchestration", "access-key secret-key"))
        self.assertIn("airflow-log-access-key", BOOTSTRAP_KEYS["seaweedfs-s3-credentials"][1].split())
        self.assertIn("airflow-log-secret-key", BOOTSTRAP_KEYS["seaweedfs-s3-credentials"][1].split())

    def test_live_test_registered(self):
        self.assertIn('bash "${SCRIPT_DIR}/38-airflow-remote-logging.sh"', (ROOT / "tests/run-all.sh").read_text())
        self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / "tests/38-airflow-remote-logging.sh")]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
