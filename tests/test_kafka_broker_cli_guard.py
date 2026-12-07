#!/usr/bin/env python3
"""#613: no Kafka JVM CLI inside a Kafka pod, and the clickstream-gen Kafka probe that replaces it.

On 2026-12-07 a `kubectl exec` of a Kafka CLI (kafka-*.sh starts a second JVM) inside broker beluga-kafka-mixed-0
pushed the broker container over its 2Gi limit and it was OOMKilled (docs/mistakes-log.md). Offline checks:
1. no tracked script under tests/, scripts/, demo/ or csp/ (or the Makefile) execs into a beluga-kafka-* pod
   (brokers, entity operator) and runs kafka-*.sh, kafka-run-class or anything from /opt/kafka/bin; the detector
   catches the three removed call sites (fixtures) and passes the remaining legitimate execs (bash /dev/tcp
   probes into a broker, the probe in clickstream-gen);
2. tests/02, tests/42 and scripts/ops/pipeline_e2e.py read Kafka through scripts/common/kafka_probe.py in
   clickstream-gen;
3. the probe validates its arguments before any network access, prints kafka-get-offsets style lines, fails on
   a topic without partitions, renders null keys/values like the console consumer, and imports no Kafka client
   at module load (it runs only in the pod).
"""
import ast
import importlib.util
import re
import signal
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPES = ("tests", "scripts", "demo", "csp", "Makefile")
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
        files = [p for p in scanned(*SCOPES) if p != this]
        self.assertIn("tests/02-ingest-cdc.sh", files)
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
        self.assertEqual(parse(["consume", "t", "0", "42", "30"]), ("consume", ["t", 0, 42, 30]))
        for argv in ([], ["bogus"], ["topics"], ["topics", ""], ["end-offsets"], ["consume", "t", "0", "42"],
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

    def test_watchdog_bounds_a_hung_run(self):
        # A Kafka call that never returns must end the probe (exit 1, one line), not hang the calling test. The
        # handler exits instead of raising, because kafka-python catches exceptions inside SCRAM/socket I/O.
        self.assertEqual(self.probe.watchdog_seconds("end-offsets", ["t"]), self.probe.WATCHDOG_SECONDS)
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
