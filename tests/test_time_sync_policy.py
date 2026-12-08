#!/usr/bin/env python3
"""Offline fixtures for scripts/ci/check-time-sync.py (#45): the real repository passes; every way of
omitting, disabling or diverging from the approved time sources fails closed."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_time_sync", ROOT / "scripts/ci/check-time-sync.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

COPY_GLOBS = ("configs/time-sync/*", "tests/32-node-clock-sanity.sh", "scripts/colima/beluga-clock-guard.sh",
              *gate.PROVISIONING_GLOBS, *gate.CALLER_GLOBS)
SOURCEDIR_GUARD = (
    "if ! grep -Eq '^[[:space:]]*sourcedir[[:space:]]+/etc/chrony/sources\\.d/?[[:space:]]*$' /etc/chrony/chrony.conf; then\n"
    "  log_error \"/etc/chrony/chrony.conf does not read /etc/chrony/sources.d; the Beluga time sources would be ignored.\"\n"
    "  exit 1\n"
    "fi\n")
UP_WORKER = 'vagrant ssh "${worker}" -c "sudo BELUGA_TIME_ENV=vagrant bash /vagrant/scripts/cluster/01-node-prep.sh'
BASTION = "csp/kakao-cloud/terraform/templates/cloud-init-bastion.yaml.tftpl"
KAKAO_DIRECTIVE = "server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4"


class TimeSyncGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for pattern in COPY_GLOBS:
            for path in ROOT.glob(pattern):
                if path.is_file():
                    target = self.root / path.relative_to(ROOT)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)

    def tearDown(self):
        self.tmp.cleanup()

    def edit(self, rel, old, new, count=1):
        path = self.root / rel
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text, f"fixture anchor missing in {rel}: {old!r}")
        path.write_text(text.replace(old, new, count), encoding="utf-8")

    def assertFails(self, needle):
        errors = gate.check(self.root)
        self.assertTrue(any(needle in e for e in errors), f"expected {needle!r} in {errors}")

    def test_repository_passes(self):
        self.assertEqual(gate.check(ROOT), [])

    def test_copy_passes(self):
        self.assertEqual(gate.check(self.root), [])

    def test_policy_without_sources_fails(self):
        self.edit("configs/time-sync/policy.yaml", f"      - {KAKAO_DIRECTIVE}\n", "")
        self.edit("configs/time-sync/policy.yaml", "    approved:\n    node_prep_callers:\n      - csp",
                  "    approved: []\n    node_prep_callers:\n      - csp")
        self.assertFails("kakao: no approved time source")

    def test_noselect_source_fails(self):
        self.edit("configs/time-sync/policy.yaml", "pool pool.ntp.org iburst maxsources 4",
                  "pool pool.ntp.org iburst noselect")
        self.assertFails("disables its own source")

    def test_sources_file_extra_directive_fails(self):
        self.edit("configs/time-sync/vagrant.sources", "pool pool.ntp.org iburst maxsources 4\n",
                  "pool pool.ntp.org iburst maxsources 4\nserver time.example.net iburst\n")
        self.assertFails("configs/time-sync/vagrant.sources: directives")

    def test_sources_file_missing_fails(self):
        (self.root / "configs/time-sync/kakao.sources").unlink()
        self.assertFails("configs/time-sync/kakao.sources: missing")

    def test_unmanaged_environment_needs_reason(self):
        self.edit("configs/time-sync/policy.yaml", "    reason: >-\n", "    note: >-\n")
        self.assertFails("colima: an unmanaged environment needs a reason")

    def test_node_prep_without_time_sync_fails(self):
        self.edit(gate.NODE_PREP, "sudo systemctl enable --now chrony", "true")
        self.assertFails("does not enable chrony")

    def test_node_prep_wrong_install_path_fails(self):
        self.edit(gate.NODE_PREP, "/etc/chrony/sources.d/beluga.sources\n", "/tmp/beluga.sources\n")
        self.assertFails("does not install the sources file")

    def test_node_prep_extra_environment_fails(self):
        self.edit(gate.NODE_PREP, "  vagrant|kakao) ;;", "  vagrant|kakao|aws) ;;")
        self.assertFails("accepted BELUGA_TIME_ENV values")

    def test_node_prep_default_environment_fails(self):
        self.edit(gate.NODE_PREP, 'TIME_ENV="${BELUGA_TIME_ENV:-}"', 'TIME_ENV="${BELUGA_TIME_ENV:-vagrant}"')
        self.assertFails("without a default")

    def test_node_prep_inactive_chrony_not_fatal_fails(self):
        self.edit(gate.NODE_PREP, 'log_error "chrony is not active after configuration."\n  exit 1',
                  'log_warn "chrony is not active after configuration."')
        self.assertFails("does not fail when chrony is inactive")

    def test_caller_without_environment_fails(self):
        self.edit("scripts/up.sh", "sudo BELUGA_TIME_ENV=vagrant bash", "sudo bash")
        self.assertFails("scripts/up.sh:")

    def test_caller_with_wrong_environment_fails(self):
        self.edit("csp/kakao-cloud/scripts/kakao-up.sh", "BELUGA_TIME_ENV=kakao", "BELUGA_TIME_ENV=vagrant")
        self.assertFails("must get BELUGA_TIME_ENV=kakao")

    def test_caller_not_running_node_prep_fails(self):
        path = self.root / "scripts/up.sh"
        path.write_text("\n".join(l for l in path.read_text().splitlines() if "01-node-prep.sh" not in l) + "\n")
        self.assertFails("runs no 01-node-prep.sh")

    def test_bastion_without_chrony_package_fails(self):
        self.edit(BASTION, "  - dnsmasq\n  - chrony\n", "  - dnsmasq\n")
        self.assertFails("packages does not install chrony")

    def test_bastion_wrong_source_fails(self):
        self.edit(BASTION, f"      {KAKAO_DIRECTIVE}\n", "      pool pool.ntp.org iburst\n")
        self.assertFails("differs from the approved kakao directives")

    def test_bastion_chrony_not_enabled_fails(self):
        self.edit(BASTION, "  - systemctl enable --now chrony\n", "")
        self.assertFails("runcmd does not enable chrony")

    def test_disabling_chrony_anywhere_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\nsystemctl disable --now chrony\n")
        self.assertFails("stops/disables chrony")

    def test_timedatectl_ntp_off_fails(self):
        self.edit("Vagrantfile", "        sudo mkdir -p /etc/beluga\n",
                  "        sudo mkdir -p /etc/beluga\n        sudo timedatectl set-ntp false\n")
        self.assertFails("turns NTP off")

    def test_commented_disable_is_ignored(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\n# never: systemctl disable --now chrony\n")
        self.assertEqual(gate.check(self.root), [])

    def test_gross_threshold_drift_fails(self):
        self.edit("tests/32-node-clock-sanity.sh", "'NODE_CLOCK_MAX_SKEW_SECONDS', '120'",
                  "'NODE_CLOCK_MAX_SKEW_SECONDS', '300'")
        self.assertFails("must equal gross_failure")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    # M2 (a): the unknown-environment branch must exit non-zero.
    def test_unknown_environment_branch_without_exit_fails(self):
        self.edit(gate.NODE_PREP, "docs/time-synchronization.md\"\n    exit 1\n    ;;", "docs/time-synchronization.md\"\n    ;;")
        self.assertFails("unknown BELUGA_TIME_ENV does not exit non-zero")

    def test_unknown_environment_branch_exit_zero_fails(self):
        self.edit(gate.NODE_PREP, "docs/time-synchronization.md\"\n    exit 1\n    ;;", "docs/time-synchronization.md\"\n    exit 0\n    ;;")
        self.assertFails("unknown BELUGA_TIME_ENV does not exit non-zero")

    # M2 (b): the sourcedir guard itself, not just the word.
    def test_sourcedir_guard_removed_fails(self):
        self.edit(gate.NODE_PREP, SOURCEDIR_GUARD, "# sourcedir check dropped\n")
        self.assertFails("lacks `sourcedir /etc/chrony/sources.d`")

    def test_sourcedir_guard_without_exit_fails(self):
        self.edit(gate.NODE_PREP, "would be ignored.\"\n  exit 1\n", "would be ignored.\"\n")
        self.assertFails("lacks `sourcedir /etc/chrony/sources.d`")

    def test_sourcedir_word_only_fails(self):
        self.edit(gate.NODE_PREP, SOURCEDIR_GUARD, "echo sourcedir /etc/chrony/chrony.conf\n")
        self.assertFails("lacks `sourcedir /etc/chrony/sources.d`")

    # M2 (c): no early successful exit before the time block.
    def test_exit_zero_before_time_block_fails(self):
        self.edit(gate.NODE_PREP, 'TIME_ENV="${BELUGA_TIME_ENV:-}"', 'exit 0\nTIME_ENV="${BELUGA_TIME_ENV:-}"')
        self.assertFails("`exit 0` before the time block")

    def test_return_zero_before_time_block_fails(self):
        self.edit(gate.NODE_PREP, 'TIME_ENV="${BELUGA_TIME_ENV:-}"', '[ -n "${SKIP:-}" ] && return 0\nTIME_ENV="${BELUGA_TIME_ENV:-}"')
        self.assertFails("`return 0` before the time block")

    def test_bare_exit_before_time_block_fails(self):
        self.edit(gate.NODE_PREP, "sudo modprobe overlay || true", "sudo modprobe overlay || exit")
        self.assertFails("before the time block")

    # M2 (d): callers are discovered by scanning, not only from the policy list.
    def test_unlisted_caller_without_environment_fails(self):
        self.write("scripts/cluster/99-reprep.sh", "#!/usr/bin/env bash\nsudo bash scripts/cluster/01-node-prep.sh\n")
        self.assertFails("scripts/cluster/99-reprep.sh:2: runs 01-node-prep.sh but is not a node_prep_caller")

    def test_unlisted_caller_with_environment_fails(self):
        self.write("csp/kakao-cloud/scripts/reprep.sh",
                   "#!/usr/bin/env bash\nremote_root w1 BELUGA_TIME_ENV=kakao bash /opt/beluga/scripts/cluster/01-node-prep.sh\n")
        self.assertFails("csp/kakao-cloud/scripts/reprep.sh:2: runs 01-node-prep.sh but is not a node_prep_caller")

    def test_message_mentioning_node_prep_is_ignored(self):
        self.write("scripts/cluster/99-note.sh", "#!/usr/bin/env bash\nlog_info \"run 01-node-prep.sh first\"\n")
        self.assertEqual(gate.check(self.root), [])

    # L3: backslash continuations are joined before the caller check.
    def test_continued_caller_with_environment_passes(self):
        self.edit("scripts/up.sh", UP_WORKER,
                  'vagrant ssh "${worker}" -c \\\n    "sudo BELUGA_TIME_ENV=vagrant \\\n    bash /vagrant/scripts/cluster/01-node-prep.sh')
        self.assertEqual(gate.check(self.root), [])

    def test_continued_caller_without_environment_fails(self):
        self.edit("scripts/up.sh", UP_WORKER,
                  'vagrant ssh "${worker}" -c \\\n    "sudo \\\n    bash /vagrant/scripts/cluster/01-node-prep.sh')
        self.assertFails("must get BELUGA_TIME_ENV=vagrant, found none")

    # M2 (e): removal or disabling through variables.
    def test_purge_variable_package_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\nsudo apt-get purge -y \"${TIME_PKG}\"\n")
        self.assertFails("removes a package named by a variable")

    def test_remove_variable_package_fails(self):
        self.edit(BASTION, "  - systemctl restart ssh\n", "  - systemctl restart ssh\n  - apt-get remove -y $PKG\n")
        self.assertFails("removes a package named by a variable")

    def test_disable_variable_unit_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\nsudo systemctl disable --now \"${TIME_UNIT}\"\n")
        self.assertFails("stops/disables a unit named by a variable")

    def test_remove_near_chrony_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\nNAME=chrony\nsudo pkgctl remove NAME\n")
        self.assertFails("remove/purge within 3 lines of chrony")

    def test_timedatectl_variable_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\ntimedatectl set-ntp \"${NTP_ON}\"\n")
        self.assertFails("turns NTP off")

    def test_continued_disable_fails(self):
        self.edit("scripts/cluster/02-k8s-init.sh", "set -euo pipefail\n",
                  "set -euo pipefail\nsudo systemctl \\\n  mask chrony\n")
        self.assertFails("stops/disables chrony")

    def test_decreasing_thresholds_fail(self):
        self.edit("configs/time-sync/policy.yaml", "  tracing: 0.2\n", "  tracing: 5\n")
        self.assertFails("must not decrease")


if __name__ == "__main__":
    unittest.main()
