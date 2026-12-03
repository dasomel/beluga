#!/usr/bin/env python3
"""D-ES-LR-3 (#408): install scripts bound ephemeral storage in the infrastructure namespaces.

A LimitRange only defaults containers at admission, so each one must exist before the
component's pods do. Offline checks with a stub kubectl, no cluster:
1. the shared helper emits exactly one Container-type LimitRange per namespace with only
   ephemeral-storage defaults, for argocd, metallb-system, cert-manager and cnpg-system;
2. kube-system (Cilium and the k3s add-ons) is not covered;
3. each install script applies the LimitRange before it installs that component;
4. the helper never fails its caller, and the standalone script skips a missing namespace
   without creating it.
"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/common/limitrange.sh"
STANDALONE = ROOT / "scripts/gitops/apply-infra-limitranges.sh"
BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()
CNI = (ROOT / "scripts/cluster/03-cni-metallb.sh").read_text()
EXPECTED = {
    "argocd": ("32Mi", "2Gi"),
    "metallb-system": ("32Mi", "1Gi"),
    "cert-manager": ("32Mi", "1Gi"),
    "cnpg-system": ("32Mi", "1Gi"),
}

# Records every call; `apply -f -` stores stdin. KUBECTL_MISSING_NS lists namespaces whose
# `get namespace` fails; KUBECTL_FAIL_APPLY=1 makes every apply fail.
STUB = """#!/usr/bin/env bash
echo "$*" >> "${KUBECTL_LOG}"
if [[ "$1" == "get" && "$2" == "namespace" ]]; then
  case " ${KUBECTL_MISSING_NS:-} " in *" $3 "*) exit 1 ;; esac
  exit 0
fi
if [[ "$1" == "config" && "$2" == "current-context" ]]; then
  echo "${KUBECTL_CONTEXT-lab}"
  exit 0
fi
if [[ "$1" == "config" && "$2" == "view" ]]; then
  echo "https://192.0.2.10:6443"
  exit 0
fi
if [[ "$1" == "create" && "$2" == "namespace" ]]; then
  [[ "${KUBECTL_FAIL_CREATE:-0}" == "1" ]] && exit 1
  printf 'apiVersion: v1\nkind: Namespace\nmetadata:\n  name: %s\n' "$3"
  exit 0
fi
if [[ "$1" == "apply" ]]; then
  cat >> "${KUBECTL_APPLIED}"
  printf '\\n---\\n' >> "${KUBECTL_APPLIED}"
  [[ "${KUBECTL_FAIL_APPLY:-0}" == "1" ]] && exit 1
fi
exit 0
"""


class InfraLimitRangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        stub = self.dir / "kubectl"
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        self.log = self.dir / "calls.log"
        self.applied = self.dir / "applied.yaml"

    def run_bash(self, script, **env):
        self.log.write_text("")
        self.applied.write_text("")
        return subprocess.run(
            ["bash", "-c", script], text=True, capture_output=True,
            env={**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}", "KUBECTL_LOG": str(self.log),
                 "KUBECTL_APPLIED": str(self.applied), **env})

    def applied_docs(self):
        return [doc for doc in yaml.safe_load_all(self.applied.read_text()) if doc]

    def helper(self, body, **env):
        return self.run_bash(
            f'set -euo pipefail; source "{ROOT}/scripts/common/logging.sh"; source "{HELPER}"; {body}', **env)

    def test_helper_emits_only_storage_defaults_per_namespace(self):
        for namespace, (request, limit) in EXPECTED.items():
            with self.subTest(namespace=namespace):
                result = self.helper(f"apply_infra_limitrange {namespace}")
                self.assertEqual(result.returncode, 0, result.stderr)
                docs = self.applied_docs()
                self.assertEqual(len(docs), 1)
                doc = docs[0]
                self.assertEqual((doc["apiVersion"], doc["kind"]), ("v1", "LimitRange"))
                self.assertEqual(doc["metadata"]["name"], "ephemeral-storage-defaults")
                self.assertEqual(doc["metadata"]["namespace"], namespace)
                self.assertEqual(doc["spec"]["limits"], [{
                    "type": "Container",
                    "default": {"ephemeral-storage": limit},
                    "defaultRequest": {"ephemeral-storage": request},
                }])

    def test_only_the_four_script_owned_namespaces_are_covered(self):
        result = self.helper('printf "%s\\n" "${BELUGA_INFRA_LIMITRANGES[@]}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        entries = dict((line.split()[0], tuple(line.split()[1:])) for line in result.stdout.splitlines() if line)
        self.assertEqual(entries, EXPECTED)

    def test_kube_system_and_unknown_namespaces_get_nothing(self):
        for namespace in ("kube-system", "streaming", "default"):
            with self.subTest(namespace=namespace):
                result = self.helper(f"apply_infra_limitrange {namespace}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.applied_docs(), [])
                self.assertNotIn("apply", self.log.read_text())
        for text in (BOOTSTRAP, CNI):
            self.assertNotIn("apply_infra_limitrange kube-system", text)

    def test_a_failed_apply_does_not_fail_the_caller(self):
        result = self.helper("apply_infra_limitrange argocd; echo reached", KUBECTL_FAIL_APPLY="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reached", result.stdout)

    def test_ensure_namespace_applies_a_client_side_render(self):
        result = self.helper("ensure_infra_namespace cnpg-system; echo reached", KUBECTL_MISSING_NS="cnpg-system")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("create namespace cnpg-system --dry-run=client -o yaml", self.log.read_text())
        self.assertEqual([(doc["kind"], doc["metadata"]["name"]) for doc in self.applied_docs()],
                         [("Namespace", "cnpg-system")])

    def test_ensure_namespace_leaves_an_existing_namespace_alone(self):
        # #125 T-010: no bare re-apply over a namespace that already exists (chart labels stay).
        result = self.helper("ensure_infra_namespace cnpg-system; echo reached")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("create namespace", self.log.read_text())
        self.assertEqual(self.applied_docs(), [])

    def test_ensure_namespace_never_fails_the_caller(self):
        for env in ({"KUBECTL_FAIL_CREATE": "1", "KUBECTL_MISSING_NS": "cnpg-system"},
                    {"KUBECTL_FAIL_APPLY": "1", "KUBECTL_MISSING_NS": "cnpg-system"}):
            with self.subTest(env=env):
                result = self.helper("ensure_infra_namespace cnpg-system; echo reached", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("reached", result.stdout)

    def test_bootstrap_applies_before_each_component_install(self):
        order = [
            ("apply_infra_limitrange argocd", "manifests/install.yaml"),
            ("apply_infra_limitrange cert-manager", "cert-manager.yaml"),
            ("apply_infra_limitrange cnpg-system", "cnpg-1.30.0.yaml"),
        ]
        for call, install in order:
            with self.subTest(call=call):
                self.assertEqual(BOOTSTRAP.count(call), 1)
                self.assertLess(BOOTSTRAP.index(call), BOOTSTRAP.index(install))
        for namespace in ("cert-manager", "cnpg-system"):
            ensure = f"ensure_infra_namespace {namespace}"
            self.assertLess(BOOTSTRAP.index(ensure), BOOTSTRAP.index(f"apply_infra_limitrange {namespace}"))
        self.assertLess(BOOTSTRAP.index("kubectl create namespace argocd --dry-run=client"),
                        BOOTSTRAP.index("apply_infra_limitrange argocd"))

    def test_metallb_is_bounded_before_its_helm_install_and_only_in_metallb_mode(self):
        ensure = CNI.index("ensure_infra_namespace metallb-system")
        apply = CNI.index("apply_infra_limitrange metallb-system")
        install = CNI.index('helm upgrade --install metallb "${FETCH_DIR}/metallb-0.16.1.tgz"')
        nodeport_exit = CNI.index('if [[ "${BELUGA_LB_MODE}" == "nodeport" ]]; then')
        self.assertLess(nodeport_exit, ensure)
        self.assertLess(ensure, apply)
        self.assertLess(apply, install)

    def test_standalone_script_refuses_to_run_without_an_explicit_kubeconfig(self):
        for script in (f'unset KUBECONFIG; bash "{STANDALONE}"', f'KUBECONFIG= bash "{STANDALONE}"'):
            with self.subTest(script=script):
                result = self.run_bash(script)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("KUBECONFIG is not set", result.stdout + result.stderr)
                self.assertEqual(self.log.read_text(), "")
        result = self.run_bash(f'bash "{STANDALONE}"', KUBECONFIG="/nonexistent/isolated.yaml", KUBECTL_CONTEXT="")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("apply", self.log.read_text())

    def test_standalone_script_skips_missing_namespaces_without_creating_them(self):
        result = self.run_bash(f'bash "{STANDALONE}"', KUBECTL_MISSING_NS="metallb-system",
                               KUBECONFIG="/nonexistent/isolated.yaml")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("context=lab server=https://192.0.2.10:6443", result.stdout + result.stderr)
        self.assertEqual(sorted(doc["metadata"]["namespace"] for doc in self.applied_docs()),
                         ["argocd", "cert-manager", "cnpg-system"])
        calls = self.log.read_text()
        self.assertNotIn("create namespace", calls)
        self.assertNotIn("rollout", calls)
        self.assertNotIn("delete", calls)


if __name__ == "__main__":
    unittest.main()
