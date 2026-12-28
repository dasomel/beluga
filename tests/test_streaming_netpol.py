#!/usr/bin/env python3
"""D-NP-STR-1 (#125 T-011/T-015): offline render checks for the streaming default-deny.

For every shipped beluga-data value profile (chart default, sso, Vagrant default Application, full, Kakao
Application):
1. streaming carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress), DNS, the
   Kafka, operator, Debezium, clickstream and Flink allows, a `to`/`from` on every rule, and the
   CiliumNetworkPolicies for the Kubernetes API and clickstream-gen's package index.
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is after the namespace and before
   every workload and operator CR in the namespace.
3. Every rendered pod (both charts, and the Flink SQL files) that names the Kafka bootstrap Service is admitted by
   kafka-ingress on that port and has the matching egress, and every client port peer is such a client. The same
   for the Debezium Connect REST and the Flink REST callers.
4. Cross-namespace flows match their configuration and the other side admits them (postgres-main-ingress,
   lakekeeper-ingress, seaweedfs-data-plane-restrict, VictoriaMetrics egress to 9249).
5. The live test is registered in tests/run-all.sh.
6. strimzi/flink.ciliumEntityEgress=false and clickstreamGen.ciliumFqdnEgress=false drop only their
   CiliumNetworkPolicies; strimzi.oauthListener drops the 9092 rules and adds the brokers' gateway egress.
7. Debezium Connect and the clickstream generator use only the SCRAM TLS listener while it is on (D-KTLS-2/4)
   and fall back to 9092, ingress and egress, when strimzi.scramTlsListener.enabled=false.
8. The Flink SQL files name the SCRAM TLS listener (D-KTLS-5a), and since the cutover (D-KTLS-5b) flink-cluster is
   admitted on it only while it is on, with no 9092 rule (9092 returns with strimzi.scramTlsListener.enabled=false).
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
NS = "streaming"
LIVE_TEST = "42-streaming-netpol.sh"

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
OPERATOR_KINDS = {"Kafka", "KafkaNodePool", "FlinkDeployment"}
POLICIES = {"allow-cluster-dns", "kafka-ingress", "kafka-egress", "strimzi-operator-egress",
            "kafka-entity-operator-egress", "debezium-connect-ingress", "debezium-connect-egress",
            "debezium-register-shop-egress", "clickstream-gen-egress", "flink-cluster-ingress", "flink-cluster-egress",
            "flink-sql-submit-egress", "flink-operator-egress", "strimzi-operator-metrics-ingress", "default-deny-all"}
KAFKA = (("strimzi.io/cluster", "beluga-kafka"), ("strimzi.io/kind", "Kafka"), ("strimzi.io/name", "beluga-kafka-kafka"))
BROKER = (("strimzi.io/name", "beluga-kafka-kafka"),)
CO = (("strimzi.io/kind", "cluster-operator"),)
EO = (("strimzi.io/name", "beluga-kafka-entity-operator"),)
FLINK_OP = (("app.kubernetes.io/name", "flink-kubernetes-operator"),)
STRIMZI_API = {"strimzi-operator-kube-apiserver-egress": CO, "kafka-entity-operator-kube-apiserver-egress": EO,
               # D-NP-STREAM-API-1: brokers read the trustbundle Secret at start-up.
               "kafka-broker-kube-apiserver-egress": BROKER}
FLINK_API = {"flink-cluster-kube-apiserver-egress": (("app", "flink-cluster"),),
             "flink-operator-kube-apiserver-egress": FLINK_OP}
FQDN_CNP = "clickstream-gen-package-index-egress"
CNPS = set(STRIMZI_API) | set(FLINK_API) | {FQDN_CNP}
KAFKA_HOST = re.compile(r"beluga-kafka-kafka-bootstrap(?:\.streaming(?:\.svc(?:\.cluster\.local)?)?)?:(\d+)")
CONNECT_HOST = re.compile(r"debezium-connect(?:\.streaming\.svc\.cluster\.local)?:8083")
FLINK_REST = re.compile(r"flink-cluster-rest(?:\.streaming\.svc\.cluster\.local)?(?::|.*-Drest\.port=)8081")
# The Flink SQL files (ConfigMap flink-sql-files) are submitted by the hook but their Kafka sources run on the
# JobManager/TaskManagers.
SQL_CONFIGMAP_OWNER = "flink-cluster"
# strimzi.scramTlsListener.port (D-KTLS-1).
TLS_PORT = 9095
# D-KTLS-5c: the plain 9092 listener, and with it the brokers' 9092 rules, exist only in the insecure dev profile
# (strimzi.scramTlsListener.enabled=false); no shipped profile renders them.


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
    return {(peer(p), ports(rule)) for rule in spec.get(direction) or [] for p in rule[key]}


def app(name):
    return (("app", name),)


def tcp(*numbers):
    return frozenset(("TCP", n) for n in numbers)


def pod_template(doc):
    spec = doc.get("spec") or {}
    if doc["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    return spec.get("template") or {}


def containers_text(template):
    spec = template.get("spec") or {}
    containers = spec.get("containers", []) + spec.get("initContainers", [])
    return json.dumps([{k: c.get(k) for k in ("env", "command", "args")} for c in containers])


def callers(docs, pattern):
    """{(namespace, app label): {port strings}} of every rendered pod whose containers match `pattern`."""
    found = {}
    for doc in docs:
        if doc["kind"] not in WORKLOAD_KINDS:
            continue
        template = pod_template(doc)
        hits = pattern.findall(containers_text(template))
        if hits:
            key = (doc["metadata"]["namespace"], template["metadata"]["labels"]["app"])
            found.setdefault(key, set()).update(hits)
    return found


def kafka_clients(docs):
    """{(pod labels, port)} of every Kafka client: pods naming the bootstrap Service and the SQL jobs."""
    clients = set()
    for (ns, name), hits in callers(docs, KAFKA_HOST).items():
        assert ns == NS, f"Kafka client outside {NS}: {ns}/{name} (needs a namespaceSelector peer)"
        clients |= {(app(name), int(p)) for p in hits}
    sql = by_kind(docs, "ConfigMap").get("flink-sql-files")
    if sql:
        for text in sql["data"].values():
            clients |= {(app(SQL_CONFIGMAP_OWNER), int(p)) for p in KAFKA_HOST.findall(text)}
    return clients


class StreamingNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(DATA, "beluga-data", *args) for name, args in PROFILES.items()}
        cls.platform = render(PLATFORM, "beluga-platform")

    def nps(self, docs):
        return by_kind(docs, "NetworkPolicy")

    def test_exact_policy_set_and_true_default_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = self.nps(docs), by_kind(docs, "CiliumNetworkPolicy")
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

    def test_allows_apply_before_the_deny_and_workloads_after(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = self.nps(docs)
                deny = wave(nps.pop("default-deny-all"))
                namespace = next(d for d in docs if d["kind"] == "Namespace" and d["metadata"]["name"] == NS)
                self.assertLess(wave(namespace), deny)
                allows = {**nps, **by_kind(docs, "CiliumNetworkPolicy")}
                for name, policy in allows.items():
                    self.assertLess(wave(policy), deny, f"{name} must be applied before default-deny-all")
                    self.assertGreater(wave(policy), wave(namespace))
                for workload in docs:
                    if (workload["kind"] in WORKLOAD_KINDS | OPERATOR_KINDS
                            and workload["metadata"].get("namespace") == NS):
                        self.assertGreater(wave(workload), deny, f"{workload['metadata']['name']} must start after the policies")

    def test_workloads_and_selectors(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                workloads = {(d["kind"], d["metadata"]["name"]): pod_template(d)["metadata"]["labels"]
                             for d in docs if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS}
                # A new workload here needs its own allow list before this test is widened.
                self.assertEqual(set(workloads), {("Deployment", "debezium-connect"), ("Deployment", "clickstream-gen"),
                                                  ("Job", "debezium-register-shop"), ("Job", "flink-sql-submit")})
                for (_kind, name), labels in workloads.items():
                    self.assertEqual(labels.get("app"), name)
                self.assertEqual(set(by_kind(docs, "Kafka")), {"beluga-kafka"})
                self.assertEqual(set(by_kind(docs, "KafkaNodePool")), {"mixed"})
                flink = by_kind(docs, "FlinkDeployment")
                self.assertEqual(set(flink), {"flink-cluster"})
                self.assertEqual(flink["flink-cluster"]["spec"]["podTemplate"]["metadata"]["labels"], {"app": "flink-cluster"})
                nps = self.nps(docs)
                selected = {name: np["spec"]["podSelector"] for name, np in nps.items()}
                for name in ("kafka-ingress", "kafka-egress"):
                    self.assertEqual(selected[name], {"matchLabels": dict(KAFKA)}, name)
                self.assertEqual(selected["strimzi-operator-egress"], {"matchLabels": dict(CO)})
                self.assertEqual(selected["kafka-entity-operator-egress"], {"matchLabels": dict(EO)})
                self.assertEqual(selected["flink-operator-egress"], {"matchLabels": dict(FLINK_OP)})
                # Every pod this chart renders in streaming has its own egress policy.
                egress_apps = {np["spec"]["podSelector"].get("matchLabels", {}).get("app")
                               for np in nps.values() if "Egress" in np["spec"]["policyTypes"]}
                self.assertLessEqual({labels["app"] for labels in workloads.values()} | {"flink-cluster"}, egress_apps)
                for name, labels in {**STRIMZI_API, **FLINK_API}.items():
                    self.assertEqual(by_kind(docs, "CiliumNetworkPolicy")[name]["spec"], {
                        "endpointSelector": {"matchLabels": dict(labels)},
                        "egress": [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [
                            {"port": "6443", "protocol": "TCP"}, {"port": "443", "protocol": "TCP"}]}]}]}, name)
                fqdn = by_kind(docs, "CiliumNetworkPolicy")[FQDN_CNP]["spec"]
                self.assertEqual(fqdn["endpointSelector"], {"matchLabels": {"app": "clickstream-gen"}})
                self.assertEqual(fqdn["egress"][1], {"toFQDNs": [{"matchName": "pypi.org"}, {"matchName": "files.pythonhosted.org"}],
                                                     "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]})
                command = by_kind(docs, "Deployment")["clickstream-gen"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
                # The generator installs its hash-pinned lock from the package index at every start.
                self.assertIn("--require-hashes", command)
                self.assertIn("/pylock/clickstream.txt", command)

    def test_dns_allow(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                spec = self.nps(docs)["allow-cluster-dns"]["spec"]
                self.assertEqual(spec["podSelector"], {})
                self.assertEqual(spec["policyTypes"], ["Egress"])
                (rule,) = spec["egress"]
                self.assertEqual([peer(t) for t in rule["to"]], [("kube-system", (("k8s-app", "kube-dns"),))])
                self.assertEqual(ports(rule), {("UDP", 53), ("TCP", 53)})

    def test_kafka_internal_flows(self):
        # Same peers as Strimzi's generated beluga-kafka-network-policy-kafka, without the client listeners' any-source.
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = self.nps(docs)
                internal = {f for f in flows(nps["kafka-ingress"]["spec"], "ingress")
                            if f[1] & tcp(9090, 9091, 8443)}
                self.assertEqual(internal, {
                    ((None, BROKER), tcp(9090)), ((None, CO), tcp(9090)),
                    ((None, BROKER), tcp(9091)), ((None, CO), tcp(9091)), ((None, EO), tcp(9091)),
                    ((None, CO), tcp(8443)),
                })
                self.assertEqual(flows(nps["kafka-egress"]["spec"], "egress"),
                                 {((None, BROKER), tcp(9090, 9091))})
                self.assertEqual(flows(nps["strimzi-operator-egress"]["spec"], "egress"),
                                 {((None, BROKER), tcp(9090, 9091, 8443))})
                self.assertEqual(flows(nps["kafka-entity-operator-egress"]["spec"], "egress"), {((None, BROKER), tcp(9091))})

    def test_kafka_client_listeners_match_their_clients(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                clients = kafka_clients(docs)
                self.assertEqual({c for c, _ in clients},
                                 {app("debezium-connect"), app("flink-cluster"), app("clickstream-gen")})
                nps = self.nps(docs)
                admitted = {(labels, port) for (ns, labels), p in flows(nps["kafka-ingress"]["spec"], "ingress")
                            if not p & tcp(9090, 9091, 8443) for _, port in p}
                self.assertTrue(all(ns is None for (ns, _), _p in flows(nps["kafka-ingress"]["spec"], "ingress")))
                self.assertEqual(admitted, clients)
                for client, port in clients:
                    egress = [np["spec"] for np in nps.values() if "Egress" in np["spec"]["policyTypes"]
                              and set(client) <= set(np["spec"]["podSelector"].get("matchLabels", {}).items())]
                    self.assertTrue(any(((None, BROKER), tcp(port)) in flows(spec, "egress") for spec in egress), client)
                tls = by_kind(docs, "Kafka")["beluga-kafka"]["spec"]["kafka"]["listeners"]
                listener_ports = {listener["port"] for listener in tls}
                self.assertLessEqual({port for _, port in clients}, listener_ports)
                # Strimzi's generated policy admits any source on a client listener without networkPolicyPeers
                # (the residual risk in the runbook): every client listener names exactly the clients kafka-ingress admits.
                for listener in tls:
                    if listener["port"] not in {port for _, port in clients}:
                        continue
                    peers = {tuple(sorted(peer["podSelector"]["matchLabels"].items()))
                             for peer in listener.get("networkPolicyPeers", [])}
                    self.assertTrue(all(set(peer) and "namespaceSelector" not in str(peer) for peer in peers))
                    self.assertEqual(peers, {labels for labels, port in clients if port == listener["port"]},
                                     listener["name"])

    def test_connect_and_flink_rest_callers(self):
        platform = callers(self.platform, FLINK_REST)
        self.assertEqual(set(platform), {("platform-system", "manager-domain-api")})
        self.assertEqual(callers(self.platform, CONNECT_HOST), {})
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = self.nps(docs)
                connect = callers(docs, CONNECT_HOST)
                self.assertEqual(set(connect), {(NS, "debezium-register-shop")})
                self.assertEqual(flows(nps["debezium-connect-ingress"]["spec"], "ingress"),
                                 {((None, app("debezium-register-shop")), tcp(8083)),
                                  ((None, app("debezium-connect")), tcp(8083))})
                self.assertEqual(flows(nps["debezium-register-shop-egress"]["spec"], "egress"),
                                 {((None, app("debezium-connect")), tcp(8083))})
                rest = set(callers(docs, FLINK_REST)) | set(platform)
                self.assertEqual(rest, {(NS, "flink-sql-submit"), ("platform-system", "manager-domain-api")})
                upstream = by_kind(docs, "ApisixUpstream")["flink"]["spec"]["externalNodes"]
                self.assertEqual(upstream, [{"type": "Domain", "name": "flink-cluster-rest.streaming.svc.cluster.local", "port": 8081}])
                rest_peers = {p for p, prt in flows(nps["flink-cluster-ingress"]["spec"], "ingress") if prt == tcp(8081)}
                self.assertEqual(rest_peers, {
                    ("platform-system", app("apisix")), ("platform-system", app("manager-domain-api")),
                    (None, app("flink-sql-submit")), (None, FLINK_OP), (None, app("flink-cluster"))})
                self.assertIn(((None, app("flink-cluster")), tcp(8081)), flows(nps["flink-sql-submit-egress"]["spec"], "egress"))
                self.assertEqual(flows(nps["flink-operator-egress"]["spec"], "egress"), {((None, app("flink-cluster")), tcp(8081))})

    def test_cross_namespace_egress_matches_configuration(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = self.nps(docs)
                s3 = {p["name"]: p["targetPort"] for p in by_kind(docs, "Service", "storage")["seaweedfs-s3"]["spec"]["ports"]}["s3"]
                flink_conf = by_kind(docs, "FlinkDeployment")["flink-cluster"]["spec"]["flinkConfiguration"]
                parts = urlsplit(flink_conf["s3.endpoint"])
                self.assertEqual((parts.hostname, parts.port), ("seaweedfs-s3.storage.svc.cluster.local", s3))
                sql = "\n".join(by_kind(docs, "ConfigMap")["flink-sql-files"]["data"].values())
                lk_port = {urlsplit(u).port for u in re.findall(r"'uri' = '([^']+)'", sql)}
                self.assertEqual({urlsplit(u).hostname for u in re.findall(r"'uri' = '([^']+)'", sql)},
                                 {"lakekeeper.lakehouse.svc.cluster.local"})
                (lk_port,) = lk_port
                keycloak = "keycloak.iam.svc.cluster.local:8080" in sql
                self.assertTrue(keycloak, "lakekeeper.openfga.enabled is on in every shipped profile")
                common = {(("lakehouse", app("lakekeeper")), tcp(lk_port)), (("storage", app("seaweedfs")), tcp(s3)),
                          (("iam", app("keycloak")), tcp(8080))}
                # D-KTLS-5b: the jobs run on the TLS listener only; the 9092 rule is gone.
                self.assertEqual(flows(nps["flink-cluster-egress"]["spec"], "egress"), common | {
                    ((None, app("flink-cluster")), tcp(8081, 6121, 6122, 6123, 6124, 6125)),
                    ((None, BROKER), tcp(TLS_PORT))})
                self.assertEqual(flows(nps["flink-sql-submit-egress"]["spec"], "egress"), common | {
                    ((None, app("flink-cluster")), tcp(8081))})
                # D-KTLS-4: Connect reaches Kafka only on the SCRAM TLS listener.
                self.assertEqual(flows(nps["debezium-connect-egress"]["spec"], "egress"), {
                    ((None, BROKER), tcp(TLS_PORT)), ((None, app("debezium-connect")), tcp(8083)),
                    (("database", (("cnpg.io/cluster", "postgres-main"),)), tcp(5432))})
                register = by_kind(docs, "Job")["debezium-register-shop"]["spec"]["template"]["spec"]["containers"][0]["args"][0]
                self.assertIn('"database.hostname": "postgres-main-rw.database.svc.cluster.local"', register)
                self.assertIn('"database.port": "5432"', register)
                # The other side admits each flow.
                pg = by_kind(docs, "NetworkPolicy", "database")["postgres-main-ingress"]["spec"]
                self.assertIn((("streaming", app("debezium-connect")), tcp(5432)), flows(pg, "ingress"))
                lk = by_kind(docs, "NetworkPolicy", "lakehouse")["lakekeeper-ingress"]["spec"]
                sw = by_kind(docs, "NetworkPolicy", "storage")["seaweedfs-data-plane-restrict"]["spec"]
                for caller in ("flink-cluster", "flink-sql-submit"):
                    self.assertTrue(any(("streaming", app(caller)) in [peer(f) for f in rule["from"]]
                                        and ("TCP", lk_port) in ports(rule) for rule in lk["ingress"]), caller)
                    self.assertTrue(any(("streaming", app(caller)) in [peer(f) for f in rule["from"]]
                                        and ("TCP", s3) in ports(rule) for rule in sw["ingress"]), caller)
        vm = by_kind(self.platform, "NetworkPolicy", "platform-system")["victoria-metrics-egress"]["spec"]
        self.assertIn((("streaming", app("flink-cluster")), tcp(9249)), flows(vm, "egress"))
        # The iam default-deny (D-NP-IAM-1) must admit both Flink callers to keycloak 8080.
        kc = by_kind(self.platform, "NetworkPolicy", "iam")["keycloak-ingress"]["spec"]
        self.assertEqual(kc["podSelector"], {"matchLabels": {"app": "keycloak"}})

        def admitted_apps(entry):
            if entry.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") != NS:
                return set()
            selector = entry.get("podSelector") or {}
            apps = {selector.get("matchLabels", {}).get("app")}
            for expr in selector.get("matchExpressions", []):
                if expr["key"] == "app" and expr["operator"] == "In":
                    apps |= set(expr["values"])
            return apps
        for caller in ("flink-cluster", "flink-sql-submit"):
            self.assertTrue(any(caller in admitted_apps(f) and ("TCP", 8080) in ports(rule)
                                for rule in kc["ingress"] for f in rule["from"]), caller)

    def test_switches_drop_only_their_policies(self):
        on = self.profiles["chart default"]
        for flag, names in (("strimzi.ciliumEntityEgress", set(STRIMZI_API)), ("flink.ciliumEntityEgress", set(FLINK_API)),
                            ("clickstreamGen.ciliumFqdnEgress", {FQDN_CNP})):
            with self.subTest(flag=flag):
                off = render(DATA, "beluga-data", "--set", f"{flag}=false")
                self.assertEqual(set(by_kind(off, "CiliumNetworkPolicy")), CNPS - names)
                strip = [d for d in on if not (d["kind"] == "CiliumNetworkPolicy" and d["metadata"]["name"] in names)]
                self.assertEqual(off, strip)

    def test_oauth_listener_variant(self):
        docs = render(DATA, "beluga-data", "--set", "strimzi.oauthListener=true")
        nps = self.nps(docs)
        for name, spec in ((n, np["spec"]) for n, np in nps.items()):
            for rule in (spec.get("ingress") or []) + (spec.get("egress") or []):
                self.assertNotIn(("TCP", 9092), ports(rule), f"{name}: 9092 is gone with the oauth listener")
        self.assertIn((("platform-system", app("apisix")), tcp(443)), flows(nps["kafka-egress"]["spec"], "egress"))
        listeners = {listener["port"] for listener in by_kind(docs, "Kafka")["beluga-kafka"]["spec"]["kafka"]["listeners"]}
        self.assertNotIn(9092, listeners)

    def test_migrated_clients_on_the_tls_listener_only(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                ingress = flows(self.nps(docs)["kafka-ingress"]["spec"], "ingress")
                for client in ("debezium-connect", "clickstream-gen"):
                    self.assertEqual({p for (_ns, labels), p in ingress if labels == app(client)}, {tcp(TLS_PORT)}, client)
        docs = render(DATA, "beluga-data", "--set", "strimzi.scramTlsListener.enabled=false")
        nps = self.nps(docs)
        ingress = flows(nps["kafka-ingress"]["spec"], "ingress")
        self.assertEqual(kafka_clients(docs), {(app("debezium-connect"), 9092), (app("flink-cluster"), 9092),
                                               (app("clickstream-gen"), 9092)})
        for client in ("debezium-connect", "clickstream-gen"):
            self.assertEqual({p for (_ns, labels), p in ingress if labels == app(client)}, {tcp(9092)}, client)
        self.assertIn(((None, BROKER), tcp(9092)), flows(nps["debezium-connect-egress"]["spec"], "egress"))
        # D-KTLS-5c: the dev profile carries the brokers' own 9092 rules; every shipped profile has none.
        self.assertIn(((None, BROKER), tcp(9092)), flows(nps["kafka-egress"]["spec"], "egress"))
        self.assertIn(((None, BROKER), tcp(9092)), flows(nps["kafka-ingress"]["spec"], "ingress"))
        self.assertNotIn(((None, BROKER), tcp(TLS_PORT)), flows(nps["debezium-connect-egress"]["spec"], "egress"))

    def test_flink_on_the_tls_listener_only_after_the_cutover(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps = self.nps(docs)
                self.assertIn((app("flink-cluster"), TLS_PORT), kafka_clients(docs))
                self.assertNotIn((app("flink-cluster"), 9092), kafka_clients(docs))
                ingress = flows(nps["kafka-ingress"]["spec"], "ingress")
                self.assertEqual({p for (_ns, labels), p in ingress if labels == app("flink-cluster")},
                                 {tcp(TLS_PORT)})
                egress = flows(nps["flink-cluster-egress"]["spec"], "egress")
                self.assertNotIn(((None, BROKER), tcp(9092)), egress)
        # The OAuth profile has no plain listener: Flink keeps only the TLS port.
        nps = self.nps(render(DATA, "beluga-data", "--set", "strimzi.oauthListener=true"))
        self.assertIn(((None, BROKER), tcp(TLS_PORT)), flows(nps["flink-cluster-egress"]["spec"], "egress"))
        # Listener off: the SQL and both policies are back on 9092 only.
        docs = render(DATA, "beluga-data", "--set", "strimzi.scramTlsListener.enabled=false")
        nps = self.nps(docs)
        self.assertEqual({(c, p) for c, p in kafka_clients(docs) if c == app("flink-cluster")}, {(app("flink-cluster"), 9092)})
        self.assertIn(((None, BROKER), tcp(9092)), flows(nps["flink-cluster-egress"]["spec"], "egress"))
        self.assertFalse([f for f in flows(nps["flink-cluster-egress"]["spec"], "egress") if ("TCP", TLS_PORT) in f[1]])

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        self.assertTrue((ROOT / "tests" / LIVE_TEST).is_file())


if __name__ == "__main__":
    unittest.main()
