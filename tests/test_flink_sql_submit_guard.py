#!/usr/bin/env python3
"""#114 / D-KTLS-5a: the flink-sql-submit hook's resubmission guard, run for real with stub commands.

The rendered Job script is executed by `sh` with stubs for curl (Keycloak token, Lakekeeper warehouse,
Flink REST /overview and a scripted sequence of /jobs/overview answers), sleep and sql-client:
1. SUSPENDED counts as active (an HA session cluster shows it only while the JobManager shuts down);
2. a pipeline is submitted only when two /jobs/overview reads, GUARD_RECHECK_SECONDS apart, both succeed
   and both show it not active: missing in one read and present in the other means no submit;
3. a failed /jobs/overview read (first or re-check) exits non-zero and submits nothing (fail-closed);
4. FAILED/CANCELED/FINISHED pipelines are resubmitted (the intended recovery path).
"""
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
PIPELINES = ("events_sessionization", "cdc_orders", "cdc_customers")
FAIL = None  # a /jobs/overview read that fails (curl -sf exit 22)


def render_script():
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART)], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    (job,) = [d for d in yaml.safe_load_all(out)
              if d and d["kind"] == "Job" and d["metadata"]["name"] == "flink-sql-submit"]
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["command"][:2] == ["sh", "-c"], container["command"]
    return container["command"][2]


SCRIPT = render_script()


def overview(**states):
    """jobs/overview body in Flink's serialization order (name and state before the nested tasks object)."""
    return json.dumps({"jobs": [{"jid": f"j{i}", "name": f"beluga-{name}", "state": state,
                                 "start-time": 1, "tasks": {"running": 1}}
                                for i, (name, state) in enumerate(states.items())]}, separators=(",", ":"))


ALL_RUNNING = overview(**{p: "RUNNING" for p in PIPELINES})


def run_guard(reads):
    """Run the hook script; `reads` are the successive /jobs/overview answers (FAIL = curl error), the last
    one repeating. Returns (exit code, submitted pipeline names, sleep arguments, stdout)."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        stubs, src, work = tmp / "bin", tmp / "sql-src", tmp / "work"
        for d in (stubs, src):
            d.mkdir()
        for name in PIPELINES:
            (src / f"{name}.sql").write_text(f"SET 'pipeline.name' = 'beluga-{name}';\n")
        for i, body in enumerate(reads):
            (tmp / f"overview.{i}").write_text("FAIL" if body is FAIL else body)
        (tmp / "count").write_text("0")
        stub_curl = f"""#!/bin/sh
for a in "$@"; do url="$a"; done
case "$url" in
  *jobs/overview)
    n=$(cat {tmp}/count); echo $((n + 1)) > {tmp}/count
    f={tmp}/overview.$n; [ -f "$f" ] || f=$(ls {tmp}/overview.* | sort -t. -k2 -n | tail -1)
    if [ "$(cat "$f")" = FAIL ]; then exit 22; fi
    cat "$f" ;;
  *openid-connect/token) printf '{{"access_token":"t"}}' ;;
  *management/v1/warehouse) printf '[{{"name":"lake"}}]' ;;
  */overview) printf '{{}}' ;;
  *) exit 22 ;;
esac
"""
        files = {"curl": stub_curl,
                 "sleep": f"#!/bin/sh\necho \"$@\" >> {tmp}/sleeps\n",
                 "sql-client.sh": f"#!/bin/sh\nfor a in \"$@\"; do f=\"$a\"; done\nbasename \"$f\" .sql >> {tmp}/submitted\n"}
        for name, body in files.items():
            path = stubs / name
            path.write_text(body)
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        script = (SCRIPT.replace("/opt/flink/bin/sql-client.sh", str(stubs / "sql-client.sh"))
                  .replace("/sql-src/", f"{src}/").replace("/work/flink-sql", str(work)))
        env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "FLINK_S3_ACCESS_KEY": "a",
               "FLINK_S3_SECRET_KEY": "s", "FLINK_LAKEKEEPER_CLIENT_SECRET": "c"}
        proc = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True, timeout=60)
        read = lambda n: (tmp / n).read_text().split() if (tmp / n).exists() else []
        return proc.returncode, read("submitted"), read("sleeps"), proc.stdout + proc.stderr


class SubmitGuardTest(unittest.TestCase):
    def test_script_is_the_one_tested(self):
        self.assertIn("GUARD_RECHECK_SECONDS=30", SCRIPT)
        self.assertIn("|SUSPENDED)", SCRIPT)
        # The stubs replace exactly these paths; a moved path would make the test run something else.
        for path in ("/opt/flink/bin/sql-client.sh", "/sql-src/", "/work/flink-sql"):
            self.assertIn(path, SCRIPT)

    def test_all_running_submits_nothing(self):
        rc, submitted, sleeps, out = run_guard([ALL_RUNNING])
        self.assertEqual((rc, submitted, sleeps), (0, [], []), out)

    def test_suspended_counts_as_active(self):
        rc, submitted, _sleeps, out = run_guard([overview(**{p: "SUSPENDED" for p in PIPELINES})])
        self.assertEqual((rc, submitted), (0, []), out)
        self.assertIn("SKIP beluga-cdc_orders already SUSPENDED", out)

    def test_missing_in_one_read_is_not_submitted(self):
        # Advisory read, then per pipeline: first read, re-check. Each pipeline is absent in one of its two reads.
        absent = overview()
        rc, submitted, sleeps, out = run_guard([
            absent,                                  # advisory unmanaged-job check
            absent, ALL_RUNNING,                     # events_sessionization: missing, then RUNNING
            ALL_RUNNING,                             # cdc_orders: RUNNING on the first read
            absent, overview(cdc_customers="SUSPENDED"),  # cdc_customers: missing, then SUSPENDED
        ])
        self.assertEqual((rc, submitted), (0, []), out)
        self.assertEqual(sleeps, ["30", "30"])
        self.assertIn("SKIP beluga-events_sessionization RUNNING on re-check", out)

    def test_absent_in_both_reads_is_submitted_after_the_delay(self):
        rc, submitted, sleeps, out = run_guard([overview()])
        self.assertEqual((rc, submitted, sleeps), (0, list(PIPELINES), ["30"] * 3), out)

    def test_dead_pipelines_are_resubmitted(self):
        dead = overview(events_sessionization="FAILED", cdc_orders="CANCELED", cdc_customers="FINISHED")
        rc, submitted, _sleeps, out = run_guard([dead])
        self.assertEqual((rc, submitted), (0, list(PIPELINES)), out)

    def test_rest_failure_never_submits(self):
        for label, reads in (("first read", [ALL_RUNNING, FAIL]),
                             ("first read, re-check would succeed", [ALL_RUNNING, FAIL, overview()]),
                             ("re-check", [ALL_RUNNING, overview(), FAIL]),
                             ("advisory and first read", [FAIL])):
            with self.subTest(label):
                rc, submitted, _sleeps, out = run_guard(reads)
                self.assertNotEqual(rc, 0, out)
                self.assertEqual(submitted, [], out)
                self.assertIn("refusing to submit beluga-events_sessionization", out)


if __name__ == "__main__":
    unittest.main()
