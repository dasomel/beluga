#!/usr/bin/env python3
"""D-NP-PS-1 (#125 T-011/T-015): offline render checks for the platform-system default-deny.

For every shipped beluga-platform value profile (chart default, Vagrant Application with sso.yaml, Kakao Application)
and every beluga-data profile (chart default, sso, Vagrant, full, Kakao, and sso with the Kafka OAuth listener):
1. platform-system carries exactly the expected labelled set (DNS, per-pod allows, three CiliumNetworkPolicies, a true
   namespace-wide default-deny) next to exactly the thirteen older pod-scoped policies and the VictoriaMetrics CNP,
   which stay unlabelled; every egress rule has a `to`; the label is used nowhere else; platformSystem.ciliumPolicies
   =false drops the whole labelled set; the runbooks delete by that label and pause beluga-root before beluga-platform.
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is before every workload (the Sync
   hooks and the CNPG Cluster included).
3. Every platform-system workload carries the label its policies select; no hostNetwork; exactly the pods that use the
   Kubernetes API (ServiceAccount token or KUBE_API_URL) are selected by an API CiliumNetworkPolicy.
4. Gateway: every ApisixUpstream in either chart resolves to a pod that APISIX's egress reaches on the target port AND
   whose namespace admits platform-system app=apisix on that port; the data-plane ports stay open to every source
   (world/host/remote-node identities); the openid-connect discovery host is the gateway itself (443 hairpin).
5. Manager: every in-cluster URL in manager-domain-api's env is reachable by its egress and admitted on the other side.
6. Both directions across namespaces: every egress rule anywhere that targets platform-system is admitted here on the
   same ports; every ingress rule anywhere that admits a platform-system pod has a matching egress allow here; every
   cross-namespace egress allow of the labelled set is admitted where it lands.
7. The live test is registered.
"""
import json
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
NS = "platform-system"
LIVE_TEST = "46-platform-system-netpol.sh"
SET_KEY = "beluga.internal/policy-set"
SET_LABEL = {SET_KEY: "platform-system-default-deny"}
BREAK_GLASS = "-l beluga.internal/policy-set=platform-system-default-deny"
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
# Pod-scoped policies that predate the deny; kept where they are, unchanged and unlabelled (break-glass leaves them).
PRE_EXISTING_NP = {"apisix-admin-restrict", "manager-ingress", "manager-db-ingress", "manager-alert-intake-ingress",
                   "victoria-metrics-ingress", "victoria-metrics-egress", "grafana-ingress", "grafana-egress",
                   "vmalert-ingress", "vmalert-egress", "alertmanager-ingress", "alertmanager-egress",
                   "victoria-logs"}
PRE_EXISTING_CNP = {"victoria-metrics-entity-egress"}


def ns_sel(name):
    return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": name}}}


def pod(labels, namespace=None):
    peer = {"podSelector": {"matchLabels": labels}}
    return {**ns_sel(namespace), **peer} if namespace else peer


def app(name, namespace=None):
    return pod({"app": name}, namespace)


def tcp(*ports):
    return [{"protocol": "TCP", "port": p} for p in ports]


def rule(peer, *ports):
    return {"to": [peer], "ports": tcp(*ports)}


MANAGER_DB = {"cnpg.io/cluster": "manager-db"}
API_EGRESS = [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [
    {"port": "6443", "protocol": "TCP"}, {"port": "443", "protocol": "TCP"}]}]}]
EXPECTED_NP = {
    "allow-cluster-dns": {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{
        "to": [{**ns_sel("kube-system"), "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]},
    "apisix-egress": {"podSelector": {"matchLabels": {"app": "apisix"}}, "policyTypes": ["Egress"], "egress": [
        rule(app("apisix"), 443), rule(app("grafana"), 3000),
        rule(app("manager-domain-api"), 8787), rule(app("manager-web"), 80), rule(app("keycloak", "iam"), 8080),
        rule(pod({"app.kubernetes.io/name": "argocd-server"}, "argocd"), 8080),
        rule(app("airflow", "orchestration"), 8080), rule(app("trino", "analytics"), 8443),
        rule(app("superset", "analytics"), 8088), rule(app("lakekeeper", "lakehouse"), 8181),
        rule(app("seaweedfs", "storage"), 8333, 8888), rule(app("flink-cluster", "streaming"), 8081),
        rule(app("openmetadata", "governance"), 8585)]},
    "apisix-ingress-controller-egress": {"podSelector": {"matchLabels": {"app": "apisix-ingress-controller"}},
                                         "policyTypes": ["Egress"], "egress": [rule(app("apisix"), 9180)]},
    "manager-domain-api-egress": {"podSelector": {"matchLabels": {"app": "manager-domain-api"}},
                                  "policyTypes": ["Egress"], "egress": [
        rule(pod(MANAGER_DB), 5432), rule(app("apisix"), 443), rule(app("flink-cluster", "streaming"), 8081),
        rule(app("keycloak", "iam"), 8080), rule(app("lakekeeper", "lakehouse"), 8181),
        rule(app("trino", "analytics"), 8443)]},
    "manager-db-egress": {"podSelector": {"matchLabels": MANAGER_DB}, "policyTypes": ["Egress"], "egress": [
        rule(pod(MANAGER_DB), 5432, 8000), rule(app("seaweedfs", "storage"), 8333)]},
    "manager-db-migrate-egress": {"podSelector": {"matchLabels": {"app": "manager-db-migrate"}},
                                  "policyTypes": ["Egress"], "egress": [rule(pod(MANAGER_DB), 5432)]},
    "cnpg-cert-expiry-egress": {"podSelector": {"matchLabels": {"app": "cnpg-cert-expiry"}},
                                "policyTypes": ["Egress"], "egress": [rule(app("victoria-metrics"), 8428)]},
    "default-deny-all": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
}
API_USERS = ["apisix-ingress-controller", "cnpg-cert-expiry", "internal-ca-distribution", "manager-domain-api"]
EXPECTED_CNP = {
    "platform-system-kube-apiserver-egress": {
        "endpointSelector": {"matchExpressions": [{"key": "app", "operator": "In", "values": API_USERS}]},
        "egress": API_EGRESS},
    "manager-db-kube-apiserver-egress": {"endpointSelector": {"matchLabels": MANAGER_DB}, "egress": API_EGRESS},
    "manager-domain-api-github-egress": {
        "endpointSelector": {"matchLabels": {"app": "manager-domain-api"}},
        "egress": [
            {"toEndpoints": [{"matchLabels": {"k8s:io.kubernetes.pod.namespace": "kube-system",
                                              "k8s:k8s-app": "kube-dns"}}],
             "toPorts": [{"ports": [{"port": "53", "protocol": "ANY"}], "rules": {"dns": [{"matchPattern": "*"}]}}]},
            {"toFQDNs": [{"matchName": "api.github.com"}],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}]},
}
# Services the charts do not render (created by an operator or by the ArgoCD install): name.ns -> (pod labels, port map).
EXTERNAL_SERVICES = {
    ("argocd-server", "argocd"): ({"app.kubernetes.io/name": "argocd-server"}, {80: 8080}),
    ("flink-cluster-rest", "streaming"): ({"app": "flink-cluster", "component": "jobmanager"}, {8081: 8081}),
    ("manager-db-rw", NS): ({"cnpg.io/cluster": "manager-db", "cnpg.io/instanceRole": "primary"}, {5432: 5432}),
}
SVC_URL = re.compile(r"^(?:https?://)?([a-z0-9-]+)\.([a-z0-9-]+)\.svc(?:\.cluster\.local)?(?::(\d+))?(?:/|$)")

PLATFORM_PROFILES = {
    "chart default": [],
    "vagrant (gitops/apps/beluga-platform.yaml)": ["-f", str(VALUES / "sso.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-platform.yaml)": [
        "-f", str(PLATFORM / "values.yaml"), "-f", str(PLATFORM / "values-kakao.yaml"),
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml")],
}
DATA_PROFILES = {
    "chart default": [],
    "sso": ["-f", str(VALUES / "sso.yaml")],
    "vagrant": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml")],
    "full": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml"),
             "-f", str(VALUES / "profile-full.yaml")],
    "kakao": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml"),
              "-f", str(VALUES / "profile-full.yaml")],
    "sso + kafka oauth listener": ["-f", str(VALUES / "sso.yaml"), "--set", "strimzi.oauthListener=true"],
}
RUNBOOKS = [ROOT / "docs/runbooks/platform-system-network-policy.md",
            ROOT / "docs/runbooks/platform-system-network-policy-ko.md"]


def render(chart, release, *args):
    out = subprocess.check_output(["helm", "template", release, str(chart), "--namespace", NS, *args],
                                  text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind, namespace=NS):
    return {d["metadata"]["name"]: d for d in docs
            if d["kind"] == kind and d["metadata"].get("namespace") == namespace}


def wave(doc):
    return int((doc["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0"))


def pod_template(doc):
    if doc["kind"] == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]
    if doc["kind"] == "Pod":
        return doc
    return doc["spec"]["template"]


def selects(selector, labels):
    """Kubernetes label-selector semantics for matchLabels and the In operator (the only forms used here)."""
    if selector is None:
        return False
    for key, value in (selector.get("matchLabels") or {}).items():
        if labels.get(key) != value:
            return False
    for expr in selector.get("matchExpressions") or []:
        if expr["operator"] != "In":
            raise AssertionError(f"unsupported selector operator {expr['operator']}")
        if labels.get(expr["key"]) not in expr["values"]:
            return False
    return True


def candidate_labels(selector):
    """The label sets a selector stands for (one per In value), to test them against the other side's peers."""
    base = dict(selector.get("matchLabels") or {})
    sets = [base]
    for expr in selector.get("matchExpressions") or []:
        if expr["operator"] != "In":
            raise AssertionError(f"unsupported selector operator {expr['operator']}")
        sets = [{**s, expr["key"]: v} for s in sets for v in expr["values"]]
    return sets


def peer_matches(peer, ns, labels, own_ns):
    if "ipBlock" in peer:
        return False
    if "namespaceSelector" in peer:
        if not selects(peer["namespaceSelector"], {"kubernetes.io/metadata.name": ns}):
            return False
    elif ns != own_ns:
        return False
    return selects(peer.get("podSelector", {}), labels)


def admitted_ports(policies, dst_labels, src_ns, src_labels, own_ns):
    """Ports on which an ingress allow in own_ns selecting dst_labels admits the source (a rule without `from`
    admits every source)."""
    ports = set()
    for np in policies:
        spec = np["spec"]
        if "Ingress" not in spec["policyTypes"] or not selects(spec["podSelector"], dst_labels):
            continue
        for r in spec.get("ingress") or []:
            if "from" not in r or any(peer_matches(p, src_ns, src_labels, own_ns) for p in r["from"]):
                ports |= {p["port"] for p in r.get("ports") or []}
    return ports


def egress_ports(policies, src_labels, dst_ns, dst_labels, own_ns):
    """Ports on which an egress allow in own_ns selecting src_labels reaches the destination."""
    ports = set()
    for np in policies:
        spec = np["spec"]
        if "Egress" not in spec["policyTypes"] or not selects(spec["podSelector"], src_labels):
            continue
        for r in spec.get("egress") or []:
            if any(peer_matches(p, dst_ns, dst_labels, own_ns) for p in r.get("to") or []):
                ports |= {p["port"] for p in r.get("ports") or []}
    return ports


def netpols(docs, namespace):
    return [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"].get("namespace") == namespace]


def resolve(docs, service, namespace, port):
    """(pod labels, target port) behind <service>.<namespace>:<port>."""
    svc = by_kind(docs, "Service", namespace).get(service)
    if svc is None:
        labels, ports = EXTERNAL_SERVICES[(service, namespace)]
        return labels, ports[port]
    entry = next(p for p in svc["spec"]["ports"] if p["port"] == port)
    target = entry.get("targetPort", port)
    if not isinstance(target, int):
        raise AssertionError(f"{service}.{namespace}: named targetPort {target}")
    return svc["spec"]["selector"], target


class PlatformSystemNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.platform = {label: render(PLATFORM, "beluga-platform", *args) for label, args in PLATFORM_PROFILES.items()}
        cls.data = {label: render(DATA, "beluga-data", *args) for label, args in DATA_PROFILES.items()}
        cls.off = render(PLATFORM, "beluga-platform", "-f", str(VALUES / "sso.yaml"),
                         "--set", "platformSystem.ciliumPolicies=false")

    def labelled(self, docs):
        return [d for d in docs if (d["metadata"].get("labels") or {}).get(SET_KEY) == SET_LABEL[SET_KEY]]

    def test_exact_policy_set_and_true_default_deny(self):
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                nps = by_kind(docs, "NetworkPolicy")
                cnps = by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(set(nps), set(EXPECTED_NP) | PRE_EXISTING_NP)
                self.assertEqual(set(cnps), set(EXPECTED_CNP) | PRE_EXISTING_CNP)
                self.assertEqual({n: nps[n]["spec"] for n in EXPECTED_NP}, EXPECTED_NP)
                self.assertEqual({n: cnps[n]["spec"] for n in EXPECTED_CNP}, EXPECTED_CNP)
                for name in [*EXPECTED_NP, *EXPECTED_CNP]:
                    policy = nps.get(name) or cnps[name]
                    self.assertEqual(policy["metadata"].get("labels"), SET_LABEL, f"{name}: break-glass label")
                for name in PRE_EXISTING_NP | PRE_EXISTING_CNP:
                    policy = nps.get(name) or cnps[name]
                    self.assertNotIn(SET_KEY, policy["metadata"].get("labels") or {},
                                     f"{name} predates the deny: the label break-glass must leave it")
                for name, np in nps.items():
                    for r in np["spec"].get("egress") or []:
                        self.assertTrue(r.get("to"), f"{name}: egress rule without `to` (allow-all)")
                        self.assertFalse(any("ipBlock" in p for p in r["to"]), f"{name}: ipBlock peer")
                    if name != "default-deny-all":
                        self.assertNotEqual(np["spec"]["podSelector"], {} if "Ingress" in np["spec"]["policyTypes"]
                                            else None, f"{name}: namespace-wide ingress allow")
                self.assertTrue(all(d["metadata"].get("namespace") == NS for d in self.labelled(docs)))
                self.assertEqual(len(self.labelled(docs)), len(EXPECTED_NP) + len(EXPECTED_CNP))
        for label, docs in self.data.items():
            with self.subTest(data_profile=label):
                self.assertFalse([d for d in docs if d["metadata"].get("namespace") == NS
                                  and d["kind"] in {"NetworkPolicy", "CiliumNetworkPolicy"}],
                                 "platform-system policies belong to beluga-platform only")
                self.assertFalse(self.labelled(docs))
        # The switch drops the whole labelled set (the deny included) and nothing else.
        self.assertEqual(self.labelled(self.off), [])
        self.assertEqual(set(by_kind(self.off, "NetworkPolicy")), PRE_EXISTING_NP)

    def test_runbooks_break_glass_by_label_without_sso(self):
        for runbook in RUNBOOKS:
            with self.subTest(runbook=runbook.name):
                text = runbook.read_text(encoding="utf-8")
                self.assertIn(f"kubectl -n {NS} delete networkpolicy,ciliumnetworkpolicy {BREAK_GLASS}", text)
                root = text.index("kubectl -n argocd patch application beluga-root")
                child = text.index("kubectl -n argocd patch application beluga-platform")
                self.assertLess(root, child, "pause beluga-root before beluga-platform")
                self.assertIn("/operation", text, "a running sync operation must be cleared")
                self.assertIn("scale statefulset argocd-application-controller --replicas=0", text)
                self.assertNotIn(f"kubectl -n {NS} delete networkpolicy --all", text)
                self.assertNotIn(f"kubectl -n {NS} delete networkpolicy,ciliumnetworkpolicy --all", text)
                steps = [m.group(1) for m in re.finditer(r"rollout restart (\S+?)`", text)]
                self.assertEqual(steps[-1], "deployment/apisix", "APISIX restarts last")
                for earlier in ("deployment/manager-web", "deployment/apisix-ingress-controller"):
                    self.assertLess(steps.index(earlier), len(steps) - 1, earlier)
                self.assertLess(text.index("delete pod"),
                                text.index("rollout restart deployment/apisix-ingress-controller"),
                                "the audit DB restarts before the gateway stack")

    def test_allows_apply_before_the_deny_and_workloads_after(self):
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                policies = {d["metadata"]["name"]: d for d in self.labelled(docs)}
                deny = wave(policies.pop("default-deny-all"))
                for name, policy in policies.items():
                    self.assertLess(wave(policy), deny, f"{name} must be applied before default-deny-all")
                for doc in docs:
                    if doc["metadata"].get("namespace") != NS:
                        continue
                    if doc["kind"] in WORKLOAD_KINDS or doc["kind"] == "Cluster":
                        self.assertGreater(wave(doc), deny, f"{doc['metadata']['name']} starts under the deny")

    def test_workloads_are_selected_and_api_users_exact(self):
        expected = {"apisix": "apisix",
                    "apisix-ingress-controller": "apisix-ingress-controller", "manager-domain-api": "manager-domain-api",
                    "manager-web": "manager-web", "victoria-metrics": "victoria-metrics", "grafana": "grafana",
                    "vmalert": "vmalert", "alertmanager": "alertmanager", "victoria-logs": "victoria-logs",
                    "internal-ca-distribution": "internal-ca-distribution", "manager-db-migrate": "manager-db-migrate",
                    "cnpg-cert-expiry": "cnpg-cert-expiry"}
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                workloads = {d["metadata"]["name"]: d for d in docs
                             if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS}
                self.assertEqual(set(workloads), set(expected), "a new platform-system workload needs its flows here")
                api_cnp = by_kind(docs, "CiliumNetworkPolicy")["platform-system-kube-apiserver-egress"]["spec"]
                api_users = set()
                for name, workload in workloads.items():
                    tpl = pod_template(workload)
                    labels = (tpl.get("metadata") or {}).get("labels") or {}
                    self.assertEqual(labels.get("app"), expected[name], f"{name}: app label")
                    spec = tpl["spec"]
                    self.assertFalse(spec.get("hostNetwork"), f"{name}: hostNetwork bypasses pod policy")
                    # An API client here runs on a dedicated ServiceAccount (the RBAC that makes it one) or is
                    # pointed at the API explicitly; apisix mounts the default SA's token unused.
                    text = json.dumps(spec)
                    if spec.get("serviceAccountName") or "KUBE_API_URL" in text or "kubernetes.default" in text:
                        api_users.add(name)
                    if selects(api_cnp["endpointSelector"], labels):
                        self.assertIn(name, api_users, f"{name} gets API egress but uses no API credential")
                # Pods with an API credential: the three in the CNP, VictoriaMetrics (its own entity CNP, which the
                # alerting network contract pins) and manager-domain-api (projected kube-api volume).
                self.assertEqual(api_users, {"apisix-ingress-controller", "cnpg-cert-expiry",
                                             "internal-ca-distribution", "manager-domain-api", "victoria-metrics"})
                for name in api_users - {"victoria-metrics"}:
                    tpl_labels = pod_template(workloads[name])["metadata"]["labels"]
                    self.assertTrue(selects(api_cnp["endpointSelector"], tpl_labels), f"{name}: no API egress")
                # The CNPG instance pods (not rendered: created from the Cluster) carry cnpg.io/cluster=manager-db.
                self.assertIn("manager-db", by_kind(docs, "Cluster"))

    def test_gateway_upstreams_reachable_both_ways(self):
        for plabel, pdocs in self.platform.items():
            for dlabel, ddocs in self.data.items():
                with self.subTest(platform=plabel, data=dlabel):
                    docs = pdocs + ddocs
                    own = netpols(pdocs, NS)
                    upstreams = [d for d in docs if d["kind"] == "ApisixUpstream"]
                    self.assertGreaterEqual(len(upstreams), 11)
                    for route in (d for d in docs if d["kind"] == "ApisixRoute"):
                        for http in route["spec"]["http"]:
                            self.assertNotIn("backends", http, "a backends route needs its target derived here")
                    for up in upstreams:
                        for node in up["spec"]["externalNodes"]:
                            m = SVC_URL.match(node["name"])
                            self.assertTrue(m, node["name"])
                            labels, target = resolve(docs, m.group(1), m.group(2), node["port"])
                            dst_ns = m.group(2)
                            self.assertIn(target, egress_ports(own, {"app": "apisix"}, dst_ns, labels, NS),
                                          f"apisix egress -> {node['name']}:{node['port']} ({target})")
                            self.assertIn(target, admitted_ports(netpols(docs, dst_ns), labels, NS, {"app": "apisix"},
                                                                 dst_ns),
                                          f"{dst_ns} ingress must admit apisix on {target}")
                    # Data plane: every source (world, host, remote-node and every pod whose egress allows it).
                    for port in (9080, 443):
                        self.assertIn(port, admitted_ports(own, {"app": "apisix"}, "anywhere", {}, NS))
                    self.assertNotIn(9180, admitted_ports(own, {"app": "apisix"}, "anywhere", {}, NS))
                    self.assertEqual(admitted_ports(own, {"app": "apisix"}, NS, {"app": "apisix-ingress-controller"},
                                                    NS), {9080, 443, 9180})
                    # openid-connect discovery goes to the gateway's own sso host.
                    text = json.dumps([d for d in docs if d["kind"] == "ApisixRoute"])
                    hosts = set(re.findall(r'"discovery": "https://([^/]+)/', text))
                    self.assertTrue(hosts and all(h.startswith("sso.") for h in hosts), hosts)
                    self.assertIn(443, egress_ports(own, {"app": "apisix"}, NS, {"app": "apisix"}, NS))

    def test_manager_flows_match_its_configuration(self):
        for plabel, pdocs in self.platform.items():
            for dlabel, ddocs in self.data.items():
                with self.subTest(platform=plabel, data=dlabel):
                    docs = pdocs + ddocs
                    own = netpols(pdocs, NS)
                    api = by_kind(pdocs, "Deployment")["manager-domain-api"]["spec"]["template"]
                    env = {e["name"]: e.get("value") for e in api["spec"]["containers"][0]["env"]}
                    targets = []
                    for name, value in env.items():
                        m = SVC_URL.match(value or "")
                        if m and m.group(3):
                            targets.append((name, m.group(1), m.group(2), int(m.group(3))))
                    targets.append(("MANAGER_DB_HOST", env["MANAGER_DB_HOST"].split(".")[0], NS,
                                    int(env["MANAGER_DB_PORT"])))
                    self.assertGreaterEqual(len(targets), 6, targets)
                    for name, service, namespace, port in targets:
                        labels, target = resolve(docs, service, namespace, port)
                        self.assertIn(target, egress_ports(own, {"app": "manager-domain-api"}, namespace, labels, NS),
                                      f"manager-domain-api {name} -> {service}.{namespace}:{port}")
                        self.assertIn(target, admitted_ports(netpols(docs, namespace), labels, NS,
                                                             {"app": "manager-domain-api"}, namespace),
                                      f"{namespace} must admit manager-domain-api on {target} ({name})")
                    self.assertTrue(env["OIDC_ISSUER"].startswith("https://sso."))
                    self.assertIn(443, egress_ports(own, {"app": "manager-domain-api"}, NS, {"app": "apisix"}, NS))
                    self.assertEqual(env["KUBE_API_URL"], "https://kubernetes.default.svc")
                    # Nothing else may reach the manager beyond the gateway and Alertmanager's intake.
                    self.assertEqual(admitted_ports(own, {"app": "manager-domain-api"}, NS, {"app": "apisix"}, NS),
                                     {8787, 80})
                    self.assertEqual(admitted_ports(own, {"app": "manager-domain-api"}, NS, {"app": "grafana"}, NS),
                                     set())

    def test_cross_namespace_counterparts(self):
        """Both directions between platform-system and every other namespace, on exactly the same ports."""
        for plabel, pdocs in self.platform.items():
            for dlabel, ddocs in self.data.items():
                with self.subTest(platform=plabel, data=dlabel):
                    docs = pdocs + ddocs
                    own = netpols(pdocs, NS)
                    into, out_of = 0, 0
                    for doc in docs:
                        other = doc["metadata"].get("namespace")
                        if doc["kind"] != "NetworkPolicy" or other == NS:
                            continue
                        spec = doc["spec"]
                        # (a) their egress aimed here is admitted here.
                        for r in spec.get("egress") or []:
                            want = {p["port"] for p in r.get("ports") or []}
                            for peer in r.get("to") or []:
                                if peer.get("namespaceSelector", {}).get("matchLabels", {}).get(
                                        "kubernetes.io/metadata.name") != NS:
                                    continue
                                into += 1
                                for dst in candidate_labels(peer.get("podSelector") or {}):
                                    for src in candidate_labels(spec["podSelector"]):
                                        got = admitted_ports(own, dst, other, src, NS)
                                        self.assertEqual(want - got, set(), f"{other}/{doc['metadata']['name']} "
                                                         f"{src} -> {NS} {dst} {sorted(want)}: admitted {sorted(got)}")
                        # (b) their ingress admitting a platform-system pod has our egress counterpart.
                        for r in spec.get("ingress") or []:
                            want = {p["port"] for p in r.get("ports") or []}
                            for peer in r.get("from") or []:
                                if peer.get("namespaceSelector", {}).get("matchLabels", {}).get(
                                        "kubernetes.io/metadata.name") != NS:
                                    continue
                                out_of += 1
                                for src in candidate_labels(peer.get("podSelector") or {}):
                                    for dst in candidate_labels(spec["podSelector"]):
                                        got = egress_ports(own, src, other, dst, NS)
                                        self.assertEqual(want - got, set(), f"{other}/{doc['metadata']['name']} "
                                                         f"admits {NS} {src} on {sorted(want)}; our egress has "
                                                         f"{sorted(got)}")
                    self.assertGreaterEqual(into, 5, "the callers' egress rules into platform-system were not found")
                    self.assertGreaterEqual(out_of, 15, "the peers' ingress rules for platform-system were not found")
                    # (c) every cross-namespace egress allow of the labelled set lands on an admitting ingress.
                    for np in self.labelled(pdocs):
                        if np["kind"] != "NetworkPolicy":
                            continue
                        for r in np["spec"].get("egress") or []:
                            for peer in r["to"]:
                                dst_ns = peer.get("namespaceSelector", {}).get("matchLabels", {}).get(
                                    "kubernetes.io/metadata.name")
                                if dst_ns in (None, NS, "kube-system"):
                                    continue
                                if dst_ns == "governance" and not by_kind(ddocs, "Deployment", "governance"):
                                    continue
                                want = {p["port"] for p in r["ports"]}
                                for src in candidate_labels(np["spec"]["podSelector"]):
                                    for dst in candidate_labels(peer["podSelector"]):
                                        got = admitted_ports(netpols(docs, dst_ns), dst, NS, src, dst_ns)
                                        self.assertEqual(want - got, set(), f"{np['metadata']['name']} {src} -> "
                                                         f"{dst_ns} {dst} {sorted(want)}: admitted {sorted(got)}")

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        live = (ROOT / "tests" / LIVE_TEST).read_text(encoding="utf-8")
        for needle in ("expect_blocked", "%{num_connects}", "/.well-known/openid-configuration", "api.github.com",
                       *EXPECTED_NP, *EXPECTED_CNP):
            self.assertIn(needle, live)
        # Probe rules of tests/45 (#586): curl telnet:// times out (rc 28) after connecting to a server that never
        # speaks first, so BLOCKED needs rc 28 with 0 connects; REACHED needs connects >= 1 or rc 7; an exec (rc 1)
        # or DNS (rc 6) failure fails the run, and so does a failed `kubectl logs`.
        self.assertIn('"${rc}" -eq 28 && "${connects}" == 0', live)
        self.assertIn('"${rc}" -eq 7', live)
        self.assertNotIn("expect_no_http", live, "a 000 HTTP code cannot tell a drop from an exec/DNS failure")
        self.assertNotIn("logs \"${pod}\" --all-containers --prefix 2>/dev/null", live)


if __name__ == "__main__":
    unittest.main()
