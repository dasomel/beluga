#!/usr/bin/env python3
"""D-NP-ARGO-1 (#125 T-011/T-015): offline render checks for the argocd default-deny.

For every shipped beluga-platform value profile (chart default, Vagrant Application with sso.yaml, Kakao Application):
1. argocd carries exactly the expected Beluga policies: a true namespace-wide default-deny (Ingress+Egress), DNS, the
   per-pod ingress/egress allows and two CiliumNetworkPolicies (API server egress, the repo-server's github.com
   fetch); a `to`/`from` on every NetworkPolicy rule; no chart workload in the namespace.
2. Recoverability: every Beluga policy carries the break-glass label beluga.internal/policy-set=argocd-default-deny,
   no name collides with the seven upstream argocd-*-network-policy objects, and the runbooks delete by that label,
   never with `--all` (which would destroy the untracked upstream policies).
3. Every allow is in an earlier ArgoCD sync-wave than the default-deny.
4. The allows match what the deployed configuration needs: every Application (Vagrant, full profile, Kakao) fetches
   only https://github.com/ (no Helm repository, OCI or multi-source, no chart dependency), so github.com is the one
   FQDN; the gateway route targets argocd-server:80; the bootstrap points the OIDC issuer at sso.<baseDomain> (the
   apisix hairpin) and configures neither dex nor notifications (no extra egress); the VictoriaMetrics argocd jobs
   scrape exactly the four ports admitted here and victoria-metrics-egress names them.
5. The bootstrap installs exactly the pinned upstream install.yaml whose labels and ports these selectors use.
6. argocd.ciliumPolicies=false drops every argocd policy, the deny included, and nothing else.
7. The live test is registered in tests/run-all.sh and covers sync, the GitHub fetch, the gateway, SSO and denials.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "gitops/charts/beluga-platform"
VALUES = ROOT / "gitops/values"
NS = "argocd"
LIVE_TEST = "44-argocd-netpol.sh"
SET_LABEL = {"beluga.internal/policy-set": "argocd-default-deny"}
BREAK_GLASS = "-l beluga.internal/policy-set=argocd-default-deny"
UPSTREAM = "https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.0/manifests/install.yaml"
UPSTREAM_POLICIES = {f"argocd-{c}-network-policy" for c in (
    "application-controller", "applicationset-controller", "dex-server", "notifications-controller", "redis",
    "repo-server", "server")}


def name(component):
    return {"app.kubernetes.io/name": f"argocd-{component}"}


def pod(component):
    return {"podSelector": {"matchLabels": name(component)}}


def tcp(*ports):
    return [{"protocol": "TCP", "port": p} for p in ports]


PLATFORM_PEER = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-system"}}}
VM_PEER = {**PLATFORM_PEER, "podSelector": {"matchLabels": {"app": "victoria-metrics"}}}
APISIX_PEER = {**PLATFORM_PEER, "podSelector": {"matchLabels": {"app": "apisix"}}}
REPO_CLIENTS = ["argocd-applicationset-controller", "argocd-notifications-controller"]
API_USERS = ["argocd-application-controller", "argocd-applicationset-controller", "argocd-dex-server",
             "argocd-notifications-controller", "argocd-redis", "argocd-server"]

EXPECTED_NP = {
    "allow-cluster-dns": {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{
        "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]},
    "beluga-argocd-server-ingress": {"podSelector": {"matchLabels": name("server")}, "policyTypes": ["Ingress"],
                                     "ingress": [{"from": [APISIX_PEER], "ports": tcp(8080)},
                                                 {"from": [VM_PEER], "ports": tcp(8083)}]},
    "beluga-argocd-repo-server-ingress": {
        "podSelector": {"matchLabels": name("repo-server")}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [pod("application-controller"), pod("server"), pod("applicationset-controller"),
                              pod("notifications-controller")], "ports": tcp(8081)},
                    {"from": [VM_PEER], "ports": tcp(8084)}]},
    "beluga-argocd-redis-ingress": {
        "podSelector": {"matchLabels": name("redis")}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [pod("application-controller"), pod("server"), pod("repo-server")], "ports": tcp(6379)}]},
    "beluga-argocd-application-controller-ingress": {
        "podSelector": {"matchLabels": name("application-controller")}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [VM_PEER], "ports": tcp(8082)}]},
    "beluga-argocd-notifications-controller-ingress": {
        "podSelector": {"matchLabels": name("notifications-controller")}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [VM_PEER], "ports": tcp(9001)}]},
    "beluga-argocd-server-egress": {
        "podSelector": {"matchLabels": name("server")}, "policyTypes": ["Egress"],
        "egress": [{"to": [pod("redis")], "ports": tcp(6379)}, {"to": [pod("repo-server")], "ports": tcp(8081)},
                   {"to": [APISIX_PEER], "ports": tcp(443)}]},
    "beluga-argocd-application-controller-egress": {
        "podSelector": {"matchLabels": name("application-controller")}, "policyTypes": ["Egress"],
        "egress": [{"to": [pod("redis")], "ports": tcp(6379)}, {"to": [pod("repo-server")], "ports": tcp(8081)}]},
    "beluga-argocd-repo-server-egress": {
        "podSelector": {"matchLabels": name("repo-server")}, "policyTypes": ["Egress"],
        "egress": [{"to": [pod("redis")], "ports": tcp(6379)}]},
    "beluga-argocd-repo-client-egress": {
        "podSelector": {"matchExpressions": [{"key": "app.kubernetes.io/name", "operator": "In",
                                              "values": REPO_CLIENTS}]},
        "policyTypes": ["Egress"], "egress": [{"to": [pod("repo-server")], "ports": tcp(8081)}]},
    "default-deny-all": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
}
API_CNP = "beluga-argocd-kube-apiserver-egress"
GITHUB_CNP = "beluga-argocd-repo-server-github-egress"
EXPECTED_CNP = {
    API_CNP: {
        "endpointSelector": {"matchExpressions": [{"key": "app.kubernetes.io/name", "operator": "In",
                                                   "values": API_USERS}]},
        "egress": [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [
            {"port": "6443", "protocol": "TCP"}, {"port": "443", "protocol": "TCP"}]}]}]},
    GITHUB_CNP: {
        "endpointSelector": {"matchLabels": name("repo-server")},
        "egress": [
            {"toEndpoints": [{"matchLabels": {"k8s:io.kubernetes.pod.namespace": "kube-system",
                                              "k8s:k8s-app": "kube-dns"}}],
             "toPorts": [{"ports": [{"port": "53", "protocol": "ANY"}], "rules": {"dns": [{"matchPattern": "*"}]}}]},
            {"toFQDNs": [{"matchName": "github.com"}],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}]},
}
SCRAPE_TARGETS = {
    "argocd-application-controller": "argocd-metrics.argocd.svc.cluster.local:8082",
    "argocd-server": "argocd-server-metrics.argocd.svc.cluster.local:8083",
    "argocd-repo-server": "argocd-repo-server.argocd.svc.cluster.local:8084",
    "argocd-notifications-controller": "argocd-notifications-controller-metrics.argocd.svc.cluster.local:9001",
}

PROFILES = {
    "chart default": [],
    "vagrant (gitops/apps/beluga-platform.yaml)": ["-f", str(VALUES / "sso.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-platform.yaml)": [
        "-f", str(PLATFORM / "values.yaml"), "-f", str(PLATFORM / "values-kakao.yaml"),
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml")],
}
APP_FILES = [*sorted((ROOT / "gitops/apps").glob("*.yaml")), *sorted((ROOT / "csp/kakao-cloud/gitops").rglob("*.yaml"))]
RUNBOOKS = [ROOT / "docs/runbooks/argocd-network-policy.md", ROOT / "docs/runbooks/argocd-network-policy-ko.md"]


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-platform", str(PLATFORM), "--namespace",
                                   "platform-system", *args], text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind, namespace=NS):
    return {d["metadata"]["name"]: d for d in docs
            if d["kind"] == kind and d["metadata"].get("namespace") == namespace}


def wave(doc):
    return int((doc["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0"))


class ArgocdNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {label: render(*args) for label, args in PROFILES.items()}

    def test_exact_policy_set_and_true_default_deny(self):
        for label, docs in self.profiles.items():
            with self.subTest(profile=label):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual({n: p["spec"] for n, p in nps.items()}, EXPECTED_NP)
                self.assertEqual({n: p["spec"] for n, p in cnps.items()}, EXPECTED_CNP)
                for cnp in cnps.values():
                    self.assertEqual(cnp["apiVersion"], "cilium.io/v2")
                for pname, np in nps.items():
                    for rule in np["spec"].get("egress") or []:
                        self.assertTrue(rule.get("to"), f"{pname}: egress rule without `to` (allow-all)")
                    for rule in np["spec"].get("ingress") or []:
                        self.assertTrue(rule.get("from"), f"{pname}: ingress rule without `from` (allow-all)")
                    if pname != "default-deny-all":
                        self.assertFalse(np["spec"]["podSelector"] == {} and "Ingress" in np["spec"]["policyTypes"],
                                         f"{pname}: namespace-wide ingress allow")
                # The ArgoCD workloads come from the bootstrap's upstream install, never from this chart.
                self.assertFalse([d for d in docs if d["kind"] in {"Deployment", "StatefulSet", "DaemonSet", "Job",
                                                                    "CronJob", "Pod"}
                                  and d["metadata"].get("namespace") == NS])

    def test_break_glass_label_and_no_upstream_collision(self):
        for label, docs in self.profiles.items():
            with self.subTest(profile=label):
                policies = {**by_kind(docs, "NetworkPolicy"), **by_kind(docs, "CiliumNetworkPolicy")}
                for pname, policy in policies.items():
                    self.assertEqual(policy["metadata"].get("labels"), SET_LABEL, f"{pname}: break-glass label")
                self.assertFalse(set(policies) & UPSTREAM_POLICIES)
                # Nothing outside argocd carries the label, so the label-scoped delete cannot reach other namespaces.
                # (Other namespaces' sets, e.g. iam-default-deny, use the same key with their own value.)
                labelled = [d for d in docs if (d["metadata"].get("labels") or {}).get("beluga.internal/policy-set")
                            == SET_LABEL["beluga.internal/policy-set"]]
                self.assertTrue(all(d["metadata"].get("namespace") == NS for d in labelled))
        for runbook in RUNBOOKS:
            with self.subTest(runbook=runbook.name):
                text = runbook.read_text(encoding="utf-8")
                self.assertIn(f"kubectl -n argocd delete networkpolicy,ciliumnetworkpolicy {BREAK_GLASS}", text)
                self.assertNotRegex(text, r"-n argocd delete [^\n]*--all")
                # Pausing auto-sync must work without ArgoCD: the Application CRs are patched with kubectl.
                self.assertIn("kubectl -n argocd patch application beluga-root", text)
                self.assertIn(UPSTREAM, text)

    def test_allows_apply_before_the_deny(self):
        for label, docs in self.profiles.items():
            with self.subTest(profile=label):
                nps = by_kind(docs, "NetworkPolicy")
                deny = wave(nps.pop("default-deny-all"))
                for pname, policy in {**nps, **by_kind(docs, "CiliumNetworkPolicy")}.items():
                    self.assertLess(wave(policy), deny, f"{pname} must be applied before default-deny-all")

    def test_github_is_the_only_fetch_host(self):
        for path in APP_FILES:
            with self.subTest(app=path.relative_to(ROOT)):
                for doc in (d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d):
                    if doc.get("kind") != "Application":
                        continue
                    spec = doc["spec"]
                    # Multi-source (the Kakao app-of-apps) is fine as long as every source is a github.com git path.
                    sources = spec.get("sources") or [spec["source"]]
                    self.assertTrue(sources)
                    for src in sources:
                        self.assertRegex(src["repoURL"], r"^https://github\.com/[\w.-]+/[\w.-]+\.git$",
                                         "every source must be fetched from github.com")
                        self.assertNotIn("chart", src, "a Helm repository chart needs its host allowed")
                        self.assertIn("path", src, "only git path sources are allowed")
        for chart in (ROOT / "gitops/charts").iterdir():
            meta = yaml.safe_load((chart / "Chart.yaml").read_text(encoding="utf-8"))
            self.assertFalse(meta.get("dependencies"), f"{chart.name}: chart dependencies are fetched by repo-server")
        self.assertFalse((ROOT / ".gitmodules").exists(), "submodules are fetched by repo-server")
        for kust in (ROOT / "gitops").rglob("Kustomization"):
            for res in yaml.safe_load(kust.read_text(encoding="utf-8")).get("resources", []):
                self.assertNotRegex(res, r"^(https?://|github\.com/|git@)", f"{kust}: remote kustomize resource")

    def test_bootstrap_config_matches_the_allows(self):
        script = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
        # OIDC issuer = sso.<baseDomain> -> the gateway pod (beluga-argocd-server-egress to app=apisix 443).
        self.assertIn("issuer: https://sso.${base_domain}/realms/${realm}", script)
        # No dex connector and no notification service: no server -> dex or notifications egress is allowed.
        self.assertNotIn("dex.config", script)
        self.assertNotIn("argocd-notifications-cm", script)
        for label, docs in self.profiles.items():
            with self.subTest(profile=label):
                upstream = by_kind(docs, "ApisixUpstream", "platform-system")["argocd-server"]["spec"]
                self.assertEqual(upstream["externalNodes"],
                                 [{"type": "Domain", "name": "argocd-server.argocd.svc.cluster.local", "port": 80}])

    def test_bootstrap_installs_the_pinned_upstream_manifest(self):
        script = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
        self.assertIn(f"fetch_verified {UPSTREAM} ", script)
        self.assertRegex(script, r'kubectl apply --server-side --force-conflicts -n argocd -f "\$\{FETCH_DIR\}/argocd\.yaml"')
        pins = (ROOT / "configs/upstream-artifacts.sha256").read_text(encoding="utf-8")
        self.assertRegex(pins, rf"(?m)^[0-9a-f]{{64}}\s+{re.escape(UPSTREAM)}$")
        self.assertRegex((ROOT / "VERSIONS.md").read_text(encoding="utf-8"), r"(?m)^\| ArgoCD \| 3\.5\.0 \|")

    def test_scrape_targets_and_vm_egress_match(self):
        for label, docs in self.profiles.items():
            with self.subTest(profile=label):
                rendered = by_kind(docs, "ConfigMap", "platform-system")["victoria-metrics-scrape"]["data"]["scrape.yml"]
                scrape = yaml.safe_load(rendered)
                jobs = {j["job_name"]: [t for c in j.get("static_configs", []) for t in c["targets"]]
                        for j in scrape["scrape_configs"]}
                argocd_jobs = {job: targets for job, targets in jobs.items()
                               if any(".argocd." in t for t in targets)}
                self.assertEqual(argocd_jobs, {job: [target] for job, target in SCRAPE_TARGETS.items()})
                ports = sorted(int(t.rsplit(":", 1)[1]) for t in SCRAPE_TARGETS.values())
                admitted = sorted(p["port"] for np in by_kind(docs, "NetworkPolicy").values()
                                  for r in np["spec"].get("ingress") or [] if r["from"] == [VM_PEER]
                                  for p in r["ports"])
                self.assertEqual(admitted, ports)
                vm = by_kind(docs, "NetworkPolicy", "platform-system")["victoria-metrics-egress"]["spec"]
                self.assertIn({"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": NS}}}],
                               "ports": tcp(*ports)}, vm["egress"])

    def test_cilium_switch_drops_the_whole_set(self):
        on = self.profiles["chart default"]
        off = render("--set", "argocd.ciliumPolicies=false")
        self.assertFalse(by_kind(off, "CiliumNetworkPolicy") or by_kind(off, "NetworkPolicy"))
        strip = [d for d in on if not (d["kind"] in {"NetworkPolicy", "CiliumNetworkPolicy"}
                                       and d["metadata"].get("namespace") == NS)]
        self.assertEqual(len(strip), len(on) - len(EXPECTED_NP) - len(EXPECTED_CNP))
        self.assertEqual(off, strip)

    def test_live_test_registered_and_covers_the_entry_points(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        live = (ROOT / "tests" / LIVE_TEST).read_text(encoding="utf-8")
        for needle in ("argocd.argoproj.io/refresh", "git ls-remote", "https://${ARGOCD_HOST}/api/v1/settings",
                       "/auth/login", "/.well-known/openid-configuration", "expect_blocked", *UPSTREAM_POLICIES):
            self.assertIn(needle, live)
        for pname in (*EXPECTED_NP, *EXPECTED_CNP):
            self.assertIn(pname, live)


if __name__ == "__main__":
    unittest.main()
