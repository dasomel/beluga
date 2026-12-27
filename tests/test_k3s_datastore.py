"""D-CP-ETCD-1 (#872): a new control plane starts with embedded etcd unless sqlite is chosen explicitly."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "scripts/cluster/02-k8s-init.sh"
ENV = ROOT / "configs/cluster.env"
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("K3S_")}


def flags(role: str, files: tuple[str, ...] = (), **env: str) -> subprocess.CompletedProcess:
    """Run the script's own datastore blocks after sourcing cluster.env and print the resulting flags."""
    text = INIT.read_text()
    check = re.search(r'^K3S_DATASTORE=.*?^fi$', text, re.S | re.M).group(0)
    flag = re.search(r'^if [^\n]*\n  K3S_EXEC_FLAGS\+=" --cluster-init".*?^fi$', text, re.S | re.M).group(0)
    with tempfile.TemporaryDirectory() as db:
        for name in files:
            path = Path(db, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        script = (f'log_error() {{ echo "$*" >&2; }}\nsudo() {{ "$@"; }}\nset -euo pipefail\nsource "{ENV}"\n'
                  f'ROLE={role}\nK3S_EXEC_FLAGS="--base"\n{check}\n{flag}\nprintf %s "$K3S_EXEC_FLAGS"')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={**CLEAN_ENV, "K3S_DB_DIR": db, **env})


class K3sDatastoreTest(unittest.TestCase):
    def test_master_uses_embedded_etcd_by_default(self):
        self.assertEqual(flags("master").stdout, "--base --cluster-init")

    def test_agents_never_get_the_server_flag(self):
        self.assertEqual(flags("worker").stdout, "--base")

    def test_sqlite_is_an_explicit_choice(self):
        self.assertEqual(flags("master", K3S_DATASTORE="sqlite").stdout, "--base")

    def test_unknown_value_stops_before_the_install(self):
        result = flags("master", K3S_DATASTORE="mysql")
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_an_existing_sqlite_server_is_not_converted(self):
        result = flags("master", files=("state.db",))
        self.assertEqual((result.returncode, result.stdout), (3, ""))
        self.assertIn("K3S_DATASTORE=sqlite in configs/cluster.env", result.stderr)
        self.assertEqual(flags("master", files=("state.db",), K3S_DATASTORE="sqlite").stdout, "--base")

    def test_an_existing_etcd_server_can_be_run_again(self):
        for files in (("etcd/member/wal",), ("state.db", "etcd/member/wal")):
            self.assertEqual(flags("master", files=files).stdout, "--base --cluster-init")

    def test_the_check_runs_before_anything_is_installed(self):
        text = INIT.read_text()
        self.assertLess(text.index("  exit 3\n"), text.index("install -m 0755"))

    def test_the_flag_is_set_before_k3s_is_installed(self):
        text = INIT.read_text()
        self.assertLess(text.index('K3S_EXEC_FLAGS+=" --cluster-init"'),
                        text.index('INSTALL_K3S_EXEC="${K3S_EXEC_FLAGS}"'))


if __name__ == "__main__":
    unittest.main()
