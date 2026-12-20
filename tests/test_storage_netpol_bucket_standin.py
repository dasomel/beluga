#!/usr/bin/env python3
"""#738: tests/47 step 6's postgres-backup-bucket stand-in gets its S3 credential the way the hook does (offline).

tests/47 used to build the netrc on the host from the Secret and pipe it in with `kubectl exec -i ... cat >`, never
checking that it arrived; an empty delivery exits 0 and the request then goes out unsigned, which SeaweedFS answers
with 403 AccessDenied (the intermittent failure). Now:
1. Behaviour: probe()'s optional fifth argument becomes the container's "env" array; run against a fake kubectl, the
   bucket stand-in's overrides carry S3_ACCESS_KEY/S3_SECRET_KEY from secretKeyRef of
   postgres-backup-provisioner-credential (access-key/secret-key, as the hook template) and keep the Pod Security
   `restricted` fields; a probe without it gets no env.
2. Static: no stdin netrc delivery or host-side Secret value read remains; the host pre-checks only the key names;
   the netrc is built and checked inside the pod (exactly one non-empty login and password line) with a distinct
   "credential not delivered" failure; a non-200 is classified by its S3 error code; the 200 + LocationConstraint
   assertion is kept.
"""
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests/47-storage-netpol.sh"
HOOK = ROOT / "gitops/charts/beluga-data/templates/02a-postgres-backup-bucket.yaml"
SECRET = "postgres-backup-provisioner-credential"

_spec = importlib.util.spec_from_file_location("cew", ROOT / "tests/test_cilium_endpoint_wait.py")
_cew = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cew)
probe_body, strip_comments, shells = _cew.probe_body, _cew.strip_comments, _cew.shells

FAKE_KUBECTL = r'''#!PYTHON
import json, os, sys
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
'''


def step6(text):
    start = text.index('log_info "6.')
    return text[start:text.index('log_info "7.', start)]


class ProbeEnvBehaviourTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        kubectl = self.tmp / "kubectl"
        kubectl.write_text(FAKE_KUBECTL.replace("#!PYTHON", f"#!{sys.executable}"), encoding="utf-8")
        kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
        self.log = self.tmp / "log"
        text = LIVE.read_text(encoding="utf-8")
        self.probe = "probe() {\n" + probe_body(text) + "}\n"
        m = re.search(r"^BUCKET_ENV=.*$", text, re.M)
        self.assertIsNotNone(m, "tests/47 defines BUCKET_ENV")
        self.bucket_env = m.group(0)
        self.image = re.search(r'^PROBE_IMAGE=.*$', text, re.M).group(0)

    def overrides(self, shell, call):
        self.log.write_text("", encoding="utf-8")
        script = (f'set -euo pipefail\nwait_cilium_endpoint_ready() {{ :; }}\n{self.image}\n'
                  f'BUCKET_CRED="{SECRET}"\n{self.bucket_env}\n{self.probe}\n{call}\n')
        env = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", FAKE_LOG=str(self.log))
        proc = subprocess.run([shell, "-c", script], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = [json.loads(line) for line in self.log.read_text().splitlines()]
        run = [a for a in runs if "run" in a]
        self.assertEqual(len(run), 1)
        arg = next(a for a in run[0] if a.startswith("--overrides="))
        return json.loads(arg[len("--overrides="):])

    def assert_restricted(self, spec):
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(spec["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        sc = spec["containers"][0]["securityContext"]
        self.assertEqual(sc, {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}})

    def test_bucket_standin_gets_the_credential_by_secret_key_ref(self):
        for shell in shells():
            with self.subTest(shell):
                spec = self.overrides(shell, 'probe storage st-netpol-bucket app=postgres-backup-bucket "" '
                                             '"${BUCKET_ENV}"')["spec"]
                self.assert_restricted(spec)
                env = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in spec["containers"][0]["env"]}
                self.assertEqual(env, {"S3_ACCESS_KEY": {"name": SECRET, "key": "access-key"},
                                       "S3_SECRET_KEY": {"name": SECRET, "key": "secret-key"}})
                self.assertNotIn("readinessProbe", spec["containers"][0])

    def test_matches_the_hook(self):
        hook = HOOK.read_text(encoding="utf-8")
        for name, key in (("S3_ACCESS_KEY", "access-key"), ("S3_SECRET_KEY", "secret-key")):
            self.assertRegex(hook, rf"- name: {name}\s+valueFrom:\s+secretKeyRef:\s+name: {SECRET}\s+key: {key}")

    def test_other_probes_unchanged(self):
        for shell in shells():
            with self.subTest(shell):
                spec = self.overrides(shell, "probe storage st-netpol-plain")["spec"]
                self.assert_restricted(spec)
                self.assertNotIn("env", spec["containers"][0])
                spec = self.overrides(shell, "probe lakehouse st-netpol-lk app=lakekeeper notready")["spec"]
                self.assertIn("readinessProbe", spec["containers"][0])
                self.assertNotIn("env", spec["containers"][0])


class Step6StaticTest(unittest.TestCase):
    def setUp(self):
        self.text = LIVE.read_text(encoding="utf-8")
        self.code = strip_comments(self.text)
        self.step = strip_comments(step6(self.text))

    def test_no_host_side_credential(self):
        self.assertNotRegex(self.code, r"\bexec\s+-i\b", "no stdin delivery into a pod")
        self.assertNotRegex(self.code, r"\.data\.(access|secret)-key", "the host reads no Secret value")
        self.assertNotIn("base64 -d", self.code)
        self.assertNotIn("CHECK_DIR}/s3.netrc", self.code)

    def test_key_presence_precheck_without_values(self):
        self.assertIn('get secret "${BUCKET_CRED}"', self.step)
        self.assertIn("{{range $k, $v := .data}}{{if $v}}{{$k}}", self.step)
        self.assertIn("for key in access-key secret-key; do", self.step)
        self.assertLess(self.step.index("for key in access-key secret-key"), self.step.index("probe "))

    def test_standin_created_through_probe_with_env(self):
        self.assertIn('probe "${NS}" st-netpol-bucket app=postgres-backup-bucket "" "${BUCKET_ENV}"', self.step)

    def test_in_pod_netrc_check(self):
        self.assertIn("umask 077", self.step)
        self.assertIn('"${S3_ACCESS_KEY:-}" "${S3_SECRET_KEY:-}" > /tmp/s3.netrc', self.step)
        self.assertIn('grep -c "^login [^[:space:]]" /tmp/s3.netrc)" = 1', self.step)
        self.assertIn('grep -c "^password [^[:space:]]" /tmp/s3.netrc)" = 1', self.step)
        self.assertIn("credential not delivered to the stand-in", self.step)
        self.assertIn("${BUCKET_CRED}", self.step[self.step.index("credential not delivered"):])
        self.assertLess(self.step.index("credential not delivered"), self.step.index("--aws-sigv4"))

    def test_exec_failure_reported_apart(self):
        # An empty verdict means the exec failed, not the credential: its own message, before the delivery check.
        self.assertIn('if [[ -z "${netrc_state}" ]]; then', self.step)
        self.assertIn("could not exec into ${NS}/st-netpol-bucket", self.step)
        self.assertLess(self.step.index("could not exec into"), self.step.index("credential not delivered"))

    def test_in_pod_script_behaviour(self):
        # Run the exact remote script under sh with full, partial and empty env (Low 2 of the #738 review).
        m = re.search(r"exec st-netpol-bucket -- sh -c '(?P<body>.*?)' _ \"\$\{S3\}\"", self.step, re.S)
        self.assertIsNotNone(m, "the in-pod netrc script is found")
        with tempfile.TemporaryDirectory() as tmp:
            netrc = Path(tmp) / "s3.netrc"
            body = m.group("body").replace("/tmp/s3.netrc", str(netrc))
            cases = [({"S3_ACCESS_KEY": "AK1", "S3_SECRET_KEY": "sk%s\"x"}, "netrc-ok"),
                     ({"S3_ACCESS_KEY": "AK1"}, "netrc-incomplete"),
                     ({"S3_SECRET_KEY": "sk"}, "netrc-incomplete"),
                     ({}, "netrc-incomplete")]
            for extra, want in cases:
                with self.subTest(sorted(extra)):
                    env = {k: v for k, v in os.environ.items() if k not in ("S3_ACCESS_KEY", "S3_SECRET_KEY")}
                    env.update(extra)
                    out = subprocess.run(["/bin/sh", "-c", body, "_", "s3.example"], capture_output=True,
                                         text=True, env=env, timeout=10)
                    self.assertEqual(out.stdout.strip(), want, out.stderr)
                    self.assertEqual(stat.S_IMODE(netrc.stat().st_mode), 0o600)
                    if want == "netrc-ok":
                        self.assertIn('password sk%s"x\n', netrc.read_text())
                    netrc.unlink()

    def test_error_classification(self):
        for code, why in (("AccessDenied", "request reached S3 unsigned or the identity lacks the permission"),
                          ("SignatureDoesNotMatch", "secret mismatch with the S3 identity config"),
                          ("InvalidAccessKeyId", "access key not in the S3 identity config")):
            self.assertRegex(self.step, rf'{code}\) s3why="{re.escape(why)}')
        self.assertIn("(want 200): ${s3why}", self.step)

    def test_assertion_kept(self):
        self.assertIn('[[ "${code}" != 200 ]]', self.step)
        self.assertIn("grep -q LocationConstraint /tmp/s3.body", self.step)
        self.assertIn('"http://${S3}:8333/${BACKUP_BUCKET}?location="', self.step)

    def test_no_value_echoed(self):
        # The remote script prints only a verdict; nothing on the host expands the credential variables.
        for line in self.step.splitlines():
            if "S3_ACCESS_KEY" in line or "S3_SECRET_KEY" in line:
                self.assertNotRegex(line, r"\b(echo|log_\w+)\b.*S3_(ACCESS|SECRET)_KEY", line)


if __name__ == "__main__":
    unittest.main()
