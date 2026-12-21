#!/usr/bin/env python3
"""#125: pod log scan of the netpol live tests with a reviewed cold-start allowlist (offline, no cluster).

tests/45 and 46 fail on any network-failure line in a pod's log since start. A cluster cold start left
victoria-metrics-0's scrape timeouts in its log (2026-12-14T22:46-22:51Z) and kept tests/46 red until a restart of a
stateful workload. A generic pre-Ready warning window would have hidden #690 (Grafana's one-shot plugin-key fetch to
grafana.com timing out at every start under a missing allow), so only allowlisted cold-start patterns are downgraded.

1. Behaviour: scan_pod_log (scripts/common/log-scan.sh) against a fake kubectl serving a canned log and pod status:
   clean passes; a non-allowlisted match fails before or after Ready (the #690 replay); an allowlisted VictoriaMetrics
   scrape timeout before its container start + grace warns (count, at most 3 samples), after it fails; strict mode on
   a restart, a readiness flap, a pod that is not Ready or has no/malformed times; a slow sidecar does not widen the
   main container's window; recently started fails ("re-run after"); UTC offsets compare as instants; a failed
   `kubectl logs` fails; the grace is env-overridable, capped and validated; python stderr is not parsed as output;
   the log is read with --timestamps and --prefix, never --since or --previous.
2. The allowlist regex matches VictoriaMetrics' real scrape-error format (line read from victoria-metrics-0).
3. Wiring: tests/45 and 46 source the helper and use it instead of their old whole-log grep.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts/common/log-scan.sh"
LOGGING = ROOT / "scripts/common/logging.sh"
SOURCE = 'source "${SCRIPT_DIR}/../scripts/common/log-scan.sh"'
# tests/46's GENERIC pattern.
PATTERN = "i/o timeout|context deadline exceeded|ETIMEDOUT|EAI_AGAIN|connection timed out|Connection timed out|No route to host"
WIRED = ("45-iam-netpol.sh", "46-platform-system-netpol.sh")

FAKE_KUBECTL = r'''#!PYTHON
"""Fake kubectl: `logs` prints $FAKE_STATE's log (or fails); `get pod` prints its status string (or fails)."""
import json, os, sys

with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write("kubectl " + " ".join(sys.argv[1:]) + "\n")
args = sys.argv[1:]
with open(os.environ["FAKE_STATE"]) as fh:
    state = json.load(fh)
if len(args) >= 4 and args[0] == "-n" and args[2] == "logs":
    if "logs_err" in state:
        sys.stderr.write(state["logs_err"] + "\n")
        sys.exit(1)
    sys.stdout.write(state["log"])
    sys.exit(0)
if len(args) >= 4 and args[0] == "-n" and args[2:4] == ["get", "pod"]:
    if "status_err" in state:
        sys.stderr.write(state["status_err"] + "\n")
        sys.exit(1)
    sys.stdout.write(state["status"])
    sys.exit(0)
sys.stderr.write("fake kubectl: unexpected call " + " ".join(args) + "\n")
sys.exit(3)
'''


def utc(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def kubelet_ts(epoch, hours=9):
    """The kubelet's timestamp: the node zone (+09:00 on the lab) with nanoseconds."""
    sign = "+" if hours >= 0 else "-"
    local = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch + hours * 3600))
    return f"{local}.046675699{sign}{abs(hours):02d}:00"


def vm_scrape(epoch, err="i/o timeout", pod="victoria-metrics-0", container="victoria-metrics", hours=9):
    """A VictoriaMetrics scrape error in the real format (victoria-metrics-0, 2026-12-21), error text varied."""
    app = time.strftime("%Y-%m-%dT%H:%M:%S.046Z", time.gmtime(epoch))
    return (f"[pod/{pod}/{container}] {kubelet_ts(epoch, hours)} {app}\twarn\t"
            "VictoriaMetrics/lib/promscrape/scrapework.go:431\tcannot scrape target "
            '"http://grafana.platform-system.svc.cluster.local:3000/metrics" '
            '({instance="grafana.platform-system.svc.cluster.local:3000",job="grafana"}) 1 out of 1 times during '
            '-promscrape.suppressScrapeErrorsDelay=0s; the last error: cannot perform request to '
            '"http://grafana.platform-system.svc.cluster.local:3000/metrics": Get '
            f'"http://grafana.platform-system.svc.cluster.local:3000/metrics": dial tcp4 10.43.1.2:3000: {err}')


def grafana_690(epoch):
    """The #690 replay: Grafana's one-shot plugin-key fetch timing out at start."""
    return (f"[pod/grafana-65c97fd9c8-6n7hx/grafana] {kubelet_ts(epoch)} logger=plugin.signature.key t={utc(epoch)} "
            'level=error msg="Error retrieving plugin manifest key" error="Get \\"https://grafana.com/api/plugins/'
            'ci/keys\\": dial tcp 34.120.177.193:443: i/o timeout"')


def shells():
    """Every distinct bash available: CI's bash 5 and, on macOS, /bin/bash 3.2 (the netpol tests run on the host)."""
    found = []
    for candidate in (shutil.which("bash"), "/bin/bash"):
        if candidate and os.path.exists(candidate) and os.path.realpath(candidate) not in map(os.path.realpath, found):
            found.append(candidate)
    return found


NOW = int(time.time())
START = NOW - 3600  # the main container started an hour ago
READY = START + 11  # and the pod was Ready 11s later (as victoria-metrics-0 on 2026-12-18)


def status(ready="True", ready_at=READY, containers=(("victoria-metrics", 0, START),)):
    cs = "".join(f"{n}={r}={utc(s) if isinstance(s, int) else s};" for n, r, s in containers)
    return f"{ready}|{utc(ready_at) if isinstance(ready_at, int) else ready_at}|{cs}"


COLD = [vm_scrape(START - 5 + i * 30) for i in range(5)]  # START-5 .. START+115, all before START+120


class ScanBehaviourTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        kubectl = self.tmp / "kubectl"
        kubectl.write_text(FAKE_KUBECTL.replace("#!PYTHON", f"#!{sys.executable}"), encoding="utf-8")
        kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "log"

    def scan(self, shell, lines=(), pod="victoria-metrics-0", st=None, grace=None, **extra):
        state = {"log": "".join(f"{x}\n" for x in lines), "status": status() if st is None else st, **extra}
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        # python3 for the classifier is whatever runs this test (CI and the host may differ).
        env = dict(os.environ, PATH=f"{self.tmp}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                   FAKE_STATE=str(self.state), FAKE_LOG=str(self.log))
        env.pop("BELUGA_LOG_READY_GRACE_SECONDS", None)
        if grace is not None:
            env["BELUGA_LOG_READY_GRACE_SECONDS"] = grace
        return subprocess.run([shell, "-c", f'set -euo pipefail; source "{LOGGING}"; source "{LIB}"; '
                               'if scan_pod_log platform-system "$2" "$1"; then '
                               'echo "RC=0 NOTE=${LOG_SCAN_NOTE}"; else echo "RC=1"; fi', "_", PATTERN, pod],
                              capture_output=True, text=True, env=env, timeout=30)

    def assertRc(self, proc, rc):
        self.assertIn(f"RC={rc}", proc.stdout, proc.stdout + proc.stderr)

    def each_shell(self):
        for shell in shells():
            with self.subTest(shell=shell):
                yield shell

    def test_clean_log_passes(self):
        for shell in self.each_shell():
            proc = self.scan(shell, [vm_scrape(START + 600, err="connect: no route to host")], st="False||")
            self.assertRc(proc, 0)
            self.assertIn("NOTE=clean log", proc.stdout)
            calls = self.log.read_text()
            self.assertIn("-n platform-system logs victoria-metrics-0 --all-containers --prefix --timestamps", calls)
            self.assertNotIn("--since", calls)
            self.assertNotIn("--previous", calls)

    def test_allowlisted_cold_start_warns(self):
        for shell in self.each_shell():
            proc = self.scan(shell, COLD)
            self.assertRc(proc, 0)
            self.assertIn("[WARN]", proc.stdout)
            self.assertIn("victoria-metrics-0: 5 network-failure line(s), allowlisted cold-start pattern", proc.stdout)
            self.assertIn("+ 120s", proc.stdout)
            for sample in COLD[2:]:
                self.assertIn(sample, proc.stdout)
            for older in COLD[:2]:
                self.assertNotIn(older, proc.stdout, "at most 3 samples")
            self.assertIn("5 allowlisted cold-start line(s)", proc.stdout)
            self.assertEqual(proc.stderr, "")

    def test_other_timeout_errors_of_the_allowlist(self):
        for shell in self.each_shell():
            for err in ("context deadline exceeded", "connect: connection timed out"):
                proc = self.scan(shell, [vm_scrape(START + 30, err=err)])
                self.assertRc(proc, 0)

    def test_grafana_690_replay_fails_before_ready(self):
        line = grafana_690(START + 2)
        st = status(containers=(("grafana", 0, START),))
        for shell in self.each_shell():
            proc = self.scan(shell, [line], pod="grafana-65c97fd9c8-6n7hx", st=st)
            self.assertRc(proc, 1)
            self.assertIn("not on the reviewed cold-start allowlist", proc.stderr)
            self.assertIn(line, proc.stderr)

    def test_non_allowlisted_line_in_the_vm_pod_fails(self):
        # Same pod, a different message (not a scrape error), or the scrape format in another container or pod.
        other = f"[pod/victoria-metrics-0/victoria-metrics] {kubelet_ts(START + 5)} remote write: i/o timeout"
        cases = {"message": ([other], "victoria-metrics-0"),
                 "container": ([vm_scrape(START + 5, container="sidecar")], "victoria-metrics-0"),
                 "pod": ([vm_scrape(START + 5, pod="vmalert-1")], "vmalert-1")}
        for shell in self.each_shell():
            for name, (lines, pod) in cases.items():
                with self.subTest(case=name):
                    proc = self.scan(shell, COLD[:1] + lines, pod=pod)
                    self.assertRc(proc, 1)
                    self.assertIn("not on the reviewed cold-start allowlist", proc.stderr)

    def test_pod_name_is_matched_in_full(self):
        # victoria-metrics-evil-0 shares the prefix but is not victoria-metrics-<ordinal>.
        for shell in self.each_shell():
            for pod in ("victoria-metrics-evil-0", "victoria-metrics-0x", "xvictoria-metrics-0"):
                with self.subTest(pod=pod):
                    proc = self.scan(shell, [vm_scrape(START + 5, pod=pod)], pod=pod)
                    self.assertRc(proc, 1)
                    self.assertIn("not on the reviewed cold-start allowlist", proc.stderr)
            self.assertRc(self.scan(shell, [vm_scrape(START + 5, pod="victoria-metrics-12")],
                                    pod="victoria-metrics-12"), 0)

    def test_scrape_text_embedded_later_in_a_message_fails(self):
        # The message must start with VictoriaMetrics' own "<ts>\twarn\t...cannot scrape target" layout.
        prefix, kts, msg = vm_scrape(START + 5).split(" ", 2)
        embedded = [f"{prefix} {kts} level=error msg=relayed {msg}",
                    f"{prefix} {kts} {msg.replace(chr(9) + 'warn' + chr(9), chr(9) + 'error' + chr(9))}"]
        for shell in self.each_shell():
            for line in embedded:
                with self.subTest(line=line[:90]):
                    proc = self.scan(shell, [line])
                    self.assertRc(proc, 1)
                    self.assertIn("not on the reviewed cold-start allowlist", proc.stderr)

    def test_allowlisted_line_after_start_plus_grace_fails(self):
        late = vm_scrape(START + 120)
        for shell in self.each_shell():
            proc = self.scan(shell, COLD + [late])
            self.assertRc(proc, 1)
            self.assertIn("allowlisted pattern at or after its container start + 120s", proc.stderr)
            self.assertIn(late, proc.stderr)
            self.assertNotIn(COLD[-1], proc.stderr, "only the late lines are the failure")

    def test_persistent_scrape_failure_fails(self):
        lines = [vm_scrape(START + i * 30) for i in range(100)]
        for shell in self.each_shell():
            proc = self.scan(shell, lines)
            self.assertRc(proc, 1)
            self.assertIn(lines[-1], proc.stderr)

    def test_restart_is_strict(self):
        for shell in self.each_shell():
            proc = self.scan(shell, COLD[:1], st=status(containers=(("victoria-metrics", 1, START),)))
            self.assertRc(proc, 1)
            self.assertIn("strict", proc.stderr)
            self.assertIn("victoria-metrics restarted 1x", proc.stderr)

    def test_readiness_flap_is_strict(self):
        for shell in self.each_shell():
            proc = self.scan(shell, COLD[:1], st=status(ready_at=START + 121))
            self.assertRc(proc, 1)
            self.assertIn("readiness flap or late container", proc.stderr)

    def test_slow_sidecar_does_not_widen_the_main_window(self):
        # The sidecar started 100s after the main container and Ready followed it; the main container's scrape timeout
        # at START+150 is after its own START+120 even though it is before sidecar start + 120 and close to Ready.
        st = status(ready_at=START + 105, containers=(("victoria-metrics", 0, START), ("sidecar", 0, START + 100)))
        for shell in self.each_shell():
            proc = self.scan(shell, [vm_scrape(START + 150)], st=st)
            self.assertRc(proc, 1)
            self.assertIn("at or after its container start", proc.stderr)
            proc = self.scan(shell, [vm_scrape(START + 110)], st=st)
            self.assertRc(proc, 0)

    def test_not_ready_or_unknown_times_are_strict(self):
        cases = {"not ready": status(ready="False"), "no condition": "||victoria-metrics=0=x;",
                 "no ready time": status(ready_at=""), "malformed ready": status(ready_at="yesterday"),
                 "no startedAt": status(containers=(("victoria-metrics", 0, ""),)), "no containers": status(containers=())}
        for shell in self.each_shell():
            for name, st in cases.items():
                with self.subTest(case=name):
                    proc = self.scan(shell, COLD[:1], st=st)
                    self.assertRc(proc, 1)
                    self.assertIn("strict", proc.stderr)
            proc = self.scan(shell, COLD[:1], status_err="Error from server")
            self.assertRc(proc, 1)

    def test_recently_started_fails_until_the_grace_has_passed(self):
        start = NOW - 30
        st = status(ready_at=start + 5, containers=(("victoria-metrics", 0, start),))
        for shell in self.each_shell():
            proc = self.scan(shell, [vm_scrape(start + 2)], st=st)
            self.assertRc(proc, 1)
            self.assertIn(f"re-run after {utc(start + 120)}", proc.stderr)

    def test_utc_offsets_compare_as_instants(self):
        # +09:00 makes an early line read later than the cutoff as text; -05:00 makes a late line read earlier.
        early = vm_scrape(START + 60, hours=9)
        late = vm_scrape(START + 300, hours=-5)
        for shell in self.each_shell():
            self.assertRc(self.scan(shell, [early]), 0)
            proc = self.scan(shell, [early, late])
            self.assertRc(proc, 1)
            self.assertIn(late, proc.stderr)
            self.assertNotIn(early, proc.stderr)

    def test_failed_kubectl_logs_fails(self):
        for shell in self.each_shell():
            proc = self.scan(shell, logs_err="Error from server (NotFound): pods not found")
            self.assertRc(proc, 1)
            self.assertIn("kubectl logs victoria-metrics-0 failed", proc.stderr)

    def test_grace_override_cap_and_validation(self):
        for shell in self.each_shell():
            proc = self.scan(shell, [vm_scrape(START + 60)], grace="30")
            self.assertRc(proc, 1)
            self.assertIn("+ 30s", proc.stderr)
            self.assertRc(self.scan(shell, [vm_scrape(START + 500)], grace="600"), 0)
            self.assertRc(self.scan(shell, COLD, grace=""), 0)  # empty means unset: the default applies
            self.assertRc(self.scan(shell, COLD, grace="0120"), 0)  # leading zero is decimal, not octal
            for bad in ("601", "99999", "2m", "-1"):
                proc = self.scan(shell, [], grace=bad)
                self.assertRc(proc, 1)
                self.assertIn("at most 600", proc.stderr)

    def test_python_stderr_is_not_parsed_as_output(self):
        # A classifier that writes to stderr and exits 0 must not have its stderr read as the verdict or lines.
        fake = self.tmp / "python3"
        fake.write_text(f"#!/bin/sh\necho 'VERDICT\twarn\tforged' >&2\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        for shell in self.each_shell():
            proc = self.scan(shell, [grafana_690(START + 2)], pod="grafana-x",
                             st=status(containers=(("grafana", 0, START),)))
            self.assertRc(proc, 1)  # merged stderr would put the forged warn verdict first
            self.assertIn("not on the reviewed cold-start allowlist", proc.stderr)


class AllowlistFormatTest(unittest.TestCase):
    # A scrape-error line read from victoria-metrics-0 on 2026-12-21 (kubelet prefix and timestamp included); its
    # error was "no route to host" (not allowlisted). The structure must match, only the error text decides.
    REAL = ('[pod/victoria-metrics-0/victoria-metrics] 2026-12-19T00:18:37.046675699+09:00 2026-12-18T15:18:37.046Z'
            '\twarn\tVictoriaMetrics/lib/promscrape/scrapework.go:431\tcannot scrape target '
            '"http://flink-cluster-metrics.streaming.svc.cluster.local:9249/metrics" '
            '({instance="flink-cluster-metrics.streaming.svc.cluster.local:9249",job="flink"}) 1 out of 1 times during '
            '-promscrape.suppressScrapeErrorsDelay=0s; the last error: cannot perform request to '
            '"http://flink-cluster-metrics.streaming.svc.cluster.local:9249/metrics": Get '
            '"http://flink-cluster-metrics.streaming.svc.cluster.local:9249/metrics": dial tcp4 10.43.17.91:9249: '
            'connect: no route to host; try -enableTCP6 command-line flag for dialing ipv6 addresses')

    def allowlist(self):
        text = LIB.read_text(encoding="utf-8")
        body = re.search(r"^LOG_SCAN_COLD_START_ALLOWLIST='(.*?)'$", text, re.S | re.M).group(1)
        return [e.split(None, 2) for e in body.splitlines() if e.strip()]

    def test_only_the_victoria_metrics_scrape_entry(self):
        entries = self.allowlist()
        self.assertEqual([(p, c) for p, c, _ in entries], [("victoria-metrics-[0-9]+", "victoria-metrics")],
                         "additions need review and evidence (see the comment above the allowlist)")

    def test_real_format_matches_only_with_a_timeout_error(self):
        podrx, _, rx = self.allowlist()[0]
        self.assertIsNotNone(re.fullmatch(podrx, "victoria-metrics-0"))
        msg = self.REAL.split(" ", 2)[2]  # the message after the kubelet prefix and timestamp, as the helper sees it
        self.assertIsNone(re.match(rx, msg), "no route to host is not a listed timeout")
        self.assertIsNotNone(re.match(rx, msg.replace("connect: no route to host", "i/o timeout")))
        self.assertIsNotNone(re.match(rx, msg.replace("connect: no route to host", "context deadline exceeded")))


class WiringTest(unittest.TestCase):
    def test_netpol_tests_use_the_scan(self):
        for name in WIRED:
            text = (ROOT / "tests" / name).read_text(encoding="utf-8")
            with self.subTest(name):
                self.assertIn(SOURCE, text)
                self.assertIn('scan_pod_log "${NS}" "${pod}"', text)
                self.assertIn("${LOG_SCAN_NOTE}", text)
                self.assertIn("#690", text, "the header says why only allowlisted patterns are downgraded")
                self.assertNotRegex(text, r'logs "\$\{pod\}" --all-containers --prefix 2>')

    def test_grace_constants(self):
        text = LIB.read_text(encoding="utf-8")
        self.assertIn("LOG_SCAN_READY_GRACE_DEFAULT=120", text)
        self.assertIn("LOG_SCAN_READY_GRACE_MAX=600", text)


if __name__ == "__main__":
    unittest.main()
