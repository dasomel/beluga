"""D-CP-ETCD-1 (#872): a new control plane starts with embedded etcd unless sqlite is chosen explicitly."""
from __future__ import annotations

import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "scripts/cluster/02-k8s-init.sh"
ENV = ROOT / "configs/cluster.env"
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("K3S_")}


def flags(role: str, **env: str) -> subprocess.CompletedProcess:
    """Run the script's own datastore block after sourcing cluster.env and print the resulting flags."""
    block = re.search(r'^K3S_DATASTORE=.*?^fi$', INIT.read_text(), re.S | re.M).group(0)
    script = (f'log_error() {{ echo "$*" >&2; }}\nset -euo pipefail\nsource "{ENV}"\n'
              f'ROLE={role}\nK3S_EXEC_FLAGS="--base"\n{block}\nprintf %s "$K3S_EXEC_FLAGS"')
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**CLEAN_ENV, **env})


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

    def test_the_flag_is_set_before_k3s_is_installed(self):
        text = INIT.read_text()
        self.assertLess(text.index('K3S_EXEC_FLAGS+=" --cluster-init"'),
                        text.index('INSTALL_K3S_EXEC="${K3S_EXEC_FLAGS}"'))


if __name__ == "__main__":
    unittest.main()
