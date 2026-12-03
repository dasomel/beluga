#!/usr/bin/env python3
"""D-NP-DB-1 (#125 T-011/T-015): offline render checks for the database default-deny.

For every shipped beluga-data value profile (chart default, sso, Vagrant default Application with the shop
generator lab, full with OpenMetadata, Kakao Application):
1. database carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress), DNS,
   postgres-main ingress/egress, the hook Jobs' egress, a `to`/`from` on every rule, and the CiliumNetworkPolicy
   for the Kubernetes API (plus the two shop-gen CiliumNetworkPolicies when the shop generator is on).
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is after the namespace and before
   every workload and the CNPG Cluster in the namespace.
3. Every rendered pod (both charts) whose container env/command/args name the postgres-main Service is admitted on
   5432 by postgres-main-ingress (shop-gen by its own CiliumNetworkPolicy), and every 5432 peer is such a client:
   no stale or speculative caller.
4. postgres-main egress matches its configuration (ObjectStore endpointURL, pg_hba LDAP server) and the other side
   of each flow admits it (seaweedfs-data-plane-restrict, VictoriaMetrics egress to 9187).
5. The live test is registered in tests/run-all.sh.
6. cnpg.ciliumEntityEgress=false (non-Cilium clusters) drops only the CiliumNetworkPolicy.
"""
import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "gitops/charts/beluga-data"
PLATFORM = ROOT / "gitops/charts/beluga-platform"
VALUES = ROOT / "gitops/values"
NS = "database"
LIVE_TEST = "41-database-netpol.sh"
CLUSTER = (("cnpg.io/cluster", "postgres-main"),)
PG_HOST = re.compile(r"postgres-main-r[wo]?\.database\.svc\.cluster\.local")

PROFILES = {
    "chart default": [],
    "sso": ["-f", str(VALUES / "sso.yaml")],
    "vagrant (gitops/apps/beluga-data.yaml)": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml")],
    "full": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml"),
             "-f", str(VALUES / "profile-full.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-data.yaml)": [
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml"), "-f", str(VALUES / "profile-full.yaml")],
}
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
POLICIES = {"allow-cluster-dns", "postgres-main-ingress", "postgres-main-egress", "database-hooks-egress",
            "default-deny-all"}
API_CNP = "postgres-main-kube-apiserver-egress"
SHOP_CNPS = {"shop-gen-db-ingress", "shop-gen-egress"}
# A client whose connection is made by another pod: the register Job only posts the connector config (with
# database.hostname) to Kafka Connect; debezium-connect opens the PostgreSQL connection.
CONNECTION_OWNER = {("streaming", "debezium-register-shop"): ("streaming", "debezium-connect")}


def render(chart, release, *args):
    out = subprocess.check_output(["helm", "template", release, str(chart), "--namespace", "storage", *args],
                                  text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind, namespace=NS):
    return {d["metadata"]["name"]: d for d in docs
            if d["kind"] == kind and d["metadata"].get("namespace") == namespace}


def wave(doc):
    return int((doc["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0"))


def peer(entry):
    """(namespace or None for the policy's own namespace, sorted pod labels)."""
    ns = entry.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
    labels = tuple(sorted((entry.get("podSelector") or {}).get("matchLabels", {}).items()))
    return ns, labels


def ports(rule):
    return frozenset((p.get("protocol", "TCP"), p["port"]) for p in rule.get("ports", []))


def flows(spec, direction):
    key = "to" if direction == "egress" else "from"
    return {(peer(p), ports(rule)) for rule in spec[direction] for p in rule[key]}


def app(name):
    return (("app", name),)


def pod_template(doc):
    spec = doc.get("spec") or {}
    if doc["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    return spec.get("template") or {}


def pg_clients(docs):
    """(namespace, app label) of every pod whose containers name the postgres-main Service."""
    clients = set()
    for doc in docs:
        if doc["kind"] not in WORKLOAD_KINDS:
            continue
        template = pod_template(doc)
        containers = (template.get("spec") or {}).get("containers", []) + (template.get("spec") or {}).get("initContainers", [])
        text = json.dumps([{k: c.get(k) for k in ("env", "command", "args")} for c in containers])
        if PG_HOST.search(text):
            key = (doc["metadata"]["namespace"], template["metadata"]["labels"]["app"])
            clients.add(CONNECTION_OWNER.get(key, key))
    return clients


class DatabaseNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(DATA, "beluga-data", *args) for name, args in PROFILES.items()}
        cls.platform = render(PLATFORM, "beluga-platform")

    @staticmethod
    def shop(docs):
        return "shop-gen" in by_kind(docs, "Deployment")

    def test_exact_policy_set_and_true_default_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(set(nps), POLICIES)
                self.assertEqual(set(cnps), {API_CNP} | (SHOP_CNPS if self.shop(docs) else set()))
                self.assertEqual(nps["default-deny-all"]["spec"], {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
                for name, np in nps.items():
                    for rule in np["spec"].get("egress") or []:
                        self.assertTrue(rule.get("to"), f"{name}: egress rule without `to` (allow-all)")
                    for rule in np["spec"].get("ingress") or []:
                        self.assertTrue(rule.get("from"), f"{name}: ingress rule without `from` (allow-all)")
                    if name != "default-deny-all":
                        self.assertFalse(np["spec"]["podSelector"] == {} and "Ingress" in np["spec"]["policyTypes"],
                                         f"{name}: namespace-wide ingress allow")
        self.assertTrue(self.shop(self.profiles["full"]))
        self.assertFalse(self.shop(self.profiles["chart default"]))

    def test_allows_apply_before_the_deny_and_workloads_after(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = by_kind(docs, "NetworkPolicy")
                deny = wave(nps.pop("default-deny-all"))
                namespace = next(d for d in docs if d["kind"] == "Namespace" and d["metadata"]["name"] == NS)
                self.assertLess(wave(namespace), deny)
                allows = {**nps, API_CNP: by_kind(docs, "CiliumNetworkPolicy")[API_CNP]}
                for name, policy in allows.items():
                    self.assertLess(wave(policy), deny, f"{name} must be applied before default-deny-all")
                    self.assertGreater(wave(policy), wave(namespace))
                for workload in docs:
                    if (workload["kind"] in WORKLOAD_KINDS | {"Cluster"}
                            and workload["metadata"].get("namespace") == NS):
                        self.assertGreater(wave(workload), deny, f"{workload['metadata']['name']} must start after the policies")

    def test_workloads_and_selectors(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                workloads = {(d["kind"], d["metadata"]["name"]): pod_template(d)["metadata"]["labels"]
                             for d in docs if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS}
                expected = {("Job", "shop-seed"), ("Job", "db-roles-setup")}
                if self.shop(docs):
                    expected.add(("Deployment", "shop-gen"))
                # A new workload here needs its own allow list before this test is widened.
                self.assertEqual(set(workloads), expected)
                self.assertEqual(workloads[("Job", "shop-seed")].get("app"), "shop-seed")
                self.assertEqual(workloads[("Job", "db-roles-setup")].get("app"), "db-roles-setup")
                self.assertEqual(set(by_kind(docs, "Cluster")), {"postgres-main"})
                nps = by_kind(docs, "NetworkPolicy")
                for name in ("postgres-main-ingress", "postgres-main-egress"):
                    self.assertEqual(nps[name]["spec"]["podSelector"], {"matchLabels": dict(CLUSTER)}, name)
                self.assertEqual(nps["database-hooks-egress"]["spec"]["podSelector"], {"matchExpressions": [
                    {"key": "app", "operator": "In", "values": ["shop-seed", "db-roles-setup"]}]})
                cnp = by_kind(docs, "CiliumNetworkPolicy")[API_CNP]
                self.assertEqual(cnp["spec"], {
                    "endpointSelector": {"matchLabels": dict(CLUSTER)},
                    "egress": [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [
                        {"port": "6443", "protocol": "TCP"}, {"port": "443", "protocol": "TCP"}]}]}]})

    def test_dns_allow(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                spec = by_kind(docs, "NetworkPolicy")["allow-cluster-dns"]["spec"]
                self.assertEqual(spec["podSelector"], {})
                self.assertEqual(spec["policyTypes"], ["Egress"])
                (rule,) = spec["egress"]
                self.assertEqual([peer(t) for t in rule["to"]], [("kube-system", (("k8s-app", "kube-dns"),))])
                self.assertEqual(ports(rule), {("UDP", 53), ("TCP", 53)})

    def test_postgres_ingress_matches_its_clients(self):
        platform_clients = pg_clients(self.platform)
        self.assertEqual(platform_clients, {("iam", "keycloak"), ("iam", "openfga")})
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                clients = pg_clients(docs) | platform_clients
                spec = by_kind(docs, "NetworkPolicy")["postgres-main-ingress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Ingress"])
                got = flows(spec, "ingress")
                pg_peers = {(ns or NS, dict(labels)["app"]) for (ns, labels), p in got
                            if p == frozenset({("TCP", 5432)})}
                admitted = set(pg_peers)
                if self.shop(docs):
                    cnp = by_kind(docs, "CiliumNetworkPolicy")["shop-gen-db-ingress"]["spec"]
                    self.assertEqual(cnp["endpointSelector"], {"matchLabels": dict(CLUSTER)})
                    admitted.add((NS, "shop-gen"))
                    self.assertNotIn((NS, "shop-gen"), pg_peers, "shop-gen stays in its pinned CiliumNetworkPolicy")
                self.assertEqual(admitted, clients)
                openmetadata = ("governance", "openmetadata") in clients
                self.assertEqual(openmetadata, _name in ("full", "kakao (csp/kakao-cloud/gitops/apps/beluga-data.yaml)"))
                self.assertEqual(got - {((ns if ns != NS else None, app(a)), frozenset({("TCP", 5432)}))
                                        for ns, a in pg_peers}, {
                    (("cnpg-system", ()), frozenset({("TCP", 5432), ("TCP", 8000)})),
                    ((None, CLUSTER), frozenset({("TCP", 5432), ("TCP", 8000)})),
                    (("platform-system", app("victoria-metrics")), frozenset({("TCP", 9187)})),
                })

    def test_postgres_egress_matches_its_configuration(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                s3 = {p["name"]: p["targetPort"] for p in by_kind(docs, "Service", "storage")["seaweedfs-s3"]["spec"]["ports"]}["s3"]
                store = by_kind(docs, "ObjectStore")["postgres-main-backups"]["spec"]["configuration"]["endpointURL"]
                parts = urlsplit(store)
                self.assertEqual((parts.hostname, parts.port), ("seaweedfs-s3.storage.svc.cluster.local", s3))
                hba = " ".join(by_kind(docs, "Cluster")["postgres-main"]["spec"]["postgresql"]["pg_hba"])
                self.assertEqual(re.findall(r"ldapserver=(\S+)", hba), ["openldap.iam.svc.cluster.local"])
                self.assertNotIn("ldaptls", hba)
                self.assertNotIn("ldapport", hba)
                spec = by_kind(docs, "NetworkPolicy")["postgres-main-egress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Egress"])
                self.assertEqual(flows(spec, "egress"), {
                    (("storage", app("seaweedfs")), frozenset({("TCP", s3)})),
                    (("iam", app("openldap")), frozenset({("TCP", 389)})),
                    ((None, CLUSTER), frozenset({("TCP", 5432), ("TCP", 8000)})),
                })
                hooks = by_kind(docs, "NetworkPolicy")["database-hooks-egress"]["spec"]
                self.assertEqual(flows(hooks, "egress"), {((None, CLUSTER), frozenset({("TCP", 5432)}))})
                for job in ("shop-seed", "db-roles-setup"):
                    command = by_kind(docs, "Job")[job]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
                    self.assertEqual(set(re.findall(r"-h (\S+)", command)), {"postgres-main-rw.database.svc.cluster.local"})
                    self.assertNotRegex(command, r"https?://")

    def test_cross_namespace_counterparts(self):
        vm = by_kind(self.platform, "NetworkPolicy", "platform-system")["victoria-metrics-egress"]["spec"]
        self.assertTrue(any(("database", CLUSTER) in [peer(t) for t in rule["to"]] and ("TCP", 9187) in ports(rule)
                            for rule in vm["egress"]))
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                s3 = {p["name"]: p["targetPort"] for p in by_kind(docs, "Service", "storage")["seaweedfs-s3"]["spec"]["ports"]}["s3"]
                sw = by_kind(docs, "NetworkPolicy", "storage")["seaweedfs-data-plane-restrict"]["spec"]
                self.assertTrue(any(("database", CLUSTER) in [peer(f) for f in rule["from"]]
                                    and ("TCP", s3) in ports(rule) for rule in sw["ingress"]))
                # Clients in other default-deny namespaces already name postgres-main 5432 in their egress.
                for ns, name in (("orchestration", "airflow-egress"), ("analytics", "superset-egress"),
                                 ("lakehouse", "lakekeeper-egress"), ("lakehouse", "lakekeeper-migrate-egress")):
                    spec = by_kind(docs, "NetworkPolicy", ns)[name]["spec"]
                    self.assertIn((("database", CLUSTER), frozenset({("TCP", 5432)})), flows(spec, "egress"), name)

    def test_cilium_switch_drops_only_the_api_rule(self):
        # cnpg.ciliumEntityEgress=false removes postgres-main-kube-apiserver-egress and nothing else (D-NP-DB-1).
        on = self.profiles["chart default"]
        self.assertIn(API_CNP, by_kind(on, "CiliumNetworkPolicy"))
        off = render(DATA, "beluga-data", "--set", "cnpg.ciliumEntityEgress=false")
        self.assertNotIn(API_CNP, by_kind(off, "CiliumNetworkPolicy"))
        strip = [d for d in on if not (d["kind"] == "CiliumNetworkPolicy" and d["metadata"]["name"] == API_CNP)]
        self.assertEqual(len(strip), len(on) - 1)
        self.assertEqual(off, strip)

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        self.assertTrue((ROOT / "tests" / LIVE_TEST).is_file())


if __name__ == "__main__":
    unittest.main()
