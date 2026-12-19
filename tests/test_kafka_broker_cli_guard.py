#!/usr/bin/env python3
"""#613: no Kafka JVM CLI inside a Kafka pod, and the clickstream-gen Kafka probe that replaces it.

On 2026-12-07 a `kubectl exec` of a Kafka CLI (kafka-*.sh starts a second JVM) inside broker beluga-kafka-mixed-0
pushed the broker container over its 2Gi limit and it was OOMKilled (docs/mistakes-log.md). Offline checks:
1. no tracked script under tests/, scripts/, demo/ or csp/ (or the Makefile), and no operator instruction under
   docs/ (history records excepted: mistakes-log, ADRs, dated superpowers plans/specs), execs into a beluga-kafka-*
   pod (brokers, entity operator) and runs kafka-*.sh, kafka-run-class or anything from /opt/kafka/bin; the detector
   catches the three removed call sites (fixtures) and passes the remaining legitimate execs (bash /dev/tcp
   probes into a broker, the probe in clickstream-gen);
2. tests/02, tests/42 and scripts/ops/pipeline_e2e.py read Kafka through scripts/common/kafka_probe.py in
   clickstream-gen;
3. the probe validates its arguments before any network access, prints kafka-get-offsets style lines, fails on
   a topic without partitions, renders null keys/values like the console consumer, and imports no Kafka client
   at module load (it runs only in the pod);
4. its topic-configs mode (the read-only replacement for kafka-configs.sh --describe, docs/data-lifecycle-policy.md)
   prints <topic>:<config>=<value> lines, hides sensitive values, fails closed on a resource error or a missing
   topic, and the probe calls no mutating admin API.
"""
import ast
import importlib.util
import re
import signal
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPES = ("tests", "scripts", "demo", "csp", "Makefile", "docs")
# History records keep the removed commands verbatim (what was run, what broke); they are not instructions.
# CHANGELOG*.md is outside the scopes for the same reason.
HISTORY = ("docs/mistakes-log", "docs/adr/", "docs/superpowers/plans/", "docs/superpowers/specs/")
KAFKA_POD = re.compile(r"beluga-kafka-[A-Za-z0-9-]*")
JVM_CLI = re.compile(r"kafka-[a-z-]+\.sh|kafka-run-class|/opt/kafka/bin/|\bbin/kafka-")
EXEC = re.compile(r"\bexec\b")
# Characters around a Kafka pod name that count as the same command (a Python argv list spans a few lines).
WINDOW = 400


def code(text):
    """Drop whole-line comments (history notes may name the removed CLI) and join shell line continuations."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return re.sub(r"\\\n\s*", " ", "\n".join(lines))


def offenders(text):
    """Snippets where an exec into a beluga-kafka-* pod runs a Kafka JVM CLI."""
    body = code(text)
    found = []
    for match in KAFKA_POD.finditer(body):
        window = body[max(0, match.start() - WINDOW):match.end() + WINDOW]
        if EXEC.search(window) and JVM_CLI.search(window):
            found.append(" ".join(body[match.start():match.end() + 120].split()))
    return found


SKIP_DIRS = {"__pycache__", "node_modules", ".terraform", ".venv", ".git"}


def scanned(*scopes):
    """Every file under the scopes (a directory walk, so it also runs on a source tarball without .git)."""
    files = []
    for scope in scopes:
        top = ROOT / scope
        if top.is_file():
            files.append(scope)
            continue
        for path in sorted(top.rglob("*")):
            if path.is_file() and not SKIP_DIRS & set(path.relative_to(ROOT).parts):
                files.append(path.relative_to(ROOT).as_posix())
    return files


REMOVED_CALL_SITES = {
    "tests/02 step 4": '''CDC_TOPICS=$(kubectl -n streaming exec beluga-kafka-mixed-0 -- \\
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list 2>/dev/null \\
  | grep -c "^cdc\\.shop\\." || true)''',
    "tests/42 offset_sum": '''offset_sum() {
  kubectl -n "${NS}" exec beluga-kafka-mixed-0 -c kafka -- \\
    /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:9092 --topic "$1" --time -1 2>/dev/null |
    awk -F: '{ s += $3 } END { print s + 0 }'
}''',
    "pipeline_e2e indirect tool": '''        def kafka(tool, *args, timeout=60):
            return kubectl('-n', 'streaming', 'exec', 'beluga-kafka-mixed-0', '--',
                           '/opt/kafka/bin/' + tool + '.sh', '--bootstrap-server',
                           'localhost:9092', *args, timeout=timeout)''',
    "pipeline_e2e console consumer": '''                args = ['kubectl', '--request-timeout=30s', '-n', 'streaming', 'exec',
                        'beluga-kafka-mixed-0', '--', '/opt/kafka/bin/kafka-console-consumer.sh',
                        '--bootstrap-server', 'localhost:9092', '--topic', 'cdc.shop.public.orders']''',
    "entity operator, run-class": 'kubectl -n streaming exec deploy/beluga-kafka-entity-operator -- bin/kafka-run-class.sh x',
}
ALLOWED = {
    "broker bash /dev/tcp": '''  kubectl -n "${NS}" exec "$1" -c kafka -- timeout 6 bash -c "exec 3<>/dev/tcp/$2/$3"
  rc="$(bash_tcp beluga-kafka-mixed-0 "${h}" "${port}")"''',
    "probe in clickstream-gen": '''  kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - "$@" < "${KAFKA_PROBE}"
  BOOTSTRAP="beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local"''',
    "KafkaTopic CR read": "kubectl -n streaming get kafkatopic -l strimzi.io/cluster=beluga-kafka",
    "history comment": "# tests/02 used to exec kafka-topics.sh inside beluga-kafka-mixed-0 (#613)",
}


def load_probe():
    spec = importlib.util.spec_from_file_location("kafka_probe", ROOT / "scripts/common/kafka_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoBrokerJvmCli(unittest.TestCase):
    def test_detector_catches_removed_call_sites(self):
        for name, snippet in REMOVED_CALL_SITES.items():
            with self.subTest(name):
                self.assertTrue(offenders(snippet), name)

    def test_detector_passes_legitimate_execs(self):
        for name, snippet in ALLOWED.items():
            with self.subTest(name):
                self.assertEqual(offenders(snippet), [], name)

    def test_repository_has_no_kafka_jvm_cli_exec(self):
        this = Path(__file__).resolve().relative_to(ROOT).as_posix()
        files = [p for p in scanned(*SCOPES) if p != this and not p.startswith(HISTORY)]
        self.assertIn("tests/02-ingest-cdc.sh", files)
        self.assertIn("docs/data-lifecycle-policy.md", files)
        self.assertNotIn("docs/mistakes-log.md", files)
        problems = {}
        for path in files:
            try:
                text = (ROOT / path).read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            hits = offenders(text)
            if hits:
                problems[path] = hits
        self.assertEqual(problems, {}, "exec a Kafka JVM CLI in a beluga-kafka-* pod (OOMKill risk, #613); use "
                                       "scripts/common/kafka_probe.py in clickstream-gen or KafkaTopic CRs")

    def test_history_exclusion_is_still_needed(self):
        # If the history records stop matching, the exclusion is dead weight and should go (keeps it honest).
        hits = [p for p in scanned("docs") if p.startswith(HISTORY) and p.endswith(".md")
                and offenders((ROOT / p).read_text(encoding="utf-8"))]
        self.assertIn("docs/mistakes-log.md", hits)

    def test_retention_check_uses_the_probe(self):
        # docs/data-lifecycle-policy*.md told operators to describe topic configs with the Kafka CLI (#613 pattern).
        for path in ("docs/data-lifecycle-policy.md", "docs/data-lifecycle-policy-ko.md"):
            with self.subTest(path):
                text = (ROOT / path).read_text(encoding="utf-8")
                self.assertIn("kafka_probe.py", text)
                self.assertIn("topic-configs", text)
                # Every CDC topic with a declared retention, heartbeats included (1-day), is in the copyable command.
                command = text.split("topic-configs", 1)[1].split("<", 1)[0]
                for topic in ("cdc.shop.public.orders", "cdc.shop.public.customers",
                              "cdc.shop.public.cdc_heartbeat", "__debezium-heartbeat.cdc.shop"):
                    self.assertIn(topic, command)

    def test_live_checks_use_the_probe(self):
        for path in ("tests/02-ingest-cdc.sh", "tests/42-streaming-netpol.sh", "scripts/ops/pipeline_e2e.py"):
            with self.subTest(path):
                text = (ROOT / path).read_text(encoding="utf-8")
                self.assertIn("kafka_probe.py", text)
                self.assertIn("deploy/clickstream-gen", text)


class KafkaProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_import_needs_no_kafka_client(self):
        tree = ast.parse((ROOT / "scripts/common/kafka_probe.py").read_text(encoding="utf-8"))
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        names = {a.name for n in top for a in n.names} | {n.module for n in top if isinstance(n, ast.ImportFrom)}
        self.assertFalse({n for n in names if n and n.split(".")[0] == "kafka"}, names)

    def test_argument_validation(self):
        parse = self.probe.parse
        self.assertEqual(parse(["topics", "cdc.shop."]), ("topics", ["cdc.shop."]))
        self.assertEqual(parse(["end-offsets", "a", "b"]), ("end-offsets", ["a", "b"]))
        self.assertEqual(parse(["topic-configs", "a", "b"]), ("topic-configs", ["a", "b"]))
        self.assertEqual(parse(["placement", "a", "b"]), ("placement", ["a", "b"]))
        self.assertEqual(parse(["consume", "t", "0", "42", "30"]), ("consume", ["t", 0, 42, 30]))
        for argv in ([], ["bogus"], ["topics"], ["topics", ""], ["end-offsets"], ["topic-configs"],
                     ["topic-configs", "a", ""], ["placement"], ["placement", "a", ""],
                     ["consume", "t", "0", "42"],
                     ["consume", "t", "-1", "0", "30"], ["consume", "t", "0", "x", "30"],
                     ["consume", "t", "0", "0", "0"], ["consume", "t", "0", "0", "301"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                parse(argv)

    def test_offset_lines_format_and_empty_topic(self):
        tp = type("TP", (), {})
        def part(n):
            p = tp()
            p.partition = n
            return p
        self.assertEqual(self.probe.offset_lines("t", {part(1): 7, part(0): 5}), ["t:0:5", "t:1:7"])
        with self.assertRaisesRegex(RuntimeError, "no partitions"):
            self.probe.offset_lines("t", {})

    def test_record_text(self):
        self.assertEqual(self.probe.text(None), "null")
        self.assertEqual(self.probe.text(b'{"a":\n1}\t'), '{"a": 1} ')

    def test_topic_config_lines(self):
        # DescribeConfigs v1/v2 entry: (name, value, read_only, config_source, is_sensitive, synonyms); v0 has
        # is_default in place of config_source. Responses arrive in any order; lines follow the requested topics.
        def response(*resources):
            return type("Resp", (), {"resources": list(resources)})()
        orders = (0, None, 2, "o", [("retention.ms", "604800000", False, 1, False, []),
                                     ("cleanup.policy", "delete", False, 1, False, []),
                                     ("secret.thing", "s3cr3t", False, 1, True, []),
                                     ("empty.thing", None, False, 5, False, [])])
        beat = (0, "", 2, "h", [("retention.ms", "86400000", False, True, False)])  # v0 shape
        lines = self.probe.config_lines(["o", "h"], [response(beat), response(orders)])
        self.assertEqual(lines, ["o:cleanup.policy=delete", "o:empty.thing=null", "o:retention.ms=604800000",
                                 "o:secret.thing=[hidden]", "h:retention.ms=86400000"])
        self.assertNotIn("s3cr3t", "\n".join(lines))
        with self.assertRaisesRegex(RuntimeError, "error 29 Topic authorization failed"):
            self.probe.config_lines(["o"], [response((29, "Topic authorization failed", 2, "o", []))])
        with self.assertRaisesRegex(RuntimeError, "no configs returned for topic h"):
            self.probe.config_lines(["o", "h"], [response(orders)])
        with self.assertRaisesRegex(RuntimeError, "no configs returned for topic o"):
            self.probe.config_lines(["o"], [response((0, None, 2, "o", []))])

    def test_placement_lines(self):
        # DescribeTopics entries as kafka-python's describe_topics returns them (read live 2026-12-19).
        def topic(name, *parts, error=0):
            return {"error_code": error, "topic": name, "is_internal": False, "partitions": [
                {"error_code": 0, "partition": n, "leader": leader, "replicas": replicas, "isr": isr,
                 "offline_replicas": []} for n, leader, replicas, isr in parts]}
        spread = topic("o", (1, 2, [2], [2]), (0, 0, [0], [0]))
        single = topic("h", (0, 1, [1], [1]))
        lines = self.probe.placement_lines(["o", "h"], [single, spread])
        self.assertEqual(lines, ["o:0:leader=0:replicas=0:isr=0", "o:1:leader=2:replicas=2:isr=2",
                                 "h:0:leader=1:replicas=1:isr=1"])
        replicated = topic("r", (0, 0, [0, 1, 2], [0, 1]))
        self.assertEqual(self.probe.placement_lines(["r"], [replicated]), ["r:0:leader=0:replicas=0,1,2:isr=0,1"])
        with self.assertRaisesRegex(RuntimeError, "describe of o failed: error 3"):
            self.probe.placement_lines(["o"], [topic("o", error=3)])
        with self.assertRaisesRegex(RuntimeError, "no partitions returned for topic h"):
            self.probe.placement_lines(["o", "h"], [spread])
        broken = topic("o", (0, 0, [0], [0]))
        broken["partitions"][0]["error_code"] = 9
        with self.assertRaisesRegex(RuntimeError, "describe of o:0 failed: error 9"):
            self.probe.placement_lines(["o"], [broken])

    def test_probe_calls_no_mutating_admin_api(self):
        source = (ROOT / "scripts/common/kafka_probe.py").read_text(encoding="utf-8")
        calls = {n.func.attr for n in ast.walk(ast.parse(source))
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertIn("describe_configs", calls)
        self.assertIn("describe_topics", calls)
        mutating = {"alter_configs", "incremental_alter_configs", "create_topics", "delete_topics",
                    "create_partitions", "create_acls", "delete_acls", "delete_records", "commit",
                    "send", "alter_partition_reassignments", "delete_consumer_groups"}
        self.assertFalse(calls & mutating, calls & mutating)

    def test_watchdog_bounds_a_hung_run(self):
        # A Kafka call that never returns must end the probe (exit 1, one line), not hang the calling test. The
        # handler exits instead of raising, because kafka-python catches exceptions inside SCRAM/socket I/O.
        self.assertEqual(self.probe.watchdog_seconds("end-offsets", ["t"]), self.probe.WATCHDOG_SECONDS)
        self.assertEqual(self.probe.watchdog_seconds("topic-configs", ["t"]), self.probe.WATCHDOG_SECONDS)
        self.assertEqual(self.probe.watchdog_seconds("consume", ["t", 0, 0, 30]), self.probe.WATCHDOG_SECONDS + 30)
        exits = []

        def fake_exit(code):
            exits.append(code)
            raise KeyboardInterrupt  # stands in for the process ending; not an Exception, like os._exit

        def swallowing_run(mode, args):
            # Mimics kafka-python: catches everything an exception-raising handler could throw, then keeps waiting.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    time.sleep(0.05)
                except Exception:
                    pass

        original = self.probe.run, self.probe.watchdog_seconds, self.probe._exit
        self.probe.run, self.probe.watchdog_seconds, self.probe._exit = swallowing_run, (lambda mode, args: 1), fake_exit
        try:
            started = time.monotonic()
            with self.assertRaises(KeyboardInterrupt):
                self.probe.main(["topics", "cdc."])
            self.assertLess(time.monotonic() - started, 4)
            self.assertEqual(exits, [1])
        finally:
            self.probe.run, self.probe.watchdog_seconds, self.probe._exit = original
            signal.alarm(0)
            signal.signal(signal.SIGALRM, signal.SIG_DFL)

if __name__ == "__main__":
    unittest.main()
