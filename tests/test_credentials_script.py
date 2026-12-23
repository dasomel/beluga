#!/usr/bin/env python3
"""scripts/credentials.sh must not reveal a secret unless asked to (issue #3).

Runs the real script against a stubbed kubectl that serves recognisable fake values and records
every argv. No cluster is contacted.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "credentials.sh"

PLATFORM = "platform-system/beluga-credentials"
ARGOCD = "argocd/argocd-initial-admin-secret"

# name -> (secret, key, --raw variable)
CREDENTIALS = {
    "pg-password": (PLATFORM, "pg-password", "PG_PASSWORD"),
    "keycloak-admin-password": (PLATFORM, "keycloak-admin-password", "KEYCLOAK_ADMIN_PASSWORD"),
    "superset-admin-password": (PLATFORM, "superset-admin-password", "SUPERSET_ADMIN_PASSWORD"),
    "apisix-admin-key": (PLATFORM, "apisix-admin-key", "APISIX_ADMIN_KEY"),
    "argocd-admin-password": (ARGOCD, "password", "ARGOCD_ADMIN_PASSWORD"),
    "user-password-admin": (PLATFORM, "user-password-admin", "KEYCLOAK_USER_ADMIN_PASSWORD"),
    "user-password-engineer": (PLATFORM, "user-password-engineer", "KEYCLOAK_USER_ENGINEER_PASSWORD"),
    "user-password-analyst": (PLATFORM, "user-password-analyst", "KEYCLOAK_USER_ANALYST_PASSWORD"),
}
RAW_ORDER = list(CREDENTIALS)

# Shell and printf metacharacters, quotes, spaces, an inner newline and non-ASCII text.
FAKE = {name: f"FAKE{i}-{name}" for i, name in enumerate(CREDENTIALS)}
SPECIAL = {
    "pg-password": "FAKEs p a c e  $HOME `id` $(id)",
    "keycloak-admin-password": "FAKEq'uo\"te\\back\\n%s%d",
    "superset-admin-password": "FAKE-line1\nline2",
    "apisix-admin-key": "FAKE*?[x]{y};|&<>!#~",
    "argocd-admin-password": "-n FAKE=a=b",
    "user-password-admin": "FAKE한글비밀",
    "user-password-engineer": "  FAKE-padded  ",
    "user-password-analyst": "FAKE\ttab\\t",
}

KUBECTL_STUB = r'''#!@PYTHON@
import base64, json, os, re, sys

args = sys.argv[1:]
state = json.load(open(os.environ["STUB_STATE"]))
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")

if args == ["get", "ns", "platform-system"]:
    sys.exit(1 if state.get("unreachable") else 0)

if len(args) >= 5 and args[0] == "-n" and args[2:4] == ["get", "secret"]:
    ref = args[1] + "/" + args[4]
    rest = args[5:]
    if ref in state.get("forbidden", []):
        sys.stderr.write("Error from server (Forbidden)\n")
        sys.exit(1)
    data = state["secrets"].get(ref)
    if data is None:
        if "--ignore-not-found" in rest:
            sys.exit(0)
        sys.stderr.write("Error from server (NotFound)\n")
        sys.exit(1)
    if rest in ([], ["--ignore-not-found"]):
        print("NAME    TYPE     DATA   AGE")
        print("%s   Opaque   %d      1d" % (args[4], len(data)))
        sys.exit(0)
    if len(rest) == 2 and rest[0] == "-o":
        match = re.fullmatch(r"jsonpath=\{\.data\.([A-Za-z0-9._-]+)\}", rest[1])
        if match:
            if match.group(1) in data:
                sys.stdout.write(base64.b64encode(data[match.group(1)].encode()).decode())
            sys.exit(0)

sys.stderr.write("stub kubectl: unexpected arguments: %r\n" % args)
sys.exit(64)
'''


class CredentialsScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beluga-credentials-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        stub = self.tmp / "kubectl"
        stub.write_text(KUBECTL_STUB.replace("@PYTHON@", sys.executable), encoding="utf-8")
        stub.chmod(0o755)
        (self.tmp / "kubeconfig").write_text("stub\n", encoding="utf-8")

    def run_script(self, *args, values=FAKE, drop=(), forbidden=(), unreachable=False,
                   kubeconfig=None, extra_env=None):
        secrets = {}
        for name, (ref, key, _) in CREDENTIALS.items():
            secrets.setdefault(ref, {})[key] = values[name]
        for item in drop:
            if item in secrets:
                del secrets[item]
            else:
                ref, key, _ = CREDENTIALS[item]
                del secrets[ref][key]
        state = self.tmp / "state.json"
        state.write_text(json.dumps({"secrets": secrets, "forbidden": list(forbidden),
                                     "unreachable": unreachable}), encoding="utf-8")
        log = self.tmp / "argv.log"
        log.write_text("", encoding="utf-8")
        env = {
            "PATH": f"{self.tmp}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "HOME": str(self.tmp),
            "LANG": "en_US.UTF-8",
            "KUBECONFIG": kubeconfig or str(self.tmp / "kubeconfig"),
            "BELUGA_ENV_OVERRIDE_FILE": str(self.tmp / "no-override"),
            "STUB_STATE": str(state),
            "STUB_LOG": str(log),
        }
        env.update(extra_env or {})
        # /bin/bash is bash 3.2 on macOS.
        proc = subprocess.run(["/bin/bash", str(SCRIPT), *args], env=env, capture_output=True,
                              timeout=60)
        out = proc.stdout.decode("utf-8")
        err = proc.stderr.decode("utf-8")
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return proc.returncode, out, err, calls

    def assert_no_values(self, *texts, allowed=()):
        for name, value in FAKE.items():
            if name in allowed:
                continue
            encoded = base64.b64encode(value.encode()).decode()
            for text in texts:
                self.assertNotIn(value, text, f"{name} leaked")
                self.assertNotIn(encoded, text, f"{name} leaked (base64)")

    def test_default_lists_locations_without_values(self):
        code, out, err, calls = self.run_script()
        self.assertEqual(code, 0, err)
        self.assert_no_values(out, err)
        for name, (ref, key, _) in CREDENTIALS.items():
            line = [ln for ln in out.splitlines() if ln.split()[:1] == [name]]
            self.assertEqual(len(line), 1, f"{name} not listed exactly once:\n{out}")
            self.assertIn(f"{ref}/{key}", line[0])
            self.assertIn("present", line[0])
        for username in ("beluga_admin", "superset-admin", "beluga-admin", "beluga-engineer",
                         "beluga-analyst"):
            self.assertIn(username, out)
        self.assertIn("--show", out)
        # Values are never fetched: no output format that returns object data.
        for call in calls:
            self.assertFalse([a for a in call if a.startswith(("-o", "--output", "--template"))],
                             f"default mode requested object data: {call}")

    def test_default_reports_missing_platform_secret(self):
        code, out, err, _ = self.run_script(drop=[PLATFORM])
        self.assertEqual(code, 1)
        self.assertIn("MISSING", out)
        self.assertIn(PLATFORM, err)
        self.assert_no_values(out, err)

    def test_default_tolerates_deleted_argocd_initial_secret(self):
        code, out, err, _ = self.run_script(drop=[ARGOCD])
        self.assertEqual(code, 0, err)
        line = [ln for ln in out.splitlines() if ln.startswith("  argocd-admin-password")]
        self.assertIn("MISSING", line[0])

    def test_default_reports_unreadable_secret_as_not_missing(self):
        code, out, err, _ = self.run_script(forbidden=[PLATFORM])
        self.assertEqual(code, 1)
        self.assertIn("UNREADABLE", out)
        self.assertNotIn("MISSING", out)
        self.assert_no_values(out, err)

    def test_show_reveals_only_the_named_credential(self):
        for name, (ref, key, _) in CREDENTIALS.items():
            with self.subTest(name=name):
                code, out, err, calls = self.run_script("--show", name)
                self.assertEqual(code, 0, err)
                self.assertEqual(out, FAKE[name] + "\n")
                self.assertIn(name, err)
                self.assert_no_values(err)
                fetched = [c for c in calls if "-o" in c]
                namespace, secret = ref.split("/")
                self.assertEqual(fetched, [["-n", namespace, "get", "secret", secret, "-o",
                                            "jsonpath={.data.%s}" % key]])

    def test_show_fails_closed_when_the_value_cannot_be_read(self):
        cases = [
            dict(drop=[PLATFORM]),
            dict(drop=["pg-password"]),
            dict(forbidden=[PLATFORM]),
        ]
        for case in cases:
            with self.subTest(case=case):
                code, out, err, _ = self.run_script("--show", "pg-password", **case)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(f"{PLATFORM}/pg-password", err)
                self.assert_no_values(err)

    def test_show_all_reveals_every_credential(self):
        code, out, err, _ = self.run_script("--show-all")
        self.assertEqual(code, 0, err)
        for value in FAKE.values():
            self.assertIn(value, out)
        self.assertIn("--show-all", err)
        self.assert_no_values(err)

    def strip_profile_line(self, out):
        # env.sh has always logged its RAM profile to stdout; --raw keeps that byte for byte.
        first, _, rest = out.partition("\n")
        self.assertRegex(first, r"^\x1b\[36m\[INFO\] \[[^]]+\] RAM Profile applied: .*\x1b\[0m$")
        return rest

    def raw_expected(self, values):
        return "".join(f"{CREDENTIALS[n][2]}={values[n]}\n" for n in RAW_ORDER)

    def test_raw_output_is_unchanged(self):
        code, out, err, _ = self.run_script("--raw")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.strip_profile_line(out), self.raw_expected(FAKE))
        self.assertIn("--raw", err)
        self.assert_no_values(err)

    def test_raw_keeps_an_empty_argocd_value_when_its_secret_is_gone(self):
        code, out, err, _ = self.run_script("--raw", drop=[ARGOCD])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.strip_profile_line(out), self.raw_expected(dict(FAKE, **{"argocd-admin-password": ""})))

    def test_missing_key_fails_and_names_it(self):
        for name in ("pg-password", "user-password-analyst", "argocd-admin-password"):
            ref, key, var = CREDENTIALS[name]
            for args in (("--raw",), ("--show-all",)):
                with self.subTest(name=name, args=args):
                    code, out, err, _ = self.run_script(*args, drop=[name])
                    self.assertEqual(code, 1, err)
                    self.assertIn(f"{ref}/{key}", err)
                    self.assert_no_values(err, allowed=())
                    # What could be read is still printed; an empty KEY= line never stands in for a missing one.
                    self.assertIn(FAKE["keycloak-admin-password"], out)
                    self.assertNotIn(f"{var}=", out)

    def test_missing_or_unreadable_platform_secret_is_named(self):
        for case, state in ((dict(drop=[PLATFORM]), "MISSING"), (dict(forbidden=[PLATFORM]), "UNREADABLE")):
            for args in (("--raw",), ("--show-all",), ("--show", "pg-password")):
                with self.subTest(state=state, args=args):
                    code, out, err, _ = self.run_script(*args, **case)
                    self.assertEqual(code, 1)
                    self.assertNotIn("PG_PASSWORD", out)
                    self.assertNotIn(FAKE["argocd-admin-password"], out)
                    self.assertIn(PLATFORM, err)
                    self.assertIn(state, err)
                    self.assertIn("RBAC" if state == "UNREADABLE" else "01-argocd-bootstrap.sh", err)
                    self.assert_no_values(out, err)

    def test_unreadable_argocd_secret_is_not_success(self):
        for args in ((), ("--raw",), ("--show-all",)):
            with self.subTest(args=args):
                code, out, err, _ = self.run_script(*args, forbidden=[ARGOCD])
                self.assertEqual(code, 1, err)
                self.assertIn(ARGOCD, err)
                self.assertIn("UNREADABLE", err)
                self.assertNotIn("ARGOCD_ADMIN_PASSWORD=", out)
                if args:
                    self.assertIn(FAKE["pg-password"], out)

    def test_show_of_a_deleted_argocd_secret_says_why(self):
        code, out, err, _ = self.run_script("--show", "argocd-admin-password", drop=[ARGOCD])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(ARGOCD, err)
        self.assertIn("MISSING", err)

    def test_special_characters_survive(self):
        code, out, err, _ = self.run_script("--raw", values=SPECIAL)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.strip_profile_line(out), self.raw_expected(SPECIAL))
        code, all_out, err, _ = self.run_script("--show-all", values=SPECIAL)
        self.assertEqual(code, 0, err)
        for name, value in SPECIAL.items():
            with self.subTest(name=name):
                self.assertIn(value, all_out)
                code, out, err, _ = self.run_script("--show", name, values=SPECIAL)
                self.assertEqual(code, 0, err)
                self.assertEqual(out, value + "\n")

    def test_values_never_appear_in_process_arguments(self):
        for args in ((), ("--raw",), ("--show-all",), ("--show", "pg-password")):
            with self.subTest(args=args):
                _, _, _, calls = self.run_script(*args)
                self.assert_no_values(json.dumps(calls))

    def test_bad_usage_is_an_error_before_any_kubectl_call(self):
        cases = [("--bogus",), ("raw",), ("",), ("--show",), ("--show", "nope"), ("--show", ""),
                 ("--show", "pg"), ("--show", "pg-password", "extra"), ("--raw", "--show-all"),
                 ("--show-all", "x"), ("--show=pg-password",),
                 ("--show", "pg-password keycloak-admin-password")]
        for args in cases:
            with self.subTest(args=args):
                code, out, err, calls = self.run_script(*args)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("--show-all", err)  # usage is printed
                self.assertEqual(calls, [])
                self.assert_no_values(err)

    def test_help(self):
        code, out, err, calls = self.run_script("--help")
        self.assertEqual(code, 0, err)
        for name in CREDENTIALS:
            self.assertIn(name, out)
        self.assertEqual(calls, [])

    def test_cluster_errors_leak_nothing(self):
        for case in (dict(unreachable=True), dict(kubeconfig=str(self.tmp / "absent"))):
            for args in ((), ("--raw",), ("--show-all",), ("--show", "pg-password")):
                with self.subTest(case=case, args=args):
                    code, out, err, _ = self.run_script(*args, **case)
                    self.assertEqual(code, 1)
                    self.assert_no_values(out, err)

    def test_base_domain_is_honoured(self):
        code, out, err, _ = self.run_script(extra_env={"BASE_DOMAIN": "example.internal"})
        self.assertEqual(code, 0, err)
        self.assertIn("https://airflow.example.internal", out)


if __name__ == "__main__":
    unittest.main()
