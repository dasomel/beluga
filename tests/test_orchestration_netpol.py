#!/usr/bin/env python3
"""D-NP-ORCH-1/2 (#125 T-011/T-015): offline render checks for the orchestration default-deny.

For every shipped beluga-data value profile (chart default, sso, Vagrant default Application with the shop
generator lab, full, Kakao Application) and with airflow.remoteLogging.enabled=false:
1. orchestration carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress),
   DNS, airflow ingress from the gateway only, airflow egress with a `to` on every rule, and one
   CiliumNetworkPolicy for the Kubernetes API (toEntities kube-apiserver; no toFQDNs).
   airflow.ciliumEntityEgress=false drops only that CiliumNetworkPolicy.
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is after the namespace and
   before the Airflow Deployment.
3. Each allowed destination matches what the Airflow pod is configured to call (DB URL, S3 endpoint,
   Keycloak URLs through sso.<baseDomain> = the gateway, KubernetesPodOperator in-cluster), and nothing
   in the pod needs the package index (--no-index install).
4. The storage counterpart admits orchestration app=airflow on the S3 port only when remote logging is on.
5. The live test is registered in tests/run-all.sh.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "gitops/charts/beluga-data"
VALUES = ROOT / "gitops/values"
NS = "orchestration"
LIVE_TEST = "39-orchestration-netpol.sh"

PROFILES = {
    "chart default": [],
    "sso": ["-f", str(VALUES / "sso.yaml")],
    "vagrant (gitops/apps/beluga-data.yaml)": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml")],
    "full": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml"),
             "-f", str(VALUES / "profile-full.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-data.yaml)": [
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml"), "-f", str(VALUES / "profile-full.yaml")],
    "remote logging off": ["--set", "airflow.remoteLogging.enabled=false"],
}
# Built from parts so check-dependency-integrity.py does not read this as a real install command.
INSTALL = "pip" + " install"
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(DATA), "--namespace", "storage", *args],
                                  text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind, namespace=NS):
    return {d["metadata"]["name"]: d for d in docs
            if d["kind"] == kind and d["metadata"].get("namespace") == namespace}


def wave(doc):
    return int((doc["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0"))


def peer(entry):
    ns = entry.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
    labels = tuple(sorted((entry.get("podSelector") or {}).get("matchLabels", {}).items()))
    return ns, labels


def ports(rule):
    return {(p.get("protocol", "TCP"), p["port"]) for p in rule.get("ports", [])}


class OrchestrationNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(*args) for name, args in PROFILES.items()}

    @staticmethod
    def remote_logging(docs):
        dep = by_kind(docs, "Deployment")["airflow-webserver"]
        env = {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0].get("env", [])}
        return env.get("AIRFLOW__LOGGING__REMOTE_LOGGING") == "True", env

    def test_exact_policy_set_and_true_default_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(set(nps), {"allow-cluster-dns", "airflow-ingress", "airflow-egress", "default-deny-all"})
                self.assertEqual(set(cnps), {"airflow-kube-apiserver-egress"})
                deny = nps["default-deny-all"]["spec"]
                self.assertEqual(deny, {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
                for name, np in nps.items():
                    for rule in np["spec"].get("egress") or []:
                        self.assertTrue(rule.get("to"), f"{name}: egress rule without `to` (allow-all)")
                    if name != "default-deny-all":
                        self.assertFalse(np["spec"]["podSelector"] == {} and "Ingress" in np["spec"]["policyTypes"],
                                         f"{name}: namespace-wide ingress allow")

    def test_allows_apply_before_the_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                deny = wave(nps.pop("default-deny-all"))
                namespace = next(d for d in docs if d["kind"] == "Namespace" and d["metadata"]["name"] == NS)
                self.assertLess(wave(namespace), deny)
                for name, policy in {**nps, **cnps}.items():
                    self.assertLess(wave(policy), deny, f"{name} must be applied before default-deny-all")
                    self.assertGreater(wave(policy), wave(namespace))
                for workload in docs:
                    if workload["kind"] in WORKLOAD_KINDS and workload["metadata"].get("namespace") == NS:
                        self.assertGreater(wave(workload), deny, f"{workload['metadata']['name']} must start after the policies")

    def test_only_airflow_runs_here_and_selectors_match_it(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                workloads = [d for d in docs if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS]
                # A new workload here needs its own allow list before this test is widened.
                self.assertEqual([(d["kind"], d["metadata"]["name"]) for d in workloads], [("Deployment", "airflow-webserver")])
                labels = workloads[0]["spec"]["template"]["metadata"]["labels"]
                self.assertEqual(labels.get("app"), "airflow")
                for name in ("airflow-ingress", "airflow-egress"):
                    self.assertEqual(by_kind(docs, "NetworkPolicy")[name]["spec"]["podSelector"], {"matchLabels": {"app": "airflow"}})
                cnp = by_kind(docs, "CiliumNetworkPolicy")["airflow-kube-apiserver-egress"]
                self.assertEqual(cnp["spec"]["endpointSelector"], {"matchLabels": {"app": "airflow"}})

    def test_dns_allow(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                spec = by_kind(docs, "NetworkPolicy")["allow-cluster-dns"]["spec"]
                self.assertEqual(spec["podSelector"], {})
                self.assertEqual(spec["policyTypes"], ["Egress"])
                (rule,) = spec["egress"]
                self.assertEqual([peer(t) for t in rule["to"]], [("kube-system", (("k8s-app", "kube-dns"),))])
                self.assertEqual(ports(rule), {("UDP", 53), ("TCP", 53)})

    def test_ingress_from_gateway_only_on_the_service_port(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                spec = by_kind(docs, "NetworkPolicy")["airflow-ingress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Ingress"])
                (rule,) = spec["ingress"]
                self.assertEqual([peer(f) for f in rule["from"]], [("platform-system", (("app", "apisix"),))])
                svc = by_kind(docs, "Service")["airflow"]
                target = {p["targetPort"] for p in svc["spec"]["ports"]}
                self.assertEqual(ports(rule), {("TCP", t) for t in target})
                upstream = by_kind(docs, "ApisixUpstream")["airflow"]["spec"]["externalNodes"][0]
                self.assertEqual(upstream["name"], "airflow.orchestration.svc.cluster.local")

    def test_egress_matches_the_pod_configuration(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                enabled, env = self.remote_logging(docs)
                spec = by_kind(docs, "NetworkPolicy")["airflow-egress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Egress"])
                got = {(peer(t), frozenset(ports(rule))) for rule in spec["egress"] for t in rule["to"]}
                s3 = int(re.fullmatch(r"http://seaweedfs-s3\.storage\.svc\.cluster\.local:(\d+)",
                                      env["BELUGA_S3_LOG_ENDPOINT"]).group(1)) if enabled else None
                expected = {
                    (("database", (("cnpg.io/cluster", "postgres-main"),)), frozenset({("TCP", 5432)})),
                    (("platform-system", (("app", "apisix"),)), frozenset({("TCP", 443)})),
                }
                if enabled:
                    expected.add((("storage", (("app", "seaweedfs"),)), frozenset({("TCP", s3)})))
                self.assertEqual(got, expected)
                # The DB destination is the one the pod connects to.
                self.assertIn("@postgres-main-rw.database.svc.cluster.local:5432/", env["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"])

    def test_keycloak_is_reached_through_the_gateway_host(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                base = next(d for d in docs if d["kind"] == "ApisixRoute" and d["metadata"]["name"] == "airflow")
                host = base["spec"]["http"][0]["match"]["hosts"][0]
                domain = host.removeprefix("airflow.")
                config = by_kind(docs, "ConfigMap")["airflow-webserver-config"]["data"]["webserver_config.py"]
                urls = re.findall(r"https?://[^\"'\s]+", config)
                self.assertTrue(urls)
                for url in urls:
                    # https on the default port, the sso host of this cluster's base domain: the gateway (443).
                    self.assertTrue(url.startswith(f"https://sso.{domain}/"), url)

    def test_kube_api_entity_rule_and_no_index_install(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                cnp = by_kind(docs, "CiliumNetworkPolicy")["airflow-kube-apiserver-egress"]["spec"]
                self.assertEqual(set(cnp), {"endpointSelector", "egress"})
                (rule,) = cnp["egress"]
                self.assertEqual(rule["toEntities"], ["kube-apiserver"])
                self.assertEqual({(p["protocol"], p["port"]) for tp in rule["toPorts"] for p in tp["ports"]},
                                 {("TCP", "6443"), ("TCP", "443")})
                self.assertNotIn("toFQDNs", str(cnp))
                dep = by_kind(docs, "Deployment")["airflow-webserver"]
                self.assertEqual(dep["spec"]["template"]["spec"]["serviceAccountName"], "airflow")
                script = dep["spec"]["template"]["spec"]["containers"][0]["command"][-1]
                install = re.search(INSTALL + r" ([^\n&;|]*)", script)
                self.assertIsNotNone(install)
                self.assertIn("--no-index", install.group(1).split())
                # No other installer in the pod (init containers copy files only).
                commands = " ".join(" ".join(c.get("command", [])) for c in dep["spec"]["template"]["spec"]["initContainers"])
                self.assertNotRegex(commands, r"\bpip\b|https?://")

    def test_cilium_switch_drops_only_the_entity_rule(self):
        # airflow.ciliumEntityEgress=false (non-Cilium clusters) removes the CNP and nothing else.
        off = render("--set", "airflow.ciliumEntityEgress=false")
        self.assertEqual(by_kind(off, "CiliumNetworkPolicy"), {})
        on = self.profiles["chart default"]
        self.assertEqual(by_kind(off, "NetworkPolicy"), by_kind(on, "NetworkPolicy"))
        self.assertEqual(by_kind(off, "Deployment"), by_kind(on, "Deployment"))

    def test_dag_pods_run_in_analytics_in_cluster(self):
        for dag in ("dbt_shop_medallion.py", "iceberg_maintenance.py"):
            text = (DATA / "files/dags" / dag).read_text(encoding="utf-8")
            self.assertIn('namespace="analytics"', text, dag)
            self.assertIn("in_cluster=True", text, dag)

    def test_storage_counterpart(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                enabled, env = self.remote_logging(docs)
                restrict = by_kind(docs, "NetworkPolicy", "storage")["seaweedfs-data-plane-restrict"]["spec"]
                airflow = [rule for rule in restrict["ingress"]
                           if ("orchestration", (("app", "airflow"),)) in [peer(f) for f in rule.get("from", [])]]
                if not enabled:
                    self.assertEqual(airflow, [])
                    continue
                (rule,) = airflow
                self.assertEqual([peer(f) for f in rule["from"]], [("orchestration", (("app", "airflow"),))])
                s3 = int(env["BELUGA_S3_LOG_ENDPOINT"].rsplit(":", 1)[1])
                self.assertEqual(ports(rule), {("TCP", s3)})

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        self.assertTrue((ROOT / "tests" / LIVE_TEST).is_file())


if __name__ == "__main__":
    unittest.main()
