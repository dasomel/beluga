#!/usr/bin/env python3
"""D-CDC-SECRET-1 (#609): the Debezium DB password stays out of the connector config and the hook log.

Offline checks, no cluster:
1. the debezium-register-shop hook sends the config-provider reference ${dir:/pg-cdc:password} as
   database.password, reads no Secret (no env, no secretKeyRef, no PGPASSWORD, no __PGPASSWORD__ placeholder)
   and never prints the PUT response or the request body;
2. Debezium Connect configures the DirectoryConfigProvider (three CONNECT_CONFIG_PROVIDERS* env vars, which
   the image entrypoint maps to config.providers, config.providers.dir.class and
   config.providers.dir.param.allowed.paths) and mounts only the password key of postgres-admin-credential,
   read-only, at the allowed path; it is the only streaming workload that references that Secret;
3. both hold with the SCRAM-over-TLS listener on and off, and with the Application values (sso.yaml);
4. the hook script itself, driven by a stub curl: a 2xx exits 0, a non-2xx exits 1 and prints only the HTTP
   status, error_code and message; a fake password echoed in the response never reaches the log.
"""
import functools
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
PLACEHOLDER = "${dir:/pg-cdc:password}"
SECRET = "postgres-admin-credential"
PROVIDER_ENV = {
    "CONNECT_CONFIG_PROVIDERS": "dir",
    "CONNECT_CONFIG_PROVIDERS_DIR_CLASS": "org.apache.kafka.common.config.provider.DirectoryConfigProvider",
    "CONNECT_CONFIG_PROVIDERS_DIR_PARAM_ALLOWED_PATHS": "/pg-cdc",
}
FAKE_PASSWORD = "Fake-Db-Pw-609-xyz"
RENDERS = {
    "tls": ("--set", "strimzi.scramTlsListener.enabled=true"),
    "plaintext": ("--set", "strimzi.scramTlsListener.enabled=false"),
    "sso-values": ("-f", str(ROOT / "gitops/values/sso.yaml")),
}


@functools.lru_cache(maxsize=None)
def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    (found,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return found


def hook(docs):
    return one(docs, "Job", "debezium-register-shop")


def hook_script(docs):
    (container,) = hook(docs)["spec"]["template"]["spec"]["containers"]
    return container["args"][0]


def connector_config(script):
    (body,) = re.findall(r"BODY=\$\(cat <<'EOF'\n(.*?)\nEOF\n", script, re.S)
    return json.loads(body)


def references_secret(value, name):
    """True if any secretKeyRef, secret volume or envFrom secretRef below value names the Secret."""
    if isinstance(value, dict):
        if value.get("secretName") == name:
            return True
        for key in ("secretKeyRef", "secretRef"):
            if isinstance(value.get(key), dict) and value[key].get("name") == name:
                return True
        return any(references_secret(v, name) for v in value.values())
    if isinstance(value, list):
        return any(references_secret(v, name) for v in value)
    return False


def per_render(check):
    """Run check(self, docs) once per render, each as its own subTest."""
    @functools.wraps(check)
    def test(self):
        for label, docs in self.renders.items():
            with self.subTest(render=label):
                check(self, docs)
    return test


class RenderedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renders = {label: render(*args) for label, args in RENDERS.items()}

    @per_render
    def test_hook_sends_the_provider_reference(self, docs):
        script = hook_script(docs)
        config = connector_config(script)
        self.assertEqual(config["database.password"], PLACEHOLDER)
        self.assertEqual(config["database.user"], "beluga_admin")
        # The quoted heredoc keeps ${...} literal; the body is sent as is, without any rewrite.
        self.assertIn("<<'EOF'", script)
        self.assertEqual(script.count(PLACEHOLDER), 1)
        self.assertNotRegex(script, r"\bsed\b[^\n]*BODY|BODY=\$\(echo")

    @per_render
    def test_hook_reads_no_secret(self, docs):
        job = hook(docs)
        (container,) = job["spec"]["template"]["spec"]["containers"]
        self.assertNotIn("env", container)
        self.assertNotIn("envFrom", container)
        dumped = json.dumps(job)
        for needle in ("secretKeyRef", "secretName", "PGPASSWORD", "__PGPASSWORD__", SECRET):
            self.assertNotIn(needle, dumped)
        self.assertEqual([v["name"] for v in job["spec"]["template"]["spec"]["volumes"]], ["tmp"])

    @per_render
    def test_hook_never_prints_the_response_or_body(self, docs):
        script = hook_script(docs)
        self.assertNotRegex(script, r"(?m)^\s*set\s+-[a-z]*x")
        self.assertNotRegex(script, r"\b(cat|head|tail|less|more)\b[^\n|]*/tmp/resp")
        self.assertNotRegex(script, r"\b(echo|printf)\b[^\n]*\$\{?BODY")
        # /tmp/resp is written by curl and read only by the two grep -oE field extractions.
        uses = [line.strip() for line in script.splitlines() if "/tmp/resp" in line]
        self.assertEqual(len(uses), 3, uses)
        self.assertTrue(uses[0].startswith('HTTP=$(curl -s -o /tmp/resp '), uses)
        for line in uses[1:]:
            self.assertRegex(line, r"^ERR_(CODE|MSG)=\$\(grep -oE '\"(error_code|message)\"")

    @per_render
    def test_connect_configures_the_directory_provider(self, docs):
        pod = one(docs, "Deployment", "debezium-connect")["spec"]["template"]["spec"]
        (container,) = pod["containers"]
        env = {e["name"]: e for e in container["env"]}
        for name, value in PROVIDER_ENV.items():
            self.assertEqual(env[name], {"name": name, "value": value})
        # The entrypoint's sed uses '@' as its delimiter: no value may contain one.
        self.assertFalse([e for e in env.values() if "@" in str(e.get("value", ""))])
        self.assertIn({"name": "pg-cdc", "mountPath": "/pg-cdc", "readOnly": True}, container["volumeMounts"])
        (volume,) = [v for v in pod["volumes"] if v["name"] == "pg-cdc"]
        self.assertEqual(volume, {"name": "pg-cdc", "secret": {
            "secretName": SECRET, "items": [{"key": "password", "path": "password"}]}})
        # The allowed path is exactly the mount, so the reference resolves and nothing else does.
        self.assertTrue(PLACEHOLDER.startswith("${dir:" + PROVIDER_ENV["CONNECT_CONFIG_PROVIDERS_DIR_PARAM_ALLOWED_PATHS"] + ":"))

    def test_existing_connect_volumes_kept(self):
        for label, docs in self.renders.items():
            with self.subTest(render=label):
                pod = one(docs, "Deployment", "debezium-connect")["spec"]["template"]["spec"]
                names = [v["name"] for v in pod["volumes"]]
                expected = ["logging", "probe", "kafka-logs", "tmp", "pg-cdc"]
                if label != "plaintext":
                    expected.append("kafka-ca")
                self.assertEqual(names, expected)

    @per_render
    def test_only_connect_references_the_db_secret_in_streaming(self, docs):
        refs = {(d["kind"], d["metadata"]["name"]) for d in docs
                if d["metadata"].get("namespace") == "streaming" and references_secret(d, SECRET)}
        self.assertEqual(refs, {("Deployment", "debezium-connect")})


def run_hook(code, body, curl_rc=0):
    """Run the rendered hook script with a stub curl; return (exit code, output, PUT body sent)."""
    script = hook_script(render())
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        resp, sent = tmp / "resp", tmp / "sent"
        (tmp / "body").write_text(body)
        curl = tmp / "curl"
        # The wait loop's GET succeeds; the PUT writes the canned body to -o, prints the code, records -d.
        curl.write_text(f"""#!/bin/sh
out=""; data=""; prev=""
for a in "$@"; do
  [ "$prev" = "-o" ] && out="$a"
  [ "$prev" = "-d" ] && data="$a"
  prev="$a"
done
[ -z "$out" ] && exit 0
printf '%s' "$data" > '{sent}'
cat '{tmp / "body"}' > "$out"
printf '%s' '{code}'
exit {curl_rc}
""")
        curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "PGPASSWORD": FAKE_PASSWORD}
        result = subprocess.run(["sh", "-c", script.replace("/tmp/resp", str(resp))], env=env,
                                capture_output=True, text=True, timeout=30)
        return result.returncode, result.stdout + result.stderr, sent.read_text() if sent.exists() else ""


def echoed_config(extra):
    return json.dumps({**extra, "config": {"database.user": "beluga_admin", "database.password": FAKE_PASSWORD}},
                      separators=(",", ":"))


class HookScriptTest(unittest.TestCase):
    def test_success_exits_zero_without_printing_the_response(self):
        for code in ("200", "201"):
            with self.subTest(code=code):
                rc, out, sent = run_hook(code, echoed_config({"name": "shop-cdc", "tasks": [], "type": "source"}))
                self.assertEqual(rc, 0, out)
                self.assertIn(f"HTTP {code}", out)
                self.assertNotIn(FAKE_PASSWORD, out)
                self.assertNotIn("database.user", out)
                self.assertEqual(json.loads(sent)["database.password"], PLACEHOLDER)
                self.assertNotIn(FAKE_PASSWORD, sent)

    def test_error_prints_only_code_and_message(self):
        body = echoed_config({"error_code": 400, "message": 'Connector configuration is invalid: "x" bad'})
        rc, out, _ = run_hook("400", body)
        self.assertEqual(rc, 1, out)
        self.assertIn("HTTP 400", out)
        self.assertIn('error_code=400 message=Connector configuration is invalid: \\"x\\" bad', out)
        self.assertNotIn(FAKE_PASSWORD, out)
        self.assertNotIn("database.user", out)

    def test_other_failures_exit_non_zero(self):
        for code, body in (("500", '{"error_code":500,"message":"Request timed out"}'),
                           ("409", '{"error_code":409,"message":"Cannot complete request because of a conflicting operation"}'),
                           ("404", "not json " + FAKE_PASSWORD),
                           ("000", "")):
            with self.subTest(code=code):
                rc, out, _ = run_hook(code, body)
                self.assertNotEqual(rc, 0, out)
                self.assertIn(f"HTTP {code}", out)
                self.assertNotIn(FAKE_PASSWORD, out)
        rc, out, _ = run_hook("500", '{"error_code":500,"message":"x"}')
        self.assertIn("error_code=500 message=x", out)
        rc, out, _ = run_hook("404", "not json " + FAKE_PASSWORD)
        self.assertIn("error_code=none message=none", out)

    def test_curl_transport_failure_exits_non_zero(self):
        rc, out, _ = run_hook("000", "", curl_rc=7)
        self.assertNotEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()
