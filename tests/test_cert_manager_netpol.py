#!/usr/bin/env python3
"""D-NP-CM-1 (#125 T-011/T-015): offline render checks for the cert-manager default-deny.

For every shipped beluga-platform value profile (chart default, Vagrant Application with sso.yaml, Kakao Application):
1. cert-manager carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress), DNS, the
   VictoriaMetrics-only metrics ingress, and two CiliumNetworkPolicies (API server egress for the three pods,
   API-server-only admission ingress to the webhook on 10250); a `to`/`from` on every NetworkPolicy rule.
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny; the chart's only object in the namespace
   that cert-manager's webhook must admit (Certificate beluga-internal-ca) is not after the deny; the
   internal-ca-distribution Job (which waits for that CA) runs after it.
3. The selectors match what the pinned upstream install (bootstrap, cert-manager v1.21.1) labels and serves: the
   bootstrap installs exactly the pinned static manifest, the VictoriaMetrics scrape job targets exactly the three
   cert-manager Services on 9402, and victoria-metrics-egress admits that flow.
4. No issuer in either chart needs network egress from the controller (only selfSigned/ca issuers; an ACME, Vault or
   Venafi issuer would need an explicit allow here first).
5. certManager.ciliumEntityPolicies=false drops every cert-manager policy, the deny included (no deny without the
   Cilium API/admission rules); certManager.enabled=false drops every cert-manager policy too.
6. The live test is registered in tests/run-all.sh and probes the webhook with a server-side dry-run.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "gitops/charts/beluga-platform"
DATA = ROOT / "gitops/charts/beluga-data"
VALUES = ROOT / "gitops/values"
NS = "cert-manager"
LIVE_TEST = "43-cert-manager-netpol.sh"
INSTANCE = {"app.kubernetes.io/instance": "cert-manager"}
WEBHOOK = {"app.kubernetes.io/component": "webhook", "app.kubernetes.io/instance": "cert-manager"}
VM_PEER = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-system"}},
           "podSelector": {"matchLabels": {"app": "victoria-metrics"}}}

PROFILES = {
    "chart default": [],
    "vagrant (gitops/apps/beluga-platform.yaml)": ["-f", str(VALUES / "sso.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-platform.yaml)": [
        "-f", str(PLATFORM / "values.yaml"), "-f", str(PLATFORM / "values-kakao.yaml"),
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml")],
}
POLICIES = {"allow-cluster-dns", "cert-manager-metrics-ingress", "default-deny-all"}
API_CNP = "cert-manager-kube-apiserver-egress"
WEBHOOK_CNP = "cert-manager-webhook-apiserver-ingress"
CNPS = {API_CNP, WEBHOOK_CNP}
API_PORTS = [{"ports": [{"port": "6443", "protocol": "TCP"}, {"port": "443", "protocol": "TCP"}]}]
UPSTREAM = "https://github.com/cert-manager/cert-manager/releases/download/v1.21.1/cert-manager.yaml"
NETWORK_ISSUER_KEYS = {"acme", "vault", "venafi"}


def render(chart, release, *args):
    out = subprocess.check_output(["helm", "template", release, str(chart), "--namespace", "storage", *args],
                                  text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind, namespace=NS):
    return {d["metadata"]["name"]: d for d in docs
            if d["kind"] == kind and d["metadata"].get("namespace") == namespace}


def wave(doc):
    return int((doc["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0"))


class CertManagerNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(PLATFORM, "beluga-platform", *args) for name, args in PROFILES.items()}
        cls.data = render(DATA, "beluga-data", "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "profile-full.yaml"))

    def test_exact_policy_set_and_true_default_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(set(nps), POLICIES)
                self.assertEqual(set(cnps), CNPS)
                self.assertEqual(nps["default-deny-all"]["spec"], {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
                for name, np in nps.items():
                    for rule in np["spec"].get("egress") or []:
                        self.assertTrue(rule.get("to"), f"{name}: egress rule without `to` (allow-all)")
                    for rule in np["spec"].get("ingress") or []:
                        self.assertTrue(rule.get("from"), f"{name}: ingress rule without `from` (allow-all)")
                    if name != "default-deny-all":
                        self.assertFalse(np["spec"]["podSelector"] == {} and "Ingress" in np["spec"]["policyTypes"],
                                         f"{name}: namespace-wide ingress allow")
                # No workload of this chart runs in cert-manager: the three pods come from the bootstrap install.
                self.assertFalse([d for d in docs if d["kind"] in {"Deployment", "StatefulSet", "DaemonSet", "Job",
                                                                    "CronJob", "Pod"}
                                  and d["metadata"].get("namespace") == NS])

    def test_allows_apply_before_the_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = by_kind(docs, "NetworkPolicy")
                deny = wave(nps.pop("default-deny-all"))
                for name, policy in {**nps, **by_kind(docs, "CiliumNetworkPolicy")}.items():
                    self.assertLess(wave(policy), deny, f"{name} must be applied before default-deny-all")
                # The webhook admits the CA Certificate before the deny exists; the CA distribution Job waits for it.
                self.assertLessEqual(wave(by_kind(docs, "Certificate")["beluga-internal-ca"]), deny)
                job = by_kind(docs, "Job", "platform-system")["internal-ca-distribution"]
                self.assertGreater(wave(job), deny)

    def test_selectors_and_entity_rules(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                cnps = by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(cnps[API_CNP]["spec"], {
                    "endpointSelector": {"matchLabels": INSTANCE},
                    "egress": [{"toEntities": ["kube-apiserver"], "toPorts": API_PORTS}]})
                self.assertEqual(cnps[WEBHOOK_CNP]["spec"], {
                    "endpointSelector": {"matchLabels": WEBHOOK},
                    "ingress": [{"fromEntities": ["kube-apiserver", "host", "remote-node"],
                                 "toPorts": [{"ports": [{"port": "10250", "protocol": "TCP"}]}]}]})
                for cnp in cnps.values():
                    self.assertEqual(cnp["apiVersion"], "cilium.io/v2")

    def test_dns_and_metrics_allows(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = by_kind(docs, "NetworkPolicy")
                dns = nps["allow-cluster-dns"]["spec"]
                self.assertEqual(dns, {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{
                    "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                    "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]})
                metrics = nps["cert-manager-metrics-ingress"]["spec"]
                self.assertEqual(metrics, {"podSelector": {"matchLabels": INSTANCE}, "policyTypes": ["Ingress"],
                                           "ingress": [{"from": [VM_PEER],
                                                        "ports": [{"protocol": "TCP", "port": 9402}]}]})

    def test_scrape_targets_and_vm_egress_match(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                # files/observability/scrape.yml is a tpl, so read the rendered VictoriaMetrics ConfigMap.
                rendered = by_kind(docs, "ConfigMap", "platform-system")["victoria-metrics-scrape"]["data"]["scrape.yml"]
                scrape = yaml.safe_load(rendered)
                job = next(j for j in scrape["scrape_configs"] if j["job_name"] == "cert-manager")
                targets = [t for c in job["static_configs"] for t in c["targets"]]
                self.assertEqual(sorted(targets), sorted(f"{svc}.cert-manager.svc.cluster.local:9402" for svc in
                                                         ("cert-manager", "cert-manager-cainjector", "cert-manager-webhook")))
                # No other scrape job reaches into cert-manager.
                others = [t for j in scrape["scrape_configs"] if j["job_name"] != "cert-manager"
                          for c in j.get("static_configs", []) for t in c["targets"]]
                self.assertFalse([t for t in others if ".cert-manager." in t])
                vm = by_kind(docs, "NetworkPolicy", "platform-system")["victoria-metrics-egress"]["spec"]
                self.assertIn({"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": NS}}}],
                               "ports": [{"protocol": "TCP", "port": 9402}]}, vm["egress"])

    def test_bootstrap_installs_the_pinned_upstream_manifest(self):
        # The selectors above (app.kubernetes.io/instance, component=webhook, --secure-port=10250, metrics 9402) are
        # those of this exact manifest; a version bump must re-check them (and VERSIONS.md moves with it).
        script = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
        self.assertIn(f"fetch_verified {UPSTREAM} ", script)
        self.assertIn("ensure_infra_namespace cert-manager", script)
        pins = (ROOT / "configs/upstream-artifacts.sha256").read_text(encoding="utf-8")
        self.assertRegex(pins, rf"(?m)^[0-9a-f]{{64}}\s+{re.escape(UPSTREAM)}$")
        self.assertRegex((ROOT / "VERSIONS.md").read_text(encoding="utf-8"), r"(?m)^\| cert-manager \| 1\.21\.1 \|")
        for _name, docs in self.profiles.items():
            self.assertEqual(by_kind(docs, "Namespace", None).get(NS, {}).get("kind"), "Namespace")

    def test_no_issuer_needs_controller_egress(self):
        for _name, docs in {**self.profiles, "beluga-data full": self.data}.items():
            with self.subTest(profile=_name):
                issuers = [d for d in docs if d["kind"] in {"Issuer", "ClusterIssuer"}]
                for issuer in issuers:
                    self.assertFalse(NETWORK_ISSUER_KEYS & set(issuer["spec"]),
                                     f"{issuer['metadata']['name']}: needs cert-manager egress (D-NP-CM-1)")
                    self.assertTrue({"selfSigned", "ca"} & set(issuer["spec"]), issuer["metadata"]["name"])
        self.assertTrue([d for d in self.profiles["chart default"] if d["kind"] == "ClusterIssuer"])

    def test_cilium_switch_drops_the_whole_set(self):
        # Without the API and admission CiliumNetworkPolicies the deny would break cert-manager, so the switch removes
        # the deny and the plain allows with them, and nothing else.
        on = self.profiles["chart default"]
        off = render(PLATFORM, "beluga-platform", "--set", "certManager.ciliumEntityPolicies=false")
        self.assertFalse(by_kind(off, "CiliumNetworkPolicy") or by_kind(off, "NetworkPolicy"))
        strip = [d for d in on if not (d["kind"] in {"NetworkPolicy", "CiliumNetworkPolicy"}
                                       and d["metadata"].get("namespace") == NS)]
        self.assertEqual(len(strip), len(on) - len(POLICIES | CNPS))
        self.assertEqual(off, strip)
        disabled = render(PLATFORM, "beluga-platform", "--set", "certManager.enabled=false")
        self.assertFalse(by_kind(disabled, "NetworkPolicy") or by_kind(disabled, "CiliumNetworkPolicy"))

    def test_live_test_registered_and_probes_the_webhook(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        live = (ROOT / "tests" / LIVE_TEST).read_text(encoding="utf-8")
        self.assertIn("--dry-run=server", live)
        for name in POLICIES | CNPS:
            self.assertIn(name, live)


if __name__ == "__main__":
    unittest.main()
