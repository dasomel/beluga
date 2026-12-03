#!/usr/bin/env python3
"""#125 T-010 phase 1: bootstrap keeps the chart's Pod Security namespace labels. Offline, no cluster.

The labels live only in the chart Namespace templates (single source, ArgoCD self-heals them).
1. sync_sso_and_argocd_oidc runs after the chart apply and alone with --argocd-oidc-only; a bare
   client-side re-apply of an existing Namespace would delete the labels the chart's last apply
   recorded, so it must only create missing namespaces.
2. Phase 1 is audit/warn only: no script or chart may set a Pod Security `enforce` label.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()


class BootstrapNamespaceLabelTest(unittest.TestCase):
    def sso_loop(self) -> str:
        body = BOOTSTRAP[BOOTSTRAP.index("sync_sso_and_argocd_oidc() {"):]
        loop = re.search(r"for ns in argocd iam platform-system cert-manager; do\n(.*?)\n  done", body, re.S)
        self.assertIsNotNone(loop)
        return loop.group(1)

    def test_sso_loop_creates_only_missing_namespaces(self):
        code = "\n".join(line for line in self.sso_loop().splitlines() if not line.strip().startswith("#"))
        self.assertIn('kubectl get namespace "${ns}" >/dev/null 2>&1 \\\n      || kubectl create namespace', code)
        # Exactly one apply, and only on the create branch.
        self.assertEqual(code.count("kubectl apply"), 1)

    def test_guard_skips_apply_for_an_existing_namespace(self):
        # `a || b | c` must parse as `a || (b | c)`: an existing namespace triggers no apply.
        script = ('kubectl() { echo "$*" >> "$LOG"; [[ "$1" != get ]] || return "${EXISTS}"; '
                  '[[ "$1" != create ]] || echo "kind: Namespace"; '
                  # Like the real `apply -f -`, drain stdin: otherwise `create` can die of SIGPIPE (141).
                  '[[ "$1" != apply ]] || cat >/dev/null; }\n'
                  'ns=iam\n' + "\n".join(line for line in self.sso_loop().splitlines()
                                          if not line.strip().startswith("#")))
        for exists, expected in (("0", ["get namespace iam"]),
                                 ("1", ["get namespace iam", "create namespace iam --dry-run=client -o yaml",
                                        "apply -f -"])):
            with self.subTest(exists=exists):
                result = subprocess.run(["bash", "-c", f'set -euo pipefail\nLOG=$(mktemp)\nEXISTS={exists}\n'
                                         f'{script}\ncat "$LOG"\nrm -f "$LOG"'],
                                        stdin=subprocess.DEVNULL,  # a regressed guard must fail, not wait on stdin
                                        capture_output=True, text=True, check=True, timeout=30)
                lines = result.stdout.splitlines()
                # `get` runs first; `create | apply` are two concurrent pipeline members, so their log
                # order is not deterministic (it raced in make validate): compare them as a multiset.
                self.assertEqual(lines[:1], expected[:1])
                self.assertCountEqual(lines[1:], expected[1:])

    def test_no_enforce_label_in_phase_one(self):
        paths = [p for base in ("scripts", "gitops", "csp") for p in (ROOT / base).rglob("*")
                 if p.is_file() and p.suffix in {".sh", ".yaml", ".yml", ".tpl", ".tf"}]
        offenders = [str(p.relative_to(ROOT)) for p in paths
                     if "pod-security.kubernetes.io/enforce" in p.read_text(errors="ignore")]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
