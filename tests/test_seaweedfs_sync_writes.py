#!/usr/bin/env python3
"""D-FSYNC-4 (#412): SeaweedFS data is written synchronously through the filesystem sync attribute.

Offline render checks, no cluster:
1. default: two init containers set `chattr +S` before SeaweedFS starts: `sync-data-dir` flags the
   root-owned data directory itself and fails closed when the flag did not take; `sync-data-files`
   flags every file and directory inside;
2. least privilege: `sync-data-dir` runs as root (the owner of the local-path `/data`) with no
   capability; `sync-data-files` runs as the SeaweedFS uid with no capability; both on a
   read-only root filesystem;
3. the main container keeps its non-root, capability-free security context;
4. the commands are byte-identical to the ones the scratch crash test measured
   (scripts/ops/seaweedfs-fsync-crash-test.sh), so the evidence matches what ships;
5. `seaweedfs.syncWrites=false` renders the clearing commands instead (the rollback path).
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
CRASH_TEST = ROOT / "scripts/ops/seaweedfs-fsync-crash-test.sh"


def statefulset(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    (sts,) = [d for d in yaml.safe_load_all(out)
              if d and d["kind"] == "StatefulSet" and d["metadata"]["name"] == "seaweedfs"]
    return sts["spec"]["template"]["spec"]


def init(spec, name):
    (container,) = [c for c in spec["initContainers"] if c["name"] == name]
    return container


def crash_test_command(variable):
    match = re.search(rf"^{variable}='(.*)'$", CRASH_TEST.read_text(), re.M)
    assert match, variable
    return match.group(1)


class SeaweedfsSyncWritesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = statefulset()

    def test_both_steps_run_before_seaweedfs_on_the_data_volume(self):
        names = [c["name"] for c in self.spec["initContainers"]]
        self.assertLess(names.index("sync-data-dir"), names.index("sync-data-files"))
        main = self.spec["containers"][0]
        self.assertIn({"name": "seaweedfs-data", "mountPath": "/data"}, main["volumeMounts"])
        for name in ("sync-data-dir", "sync-data-files"):
            container = init(self.spec, name)
            self.assertEqual(container["volumeMounts"], [{"name": "seaweedfs-data", "mountPath": "/data"}])
            self.assertEqual(container["image"], main["image"])
            self.assertEqual(container["command"][:2], ["sh", "-c"])

    def test_directory_step_fails_closed(self):
        script = init(self.spec, "sync-data-dir")["command"][-1]
        self.assertTrue(script.startswith("set -eu;"))
        self.assertIn("chattr +S /data;", script)
        # An empty lsattr output (no flag support) must fail too: require a line that shows S.
        self.assertIn('lsattr -d /data | awk "\\$1 ~ /S/ { ok = 1 } END { exit !ok }"', script)
        self.assertNotIn("||", script)
        files = init(self.spec, "sync-data-files")["command"][-1]
        self.assertTrue(files.startswith("set -eu;"))
        self.assertIn("-exec chattr +S {} +", files)
        self.assertIn("-path /data/lost+found -prune", files)
        self.assertIn('! -user 1000 -print); [ -z "$foreign" ];', files)
        self.assertIn('[ "$total" -eq "$flagged" ];', files)
        self.assertNotIn("||", files)

    def test_least_privilege_per_step(self):
        directory = init(self.spec, "sync-data-dir")["securityContext"]
        self.assertEqual(directory["capabilities"], {"drop": ["ALL"]})
        self.assertEqual(directory["runAsUser"], 0)
        files = init(self.spec, "sync-data-files")["securityContext"]
        self.assertEqual(files["capabilities"], {"drop": ["ALL"]})
        self.assertEqual(files["runAsUser"], 1000)
        self.assertIs(files["runAsNonRoot"], True)
        for context in (directory, files):
            self.assertIs(context["allowPrivilegeEscalation"], False)
            self.assertIs(context["readOnlyRootFilesystem"], True)
            self.assertEqual(context["seccompProfile"], {"type": "RuntimeDefault"})
            self.assertNotIn("privileged", context)

    def test_main_container_stays_unprivileged(self):
        self.assertEqual(self.spec["securityContext"]["runAsUser"], 1000)
        self.assertIs(self.spec["securityContext"]["runAsNonRoot"], True)
        main = self.spec["containers"][0]["securityContext"]
        self.assertEqual(main["capabilities"], {"drop": ["ALL"]})
        self.assertNotIn("runAsUser", main)

    def test_commands_match_the_measured_crash_test(self):
        self.assertEqual(init(self.spec, "sync-data-dir")["command"][-1], crash_test_command("SYNC_DIR_CMD"))
        self.assertEqual(init(self.spec, "sync-data-files")["command"][-1], crash_test_command("SYNC_FILES_CMD"))

    def test_disabling_renders_the_clearing_commands(self):
        spec = statefulset("--set", "seaweedfs.syncWrites=false")
        directory = init(spec, "sync-data-dir")["command"][-1]
        files = init(spec, "sync-data-files")["command"][-1]
        self.assertIn("chattr -S /data", directory)
        self.assertIn("-exec chattr -S {} +", files)
        for script in (directory, files):
            self.assertNotIn("+S", script)


if __name__ == "__main__":
    unittest.main()
