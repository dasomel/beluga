#!/usr/bin/env python3
"""Run the changed shell fragments against stubs that record argv (Issue #3).

For every fragment: the secret is absent from the argv of every external command, and arrives
byte for byte on the channel that replaced it (file, stdin or environment). Stubs stand in for
the real tools, so this proves the shell side only, not the tools' own behaviour.
"""
import ast
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Quotes, spaces, $, backslash, #, sed replacement metacharacters and a leading "-". Not a real secret.
PW = """-fake "pw' $HOME `x` \\n #1 & | end"""
PLAIN = "fakeplainvalue0123456789"  # no metacharacters: any copy of it in argv is a literal substring
# Python version inside each pinned Superset image (registry image config PYTHON_VERSION). Update with the pin.
IMAGE_PYTHON = {"sha256:16b50bbef6648912a79e3293d418fefa743ce555d36c5af6b85d859119ed7f88": (3, 10)}
PYTHON_310_FLAGS = set("bBcdEhiImOqRsSuvVWXx")  # -P arrived in 3.11
TOKEN = "fake-bearer-token-value"
SHELL = shutil.which("dash") or "/bin/sh"  # dash is /bin/sh of the Debian and Ubuntu images

STUB = r'''#!%(python)s
import json, os, subprocess, sys
name, args, out = os.path.basename(sys.argv[0]), sys.argv[1:], os.environ["STUB_DIR"]
record = {"name": name, "args": args}

def read(path):
    with open(path, "rb") as handle:
        return handle.read().decode()

def done(text="", code=0):
    with open(os.path.join(out, "log"), "a") as handle:
        handle.write(json.dumps(record) + "\n")
    sys.stdout.write(text)
    sys.exit(code)

if name == "sleep":
    done()
if name == "sed":
    real = os.environ["REAL_SED"]
    with open(os.path.join(out, "log"), "a") as handle:
        handle.write(json.dumps(record) + "\n")
    os.execv(real, [real] + args)
if name.startswith("ldap"):
    if "-y" in args:
        record["password"] = read(args[args.index("-y") + 1])
    if name != "ldapsearch":
        record["stdin"] = sys.stdin.read()
        done()
    done(code=1 if "base" in args else 0)
if name == "slappasswd":
    record["password"] = read(args[args.index("-T") + 1])
    done("{SSHA}fakehash\n")
if name == "openssl":
    done(os.environ["PW"] + "\n")
if name == "kubectl":
    record["files"] = {}
    for arg in args:
        if arg.startswith("--from-file="):
            key, path = arg[len("--from-file="):].split("=", 1)
            record["files"][key] = read(path)
    if "apply" in args:
        record["stdin"] = sys.stdin.read()
    if "get" in args:
        if "logs" in args:
            done()
        done("a\nb\nc\n" if "apisixroute" in args else "Succeeded" if "pod" in args else "")
    if "logs" in args:
        done('{"routes": [1, 2, 3]}\n200')
    done("kind: Secret\n")
if name == "curl":
    if "@-" in args:
        record["stdin"] = sys.stdin.read()
    url = next((a for a in args if a.startswith("http")), "")
    status = "\n%%{http_code}" in " ".join(args) or "\\n%%{http_code}" in " ".join(args)
    if url.endswith("/token"):
        done('{"access_token":"%(token)s"}')
    if url.endswith("/management/v1/bootstrap"):
        done("\n204")
    if url.endswith("/beluga-lake"):
        done("\n200")
    if url.endswith("/assignments"):
        done("\n204" if status else '{"assignments":[]}')
    if url.endswith("/management/v1/warehouse"):
        done('{"warehouses":[{"warehouse-id":"abc-123","name":"lake"}]}')
    if url.endswith("/jobs/overview"):
        done('{"jobs":[]}')
    done("{}\n200" if status else "{}")
done()
'''


class Sandbox:
    def __init__(self, tools):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "bin").mkdir()
        for tool in tools:
            path = self.dir / "bin" / tool
            path.write_text(STUB % {"python": sys.executable, "token": TOKEN})
            path.chmod(0o755)
        self.env = {
            "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "STUB_DIR": str(self.dir),
            "REAL_SED": shutil.which("sed"), "PW": PW, "HOME": str(self.dir),
        }

    def file(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, script, env=None, shell=SHELL, cwd=None):
        result = subprocess.run([shell, "-c", script], env={**self.env, **(env or {})},
                                capture_output=True, text=True, timeout=60, cwd=cwd)
        assert result.returncode == 0, f"exit {result.returncode}\n{result.stdout}\n{result.stderr}"
        return result

    def calls(self, name=None):
        lines = (self.dir / "log").read_text().splitlines()
        return [c for c in map(json.loads, lines) if name is None or c["name"] == name]


def render(chart, *args):
    out = subprocess.run(["helm", "template", str(ROOT / "gitops/charts" / chart), *args], check=True,
                         capture_output=True, text=True, env={**os.environ, "KUBECONFIG": os.devnull}).stdout
    return [d for d in yaml.safe_load_all(out) if isinstance(d, dict)]


def pod(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)["spec"]["template"]["spec"]


def script(container):
    return (container.get("command", []) + container.get("args", []))[-1]


def basic(user, password):
    return "Authorization: Basic " + base64.b64encode(f"{user}:{password}".encode()).decode() + "\n"


class ArgvTest(unittest.TestCase):
    def setUp(self):
        self.boxes = []

    def tearDown(self):
        for box in self.boxes:
            box.tmp.cleanup()

    def box(self, *tools):
        self.boxes.append(Sandbox(tools))
        return self.boxes[-1]

    def assert_not_in_argv(self, box, *values):
        for call in box.calls():
            joined = "\x00".join(call["args"])
            for value in values:
                sed_escaped = re.sub(r"[\\&|]", r"\\\g<0>", value)
                for form in (value, sed_escaped, base64.b64encode(value.encode()).decode()):
                    self.assertNotIn(form, joined, f"secret in argv of {call['name']}")

    def test_openldap_init_reads_password_files(self):
        spec = pod(render("beluga-platform"), "Job", "openldap-init")
        container = spec["containers"][0]
        self.assertNotIn("env", container)
        secrets = {v["name"]: v["secret"] for v in spec["volumes"]}
        self.assertEqual(
            {m["mountPath"]: secrets[m["name"]]["secretName"] for m in container["volumeMounts"]},
            {"/secrets/ldap-admin": "ldap-admin-credential",
             "/secrets/trino-ldap-service": "trino-ldap-service-credential",
             "/secrets/ldap-reader": "ldap-reader-credential"},
        )
        box = self.box("ldapsearch", "ldapadd", "ldapmodify", "slappasswd", "sleep")
        passwords = {"ldap-admin": PW, "trino-ldap-service": PW + " trino", "ldap-reader": PW + " reader"}
        for name, value in passwords.items():
            box.file(f"secrets/{name}/password", value)
        box.run(script(container).replace("/secrets/", f"{box.dir}/secrets/"))
        self.assert_not_in_argv(box, *passwords.values())
        ldap = [c for c in box.calls() if c["name"].startswith("ldap")]
        self.assertTrue({"ldapsearch", "ldapadd", "ldapmodify"} <= {c["name"] for c in ldap})
        self.assertEqual({c["password"] for c in ldap}, {PW})
        self.assertEqual([c["password"] for c in box.calls("slappasswd")],
                         [passwords["trino-ldap-service"], passwords["ldap-reader"]])
        self.assertTrue(any("userPassword: {SSHA}fakehash" in c["stdin"] for c in box.calls("ldapadd")))

    def test_python_in_the_superset_image_fits_its_version(self):
        docs = render("beluga-data")
        image = yaml.safe_load((ROOT / "gitops/charts/beluga-data/values.yaml").read_text())["superset"]["image"]
        digest = image.partition("@")[2]
        self.assertIn(digest, IMAGE_PYTHON, "new Superset image: record its Python version in IMAGE_PYTHON")
        version = IMAGE_PYTHON[digest]
        pylock = (ROOT / "gitops/charts/beluga-data/files/pylock/superset.txt").read_text()
        self.assertIn(f"--python-version {version[0]}.{version[1]} ", pylock)
        checked = 0
        for doc in docs:
            spec = (doc.get("spec") or {}).get("template", {}).get("spec") or {}
            for container in spec.get("containers", []) + spec.get("initContainers", []):
                if container.get("image") != image:
                    continue
                words = container.get("command", []) + container.get("args", [])
                text = "\n".join(words)
                for flags in re.findall(r"python3?((?:[ \t]+-[A-Za-z]+)+)", text):
                    for flag in flags.split():
                        self.assertLessEqual(set(flag[1:]), PYTHON_310_FLAGS if version == (3, 10) else set(),
                                             f"{container['name']}: {flag} is not a Python {version} option")
                programs = re.findall(r"FAB_PASSWORD_PY='([^']*)'", text)
                for program in programs:
                    ast.parse(program, feature_version=version)
                    checked += 1
        self.assertGreaterEqual(checked, 1, "no inline Python found in a container of the Superset image")

    def test_superset_passes_password_in_process(self):
        container = pod(render("beluga-data"), "Deployment", "superset")["containers"][0]
        box = self.box("superset")
        box.file("bin/python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n').chmod(0o755)
        box.file("cwd/secrets.py", "raise SystemExit('the working directory shadows a module')\n")
        box.file("fake/superset/__init__.py", "")
        box.file("fake/superset/cli/__init__.py", "")
        box.file("fake/superset/cli/main.py", "import json, os, subprocess\n"
                 "class superset:\n"
                 "    @staticmethod\n"
                 "    def main(args, prog_name):\n"
                 "        argv = subprocess.run(['ps', '-ww', '-o', 'args=', '-p', str(os.getpid())],\n"
                 "                              capture_output=True, text=True).stdout\n"
                 "        with open(os.environ['STUB_DIR'] + '/fab', 'a') as out:\n"
                 "            out.write(json.dumps({'args': args, 'argv': argv}) + '\\n')\n")
        box.run(script(container), {"SUPERSET_ADMIN_PASSWORD": PW, "PYTHONPATH": str(box.dir / "fake")}, "/bin/bash", box.dir / "cwd")
        create, reset = [json.loads(line) for line in (box.dir / "fab").read_text().splitlines()]
        self.assertEqual(create["args"][:4], ["fab", "create-admin", "--username", "superset-admin"])
        self.assertEqual(create["args"][-2:], ["--password", PW])
        self.assertEqual(reset["args"][:4], ["fab", "reset-password", "--username", "admin"])
        self.assertGreaterEqual(len(reset["args"][-1]), 32)
        for call in (create, reset):
            self.assertIn("superset.main", call["argv"])
            self.assertNotIn("fake", call["argv"])
            self.assertNotIn(call["args"][-1], call["argv"])
        self.assertEqual([c["args"][0] for c in box.calls("superset")], ["db", "init", "run"])

    def lakekeeper(self, openfga):
        docs = render("beluga-data", "--set", f"lakekeeper.openfga.enabled={str(openfga).lower()}")
        box = self.box("curl", "sleep")
        box.run(script(pod(docs, "Job", "lakekeeper-bootstrap")["containers"][0]), {
            "LAKEKEEPER_ADMIN_CLIENT_SECRET": PW, "LAKEKEEPER_S3_ACCESS_KEY": "fake-access",
            "LAKEKEEPER_S3_SECRET_KEY": "fake-s3-secret",
        })
        self.assert_not_in_argv(box, PW, TOKEN, "fake-s3-secret")
        return box.calls("curl")

    def test_lakekeeper_bootstrap_with_openfga(self):
        calls = self.lakekeeper(True)
        self.assertEqual(calls[0]["stdin"], basic("lakekeeper-admin", PW))
        bearer = [c for c in calls if c.get("stdin") == f"Authorization: Bearer {TOKEN}\n"]
        urls = [next(a for a in c["args"] if a.startswith("http")).rsplit("/", 1)[1] for c in bearer]
        self.assertEqual(urls, ["bootstrap", "warehouse", "assignments", "assignments"])

    def test_lakekeeper_bootstrap_without_openfga(self):
        self.assertFalse([c for c in self.lakekeeper(False) if "stdin" in c])

    def test_flink_submit(self):
        for base in (PW, PLAIN):
            with self.subTest(value=base):
                self.flink_submit(base)

    def flink_submit(self, base):
        docs = render("beluga-data")
        container = pod(docs, "Job", "flink-sql-submit")["containers"][0]
        box = self.box("curl", "sed", "sleep")
        placeholders = ("__FLINK_S3_ACCESS_KEY__", "__FLINK_S3_SECRET_KEY__", "__FLINK_LAKEKEEPER_CREDENTIAL__")
        for name in ("events_sessionization", "cdc_orders", "cdc_customers"):
            box.file(f"sql-src/{name}.sql", "\n".join(placeholders) + "\n")
        (box.dir / "work").mkdir()
        client = box.file("sql-client.sh", "#!/bin/sh\nexit 0\n")
        client.chmod(0o755)
        text = (script(container).replace("/sql-src", str(box.dir / "sql-src"))
                .replace("/work/flink-sql", str(box.dir / "work"))
                .replace("/opt/flink/bin/sql-client.sh", str(client)))
        secrets = [base + " access", base + " s3", base]
        box.run(text, {"FLINK_S3_ACCESS_KEY": secrets[0], "FLINK_S3_SECRET_KEY": secrets[1],
                       "FLINK_LAKEKEEPER_CLIENT_SECRET": secrets[2]})
        self.assert_not_in_argv(box, TOKEN, *secrets)
        self.assertEqual((box.dir / "work/cdc_orders.sql").read_text().splitlines(),
                         [secrets[0], secrets[1], "flink:" + secrets[2]])
        calls = box.calls("curl")
        self.assertEqual(calls[0]["stdin"], basic("flink", base))
        self.assertEqual(calls[1]["stdin"], f"Authorization: Bearer {TOKEN}\n")

    def test_gateway_probe_pod_takes_the_key_from_the_secret(self):
        box = self.box("kubectl", "sleep")
        box.run(f"bash {ROOT}/tests/12-gateway-route-consistency.sh", {"KUBECONFIG": os.devnull})
        run = next(c for c in box.calls("kubectl") if "run" in c["args"])
        self.assertFalse([c for c in box.calls("kubectl") if "secret" in c["args"]])
        overrides = json.loads(next(a for a in run["args"] if a.startswith("--overrides=")).split("=", 1)[1])
        env = overrides["spec"]["containers"][0]["env"][0]
        self.assertEqual(env["valueFrom"]["secretKeyRef"], {"name": "apisix-admin-credential", "key": "key"})
        probe = self.box("curl")
        probe.run(run["args"][-1], {"ADMIN_KEY": PW})
        self.assert_not_in_argv(probe, PW)
        self.assertEqual(probe.calls("curl")[0]["stdin"], f"X-API-KEY: {PW}\n")

    def test_bootstrap_secrets_go_through_from_file(self):
        text = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()
        generate = text[text.index("# D15: Platform Secret"):text.index("\nensure_cred apisix-admin-key")]
        start = text.index("# #3: inside <( ) an unset variable")
        derive = text[start:text.index("\n# D-BCP-2: platform-system/", start)]
        names = sorted(set(re.findall(r'''<\(printf '%s' "\$\{([A-Z0-9_]+)\}"\)''', derive)))
        self.assertGreaterEqual(len(names), 30)
        before = text[:start]
        for name in names:  # an unbound variable inside <( ) would not stop the script: assert assignment
            self.assertIn(f'\n{name}="$(get_cred ', before)
        box = self.box("kubectl", "openssl")
        heredoc_only = {n: "fake" for n in ("APISIX_OIDC_CLIENT_SECRET", "APISIX_OIDC_SESSION_SECRET", "CLIENT_SECRET_ARGOCD")}
        kubectl = box.dir / "bin/kubectl"
        for name in names:  # unset: the script must stop before any derived Secret is written
            with self.subTest(unset=name):
                env = {**box.env, **heredoc_only, **{n: PLAIN for n in names if n != name}}
                result = subprocess.run(["/bin/bash", "-c", "set -euo pipefail\nlog_info() { :; }\n" + derive],
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertFalse((box.dir / "log").exists())
        kubectl.write_text(kubectl.read_text().replace('if "get" in args:', 'if "get" in args and "secret" in args:\n        done(code=1)\n    if "get" in args:'))
        values = {name: f"{PW} {name}" for name in names}
        box.run("set -euo pipefail\nlog_info() { :; }\n" + generate + "\n" + derive, {**heredoc_only, **values}, "/bin/bash")
        self.assert_not_in_argv(box, *values.values(), PW)
        files = [(key, value) for c in box.calls("kubectl") for key, value in c["files"].items()]
        generated = [v for k, v in files[:14]]
        self.assertEqual(generated, [PW] * 14)
        self.assertEqual({v for _, v in files[14:]} - set(values.values()), set())
        self.assertEqual(set(values.values()) - {v for _, v in files[14:]}, set())


if __name__ == "__main__":
    unittest.main()
