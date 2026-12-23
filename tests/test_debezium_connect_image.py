#!/usr/bin/env python3
"""#777: images/debezium-connect — entrypoint mapping, secret handling, Dockerfile pins, workflow scope.

The entrypoint runs against a fake KAFKA_HOME whose connect-distributed.sh records what it was given.
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
IMAGE_DIR = ROOT / "images/debezium-connect"
ENTRYPOINT = IMAGE_DIR / "entrypoint.sh"
DOCKERFILE = IMAGE_DIR / "Dockerfile"
WORKFLOW = ROOT / ".github/workflows/debezium-connect-image.yml"

SECRET = "S3cr3t-MARKER"
JAAS = f'org.apache.kafka.common.security.scram.ScramLoginModule required username="c" password="{SECRET}";'
REQUIRED = {"BOOTSTRAP_SERVERS": "kafka:9095", "GROUP_ID": "debezium-cluster",
            "CONFIG_STORAGE_TOPIC": "cfg", "OFFSET_STORAGE_TOPIC": "off", "STATUS_STORAGE_TOPIC": "st"}
BASE = """bootstrap.servers=localhost:9092
group.id=connect-cluster
key.converter.schemas.enable=true
offset.flush.interval.ms=10000
#plugin.path=
"""


def unescape(value):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m.group(1), m.group(1)), value)


class Run:
    def __init__(self, env, args=("start",)):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "bin").mkdir()
            (home / "config").mkdir()
            (home / "config/connect-distributed.properties").write_text(BASE)
            stub = home / "bin/connect-distributed.sh"
            stub.write_text('#!/bin/sh\nenv > "$STUB_OUT/env"\nprintf "%s" "$1" > "$STUB_OUT/arg"\n')
            stub.chmod(0o755)
            full = {"PATH": os.environ["PATH"], "KAFKA_HOME": tmp, "TMPDIR": tmp, "STUB_OUT": tmp, **env}
            done = subprocess.run(["bash", str(ENTRYPOINT), *args], env=full, capture_output=True, text=True)
            self.code, self.output = done.returncode, done.stdout + done.stderr
            self.stdout = done.stdout
            self.started = (home / "arg").exists()
            self.props, self.env, self.mode = {}, {}, None
            if self.started:
                path = Path((home / "arg").read_text())
                self.mode = path.stat().st_mode & 0o777
                for line in path.read_text().split("\n"):
                    if line and not line.startswith("#"):
                        key, _, value = line.partition("=")
                        self.props[key] = unescape(value)
                self.env = dict(line.split("=", 1) for line in (home / "env").read_text().splitlines() if "=" in line)


def unsupported(names):
    """Names whose value does not reach the worker: ignored by the entrypoint, or start-up fails."""
    bad = []
    for name in names:
        marker = "marker-" + name.lower().replace("_", "-")
        run = Run({**REQUIRED, name: marker})
        if run.code != 0 or marker not in list(run.props.values()) + [run.env.get("KAFKA_HEAP_OPTS")]:
            bad.append(name)
    return bad


CHART_KAFKA = "gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml"


def template_env_names(text):
    """Every env name written in the connect container, whatever values gate it. Unknown syntax fails."""
    block = text[text.index("\n        - name: connect\n"):]
    block = block[block.index("\n          env:\n"):block.index("\n          ports:\n")].split("\n")[2:]
    names, prefixes = [], None
    for line in block:
        code = line.strip()
        if not code or code.startswith("#"):
            continue
        loop = re.fullmatch(r'\{\{- range list ((?:"[A-Z_]+" ?)+)\}\}', code)
        if loop:
            prefixes = re.findall(r'"([A-Z_]+)"', loop.group(1))
        elif code.startswith("{{"):
            assert re.fullmatch(r"\{\{- (if [^}]+|else|end) \}\}", code), f"{CHART_KAFKA}: env: unreadable {code!r}"
        elif code.startswith("-"):
            entry = re.fullmatch(r"- name: (\{\{ \. \}\})?([A-Z0-9_]+)", code)
            assert entry and (not entry.group(1) or prefixes), f"{CHART_KAFKA}: env: unreadable {code!r}"
            names += [p + entry.group(2) for p in prefixes] if entry.group(1) else [entry.group(2)]
    return names


def chart_env_names(flags):
    out = subprocess.run(["helm", "template", str(ROOT / "gitops/charts/beluga-data"),
                          "-f", str(ROOT / "gitops/values/sso.yaml"), *flags,
                          "--show-only", "templates/03-strimzi-kafka.yaml"],
                         env={**os.environ, "KUBECONFIG": "/dev/null"}, capture_output=True, text=True, check=True).stdout
    docs = [d for d in yaml.safe_load_all(out)
            if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "debezium-connect"]
    (container,) = docs[0]["spec"]["template"]["spec"]["containers"]
    assert "envFrom" not in container and "command" not in container and "args" not in container
    return [e["name"] for e in container["env"]]


class EntrypointTest(unittest.TestCase):
    def test_defaults_match_upstream_worker_settings(self):
        run = Run(REQUIRED)
        self.assertEqual(run.code, 0, run.output)
        expected = {"bootstrap.servers": "kafka:9095", "group.id": "debezium-cluster", "config.storage.topic": "cfg",
                    "offset.storage.topic": "off", "status.storage.topic": "st",
                    "key.converter": "org.apache.kafka.connect.json.JsonConverter",
                    "value.converter": "org.apache.kafka.connect.json.JsonConverter",
                    "key.converter.schemas.enable": "true", "offset.flush.interval.ms": "60000",
                    "offset.flush.timeout.ms": "5000", "task.shutdown.graceful.timeout.ms": "10000",
                    "rest.advertised.port": "8083", "plugin.path": "/kafka/connect"}
        self.assertEqual({k: run.props.get(k) for k in expected}, expected)
        self.assertNotIn("rest.advertised.host.name", run.props)
        self.assertEqual(run.env["KAFKA_LOG4J_OPTS"], "-Dlog4j.configuration=file:/kafka/config/log4j.properties")
        self.assertEqual(run.env["LOG_DIR"], "/kafka/logs")
        self.assertEqual(run.mode, 0o600)

    def test_chart_contract_mapping(self):
        env = {**REQUIRED, "ADVERTISED_HOST_NAME": "10.0.0.7", "HEAP_OPTS": "-Xms256M -Xmx1024M",
               "CONNECT_KEY_CONVERTER_SCHEMAS_ENABLE": "false", "CONNECT_CONFIG_PROVIDERS": "dir",
               "CONNECT_CONFIG_PROVIDERS_DIR_PARAM_ALLOWED_PATHS": "/pg-cdc",
               "CONNECT_PRODUCER_SASL_JAAS_CONFIG": JAAS, "CONNECT_CONSUMER_SECURITY_PROTOCOL": "SASL_SSL",
               "CONNECT_BOOTSTRAP_SERVERS": "ignored:1", "CONNECT_OFFSET_FLUSH_INTERVAL_MS": "1234"}
        run = Run(env)
        self.assertEqual(run.code, 0, run.output)
        self.assertEqual(run.props["rest.advertised.host.name"], "10.0.0.7")
        self.assertEqual(run.props["key.converter.schemas.enable"], "false")
        self.assertEqual(run.props["config.providers"], "dir")
        self.assertEqual(run.props["config.providers.dir.param.allowed.paths"], "/pg-cdc")
        self.assertEqual(run.props["producer.sasl.jaas.config"], JAAS)
        self.assertEqual(run.props["consumer.security.protocol"], "SASL_SSL")
        self.assertEqual(run.props["bootstrap.servers"], "kafka:9095")  # the short name wins, as upstream
        self.assertEqual(run.props["offset.flush.interval.ms"], "1234")  # CONNECT_* beats our default
        self.assertEqual(run.env["KAFKA_HEAP_OPTS"], "-Xms256M -Xmx1024M")

    def test_every_chart_env_name_is_supported(self):
        for label, flags in (("default", []), ("insecure", ["--set", "strimzi.scramTlsListener.enabled=false"]),
                             ("full", ["-f", str(ROOT / "gitops/values/profile-full.yaml")])):
            with self.subTest(label):
                names = chart_env_names(flags)
                self.assertIn("BOOTSTRAP_SERVERS", names)
                self.assertEqual(unsupported(names), [])

    def test_env_names_in_every_template_branch_are_supported(self):
        names = template_env_names((ROOT / CHART_KAFKA).read_text())
        self.assertIn("CONNECT_PRODUCER_SASL_JAAS_CONFIG", names)
        self.assertLessEqual(set(chart_env_names([])), set(names))
        self.assertEqual(unsupported(names), [])

    def test_env_name_in_a_gated_branch_is_detected(self):
        template = (ROOT / CHART_KAFKA).read_text()
        gated = template.replace("            - name: GROUP_ID\n",
                                 "            {{- if .Values.strimzi.aclAuthorizer }}\n"
                                 "            - name: REST_PORT\n              value: \"8083\"\n"
                                 "            {{- end }}\n            - name: GROUP_ID\n")
        self.assertEqual(unsupported(template_env_names(gated)), ["REST_PORT"])
        for unreadable in ("            {{- include \"x\" . }}\n", "            - {name: REST_PORT}\n",
                           "            - name: {{ .Values.x }}\n"):
            with self.subTest(unreadable), self.assertRaises(AssertionError):
                template_env_names(template.replace("            - name: GROUP_ID\n",
                                                    unreadable + "            - name: GROUP_ID\n"))

    def test_ignored_or_refused_env_names_are_detected(self):
        names = ["ENABLE_DEBEZIUM_KC_REST_EXTENSION", "ENABLE_CHRONICLE_QUEUE", "OFFSET_FLUSH_INTERVAL_MS",
                 "SHUTDOWN_TIMEOUT", "ADVERTISED_PORT", "REST_PORT", "ENABLE_JOLOKIA", "LOG_LEVEL",
                 "CONNECT_LOG4J_LOGGERS"]
        self.assertEqual(unsupported(names), names)

    def test_secret_values_never_reach_output(self):
        env = {**REQUIRED, "CONNECT_SASL_JAAS_CONFIG": JAAS, "CONNECT_ADMIN_SASL_JAAS_CONFIG": JAAS,
               "CONNECT_SSL_KEY_PASSWORD": SECRET, "CONNECT_ANY_OTHER_NAME": SECRET}
        for label, extra in (("success", {}), ("missing required", {"GROUP_ID": ""}),
                             ("bad value", {"CONNECT_BAD": SECRET + "\x01"}), ("xtrace", {"SHELLOPTS": "xtrace"})):
            with self.subTest(label):
                run = Run({**env, **extra})
                self.assertNotIn(SECRET, run.output)
        self.assertIn("CONNECT_ADMIN_SASL_JAAS_CONFIG", Run(env).output)

    def test_unusual_values_are_literal(self):
        values = {"CONNECT_A": 'a@b&c|d%e\\f"g\'h$i`j;k=l#m!n:o', "CONNECT_B": "  leading and trailing  ",
                  "CONNECT_C": "line1\nline2\tx\r", "CONNECT_D": "${dir:/pg-cdc:password}", "CONNECT_E": "",
                  "CONNECT_F": "ends\\", "CONNECT_G": "x\nbootstrap.servers=evil:1"}
        run = Run({**REQUIRED, **values})
        self.assertEqual(run.code, 0, run.output)
        for name, value in values.items():
            self.assertEqual(run.props[name[len("CONNECT_"):].lower()], value, name)
        self.assertEqual(run.props["bootstrap.servers"], "kafka:9095")

    def test_invalid_input_fails_closed_and_names_the_variable(self):
        cases = {name: {**REQUIRED, name: ""} for name in
                 ("BOOTSTRAP_SERVERS", "GROUP_ID", "CONFIG_STORAGE_TOPIC", "OFFSET_STORAGE_TOPIC")}
        for name, value in (("CONNECT_NONASCII", "caf\u00e9"), ("CONNECT_CTRL", "a\x01b"),
                            ("CONNECT_A.B", "x"), ("LOG_LEVEL", "DEBUG"), ("KEY_CONVERTER", "x"),
                            ("VALUE_CONVERTER", "x"), ("APICURIO_REGISTRY", "http://x"),
                            ("ENABLE_JOLOKIA", "true"), ("CONNECT_LOG4J_ROOTLOGGER", "DEBUG")):
            cases[name] = {**REQUIRED, name: value}
        for name, env in cases.items():
            with self.subTest(name):
                run = Run(env)
                self.assertNotEqual(run.code, 0)
                self.assertFalse(run.started)
                self.assertIn(name, run.output)

    def test_other_commands_run_as_given(self):
        run = Run({}, args=("echo", "hi"))
        self.assertEqual((run.code, run.stdout), (0, "hi\n"))


class DockerfileTest(unittest.TestCase):
    def test_every_input_is_pinned(self):
        text = DOCKERFILE.read_text()
        froms = re.findall(r"^FROM (\S+)", text, re.M)
        self.assertEqual(len(froms), 1)
        self.assertRegex(froms[0], r"^apache/kafka:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
        self.assertIn(f"images/debezium-connect/Dockerfile FROM {froms[0]}", (ROOT / "VERSIONS.md").read_text())
        for package in re.findall(r"apk add --no-cache ([^;&\n]+)", text)[0].split():
            self.assertRegex(package, r"^[a-z]+=\d[\w.]*-r\d+$")
        self.assertRegex(text, r"(?m)^ADD --checksum=sha256:[0-9a-f]{64} \\\n\s+https://repo1\.maven\.org/\S+"
                               r"debezium-connector-postgres-3\.7\.1\.Final-plugin\.tar\.gz")
        self.assertEqual(len(re.findall(r"(?m)^ADD\b", text)), 1)
        self.assertNotRegex(text, r"(?m)^VOLUME\b")
        self.assertRegex(text, r"(?m)^USER 1000:1000$")

    def test_log4j_mount_path_matches_chart(self):
        chart = (ROOT / "gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml").read_text()
        self.assertIn("mountPath: /kafka/config/log4j.properties", chart)
        self.assertIn("/kafka/config/log4j.properties", DOCKERFILE.read_text())


class WorkflowTest(unittest.TestCase):
    def test_publish_is_main_only_and_scoped(self):
        head, _, jobs = WORKFLOW.read_text().partition("\njobs:\n")
        self.assertIn("permissions:\n  contents: read\n", head)
        build, _, publish = jobs.partition("\n  publish:\n")
        self.assertNotIn("packages: write", build)
        self.assertNotIn("secrets.", build)
        self.assertIn("smoke-debezium-connect.sh", build)
        self.assertEqual(publish.count("github.ref == 'refs/heads/main'"), 2)  # publish and merge

    def test_pinned_digest_smoke_covers_the_chart_on_both_architectures(self):
        text = (ROOT / ".github/workflows/debezium-connect-pin.yml").read_text()
        self.assertEqual(text.count("gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml"), 3)
        for needle in ("linux-amd64", "linux-arm64", "smoke-debezium-connect.sh", "permissions:\n  contents: read\n"):
            self.assertIn(needle, text)
        self.assertNotRegex(text, r"packages: write|secrets\.|--push|docker push")


if __name__ == "__main__":
    unittest.main()
