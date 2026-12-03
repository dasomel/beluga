#!/usr/bin/env python3
"""D-NP-ANA-1/2 (#125 T-011/T-015): offline render checks for the analytics default-deny.

For every shipped beluga-data value profile (chart default, sso, Vagrant default Application with the shop
generator lab, full with the Trino worker, Kakao Application) and with lakekeeper.openfga.enabled=false:
1. analytics carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress), DNS,
   per-workload ingress/egress allows with a `to` on every egress rule, and one CiliumNetworkPolicy (Superset's
   package-index FQDN allow).
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is after the namespace and before
   every workload in the namespace.
3. The selectors match the rendered pod labels and the DAG task pod label, and each allowed destination is one
   the pod is configured to call (catalog/S3/OPA/LDAP/Keycloak/issuer URLs, DB URI, OAuth URLs, import Job URL,
   DAG BOOTSTRAP and Trino port); each allowed caller is a configured client (gateway upstream, Manager
   BELUGA_TRINO_BASE_URL, Superset database URI, DAG task pods).
4. The other side of each cross-namespace flow admits analytics app=trino (lakekeeper-ingress,
   seaweedfs-data-plane-restrict).
5. The live test is registered in tests/run-all.sh.
6. superset.ciliumFqdnEgress=false (non-Cilium clusters) drops only the CiliumNetworkPolicy.
"""
import ast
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
NS = "analytics"
LIVE_TEST = "40-analytics-netpol.sh"
TASK_LABEL = "airflow-trino-task"

PROFILES = {
    "chart default": [],
    "sso": ["-f", str(VALUES / "sso.yaml")],
    "vagrant (gitops/apps/beluga-data.yaml)": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml")],
    "full": ["-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "shop-generator-lab.yaml"),
             "-f", str(VALUES / "profile-full.yaml")],
    "kakao (csp/kakao-cloud/gitops/apps/beluga-data.yaml)": [
        "-f", str(VALUES / "sso.yaml"), "-f", str(VALUES / "domain-kakao.yaml"), "-f", str(VALUES / "profile-full.yaml")],
    "openfga off": ["--set", "lakekeeper.openfga.enabled=false"],
}
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
POLICIES = {"allow-cluster-dns", "trino-ingress", "trino-egress", "superset-ingress", "superset-egress",
            "superset-dashboard-import-egress", "airflow-trino-task-egress", "default-deny-all"}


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


def env_of(container):
    return {e["name"]: e.get("value") for e in container.get("env", [])}


def app(name):
    return (("app", name),)


def host_port(url):
    parts = urlsplit(url)
    return parts.hostname, parts.port or {"http": 80, "https": 443, "ldap": 389, "ldaps": 636}[parts.scheme]


def kpo_kwargs(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "KubernetesPodOperator")
    return {k.arg: k.value for k in call.keywords}, tree


class AnalyticsNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(DATA, "beluga-data", *args) for name, args in PROFILES.items()}
        cls.platform = render(PLATFORM, "beluga-platform")

    @staticmethod
    def base_domain(docs):
        route = by_kind(docs, "ApisixRoute")["trino"]
        return route["spec"]["http"][0]["match"]["hosts"][0].removeprefix("trino.")

    @staticmethod
    def values(docs):
        """Ports the chart rendered: Trino HTTP (Service), Superset (Service), Lakekeeper and S3 (Services)."""
        trino_svc = {p["name"]: p["targetPort"] for p in by_kind(docs, "Service")["trino"]["spec"]["ports"]}
        superset_svc = by_kind(docs, "Service")["superset"]["spec"]["ports"][0]["targetPort"]
        lakekeeper = by_kind(docs, "Service", "lakehouse")["lakekeeper"]["spec"]["ports"][0]["targetPort"]
        s3 = {p["name"]: p["targetPort"] for p in by_kind(docs, "Service", "storage")["seaweedfs-s3"]["spec"]["ports"]}["s3"]
        return trino_svc["http"], trino_svc["https"], superset_svc, lakekeeper, s3

    def test_exact_policy_set_and_true_default_deny(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                nps, cnps = by_kind(docs, "NetworkPolicy"), by_kind(docs, "CiliumNetworkPolicy")
                self.assertEqual(set(nps), POLICIES)
                self.assertEqual(set(cnps), {"superset-package-index-egress"})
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

    def test_workloads_and_selectors(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                workloads = {(d["kind"], d["metadata"]["name"]): d["spec"]["template"]["metadata"]["labels"]
                             for d in docs if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS}
                expected = {("Deployment", "trino-coordinator"), ("Deployment", "superset"), ("Job", "superset-dashboard-import")}
                if ("Deployment", "trino-worker") in workloads:
                    expected.add(("Deployment", "trino-worker"))
                # A new workload here needs its own allow list before this test is widened.
                self.assertEqual(set(workloads), expected)
                self.assertEqual(workloads[("Deployment", "trino-coordinator")].get("app"), "trino")
                if ("Deployment", "trino-worker") in workloads:
                    self.assertEqual(workloads[("Deployment", "trino-worker")].get("app"), "trino")
                self.assertEqual(workloads[("Deployment", "superset")].get("app"), "superset")
                self.assertEqual(workloads[("Job", "superset-dashboard-import")].get("app"), "superset-dashboard-import")
                nps = by_kind(docs, "NetworkPolicy")
                for name, label in (("trino-ingress", "trino"), ("trino-egress", "trino"), ("superset-ingress", "superset"),
                                    ("superset-egress", "superset"),
                                    ("superset-dashboard-import-egress", "superset-dashboard-import"),
                                    ("airflow-trino-task-egress", TASK_LABEL)):
                    self.assertEqual(nps[name]["spec"]["podSelector"], {"matchLabels": {"app": label}}, name)
                cnp = by_kind(docs, "CiliumNetworkPolicy")["superset-package-index-egress"]
                self.assertEqual(cnp["spec"]["endpointSelector"], {"matchLabels": {"app": "superset"}})
        self.assertIn(("Deployment", "trino-worker"),
                      {(d["kind"], d["metadata"]["name"]) for d in self.profiles["full"] if d["metadata"].get("namespace") == NS})

    def test_dag_task_pods_carry_the_selected_label(self):
        for dag in ("dbt_shop_medallion.py", "iceberg_maintenance.py"):
            kwargs, _tree = kpo_kwargs(DATA / "files/dags" / dag)
            self.assertEqual(ast.literal_eval(kwargs["namespace"]), NS, dag)
            self.assertEqual(ast.literal_eval(kwargs["labels"]), {"app": TASK_LABEL}, dag)
            text = (DATA / "files/dags" / dag).read_text(encoding="utf-8")
            # The token request and the Trino client inside BOOTSTRAP: the two egress destinations.
            self.assertIn("'http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token'", text)
            self.assertTrue("V1EnvVar(name=\"DBT_TRINO_PORT\", value=\"8443\")" in text
                            or "host='trino.analytics.svc.cluster.local', port=8443" in text, dag)

    def test_airflow_rolls_on_dag_change(self):
        # D-NP-ANA-3: subPath DAG mounts never update, so the task-pod label only reaches the scheduler on a
        # restart; the pod template must hash the DAG sources.
        for name, docs in self.profiles.items():
            deploys = [d for d in docs if d and d.get("kind") == "Deployment"
                       and d["metadata"]["name"] == "airflow-webserver"]
            self.assertEqual(len(deploys), 1, name)
            annotations = deploys[0]["spec"]["template"]["metadata"].get("annotations") or {}
            self.assertRegex(str(annotations.get("checksum/dags", "")), r"^[0-9a-f]{64}$", name)

    def test_dns_allow(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                spec = by_kind(docs, "NetworkPolicy")["allow-cluster-dns"]["spec"]
                self.assertEqual(spec["podSelector"], {})
                self.assertEqual(spec["policyTypes"], ["Egress"])
                (rule,) = spec["egress"]
                self.assertEqual([peer(t) for t in rule["to"]], [("kube-system", (("k8s-app", "kube-dns"),))])
                self.assertEqual(ports(rule), {("UDP", 53), ("TCP", 53)})

    def test_trino_ingress_matches_its_callers(self):
        manager = by_kind(self.platform, "Deployment", "platform-system")["manager-domain-api"]
        self.assertEqual(manager["spec"]["template"]["metadata"]["labels"].get("app"), "manager-domain-api")
        manager_env = env_of(manager["spec"]["template"]["spec"]["containers"][0])
        self.assertEqual(host_port(manager_env["BELUGA_TRINO_BASE_URL"]), ("trino.analytics.svc.cluster.local", 8443))
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                http, https, _superset, _lk, _s3 = self.values(docs)
                spec = by_kind(docs, "NetworkPolicy")["trino-ingress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Ingress"])
                self.assertEqual(flows(spec, "ingress"), {
                    (("platform-system", app("apisix")), frozenset({("TCP", https)})),
                    (("platform-system", app("manager-domain-api")), frozenset({("TCP", https)})),
                    ((None, app("superset")), frozenset({("TCP", https)})),
                    ((None, app(TASK_LABEL)), frozenset({("TCP", https)})),
                    ((None, app("trino")), frozenset({("TCP", http)})),
                })
                upstream = by_kind(docs, "ApisixUpstream")["trino"]["spec"]
                self.assertEqual(upstream["scheme"], "https")
                self.assertEqual((upstream["externalNodes"][0]["name"], upstream["externalNodes"][0]["port"]),
                                 ("trino.analytics.svc.cluster.local", https))
                job = by_kind(docs, "Job")["superset-dashboard-import"]
                script = job["spec"]["template"]["spec"]["containers"][0]["command"][-1]
                self.assertIn(f"@trino.analytics.svc.cluster.local:{https}/iceberg", script)

    def test_trino_egress_matches_its_configuration(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                http, _https, _superset, lakekeeper, s3 = self.values(docs)
                cms, secrets = by_kind(docs, "ConfigMap"), by_kind(docs, "Secret")
                catalog = cms["trino-catalog-iceberg"]["data"]["iceberg.properties"]
                access = cms["trino-access-control"]["data"]["access-control.properties"]
                groups = secrets["trino-group-provider"]["stringData"]["group-provider.properties"]
                password = secrets["trino-password-authenticator"]["stringData"]["password-authenticator.properties"]
                coordinator = secrets["trino-coordinator-config"]["stringData"]["config.properties"]
                prop = lambda text, key: re.search(rf"^\s*{re.escape(key)}=(\S+)", text, re.M).group(1)
                called = {
                    host_port(prop(catalog, "iceberg.rest-catalog.uri")),
                    host_port(prop(catalog, "s3.endpoint")),
                    host_port(prop(groups, "ldap.url")),
                    host_port(prop(password, "ldap.url")),
                    *(host_port(prop(access, k)) for k in ("opa.policy.uri", "opa.policy.row-filters-uri",
                                                           "opa.policy.column-masking-uri")),
                }
                openfga = "iceberg.rest-catalog.oauth2.server-uri" in catalog
                if openfga:
                    called.add(host_port(prop(catalog, "iceberg.rest-catalog.oauth2.server-uri")))
                issuer = prop(coordinator, "http-server.authentication.oauth2.issuer")
                self.assertEqual(issuer, f"https://sso.{self.base_domain(docs)}/realms/beluga")
                self.assertEqual(host_port(prop(coordinator, "discovery.uri")), ("trino", http))
                expected_called = {
                    ("lakekeeper.lakehouse.svc.cluster.local", lakekeeper),
                    ("seaweedfs-s3.storage.svc.cluster.local", s3),
                    ("openldap.iam.svc.cluster.local", 389),
                    ("openldap.iam.svc.cluster.local", 636),
                    ("opa.iam.svc.cluster.local", 8181),
                }
                if openfga:
                    expected_called.add(("keycloak.iam.svc.cluster.local", 8080))
                self.assertEqual(called, expected_called)
                spec = by_kind(docs, "NetworkPolicy")["trino-egress"]["spec"]
                self.assertEqual(spec["policyTypes"], ["Egress"])
                expected = {
                    ((None, app("trino")), frozenset({("TCP", http)})),
                    (("lakehouse", app("lakekeeper")), frozenset({("TCP", lakekeeper)})),
                    (("storage", app("seaweedfs")), frozenset({("TCP", s3)})),
                    (("iam", app("opa")), frozenset({("TCP", 8181)})),
                    (("iam", app("openldap")), frozenset({("TCP", 389), ("TCP", 636)})),
                    (("platform-system", app("apisix")), frozenset({("TCP", 443)})),
                }
                if openfga:
                    expected.add((("iam", app("keycloak")), frozenset({("TCP", 8080)})))
                self.assertEqual(flows(spec, "egress"), expected)

    def test_superset_policies_match_its_configuration(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                _http, https, uiport, _lk, _s3 = self.values(docs)
                nps = by_kind(docs, "NetworkPolicy")
                ingress = nps["superset-ingress"]["spec"]
                self.assertEqual(flows(ingress, "ingress"), {
                    (("platform-system", app("apisix")), frozenset({("TCP", uiport)})),
                    ((None, app("superset-dashboard-import")), frozenset({("TCP", uiport)})),
                })
                upstream = by_kind(docs, "ApisixUpstream")["superset"]["spec"]["externalNodes"][0]
                self.assertEqual((upstream["name"], upstream["port"]), ("superset.analytics.svc.cluster.local", uiport))
                egress = nps["superset-egress"]["spec"]
                self.assertEqual(flows(egress, "egress"), {
                    (("database", (("cnpg.io/cluster", "postgres-main"),)), frozenset({("TCP", 5432)})),
                    ((None, app("trino")), frozenset({("TCP", https)})),
                    (("platform-system", app("apisix")), frozenset({("TCP", 443)})),
                })
                pod = by_kind(docs, "Deployment")["superset"]["spec"]["template"]["spec"]
                main = pod["containers"][0]
                self.assertIn("@postgres-main-rw.database.svc.cluster.local:5432/superset", env_of(main)["SQLALCHEMY_DATABASE_URI"])
                config = by_kind(docs, "Secret")["superset-config"]["stringData"]["superset_config.py"]
                # Quoted URL values only (the file's comments mention http://... in prose).
                urls = re.findall(r'"(https?://[^"]+)"', config)
                self.assertEqual(len(urls), 5, urls)
                for url in urls:
                    self.assertTrue(url.startswith(f"https://sso.{self.base_domain(docs)}/"), url)
                # The pod-start install contacts the index (no --no-index): the FQDN allow is required.
                (install,) = [c for c in pod["initContainers"] if c["name"] == "install-authlib"]
                command = install["command"][-1]
                self.assertRegex(command, r"\buv pip install\b")
                self.assertNotIn("--no-index", command)
                cnp = by_kind(docs, "CiliumNetworkPolicy")["superset-package-index-egress"]["spec"]
                self.assertEqual(set(cnp), {"endpointSelector", "egress"})
                dns, fqdn = cnp["egress"]
                self.assertEqual(dns["toEndpoints"], [{"matchLabels": {"k8s:io.kubernetes.pod.namespace": "kube-system",
                                                                       "k8s:k8s-app": "kube-dns"}}])
                self.assertEqual(dns["toPorts"][0]["rules"], {"dns": [{"matchPattern": "*"}]})
                self.assertEqual(fqdn["toFQDNs"], [{"matchName": "pypi.org"}, {"matchName": "files.pythonhosted.org"}])
                self.assertEqual(fqdn["toPorts"], [{"ports": [{"port": "443", "protocol": "TCP"}]}])
                self.assertNotIn("toEntities", str(cnp))
                self.assertNotIn("toCIDR", str(cnp))

    def test_import_job_and_task_egress(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                _http, https, uiport, _lk, _s3 = self.values(docs)
                nps = by_kind(docs, "NetworkPolicy")
                self.assertEqual(flows(nps["superset-dashboard-import-egress"]["spec"], "egress"),
                                 {((None, app("superset")), frozenset({("TCP", uiport)}))})
                job = by_kind(docs, "Job")["superset-dashboard-import"]["spec"]["template"]["spec"]
                script = job["containers"][0]["command"][-1]
                self.assertIn(f'BASE_URL = "http://superset:{uiport}"', script)
                self.assertNotRegex(script, r"\bpip\b")
                self.assertEqual(flows(nps["airflow-trino-task-egress"]["spec"], "egress"), {
                    (("iam", app("keycloak")), frozenset({("TCP", 8080)})),
                    ((None, app("trino")), frozenset({("TCP", https)})),
                })

    def test_cross_namespace_counterparts(self):
        for _name, docs in self.profiles.items():
            with self.subTest(profile=_name):
                _http, _https, _ui, lakekeeper, s3 = self.values(docs)
                lk = by_kind(docs, "NetworkPolicy", "lakehouse")["lakekeeper-ingress"]["spec"]
                self.assertTrue(any(("analytics", app("trino")) in [peer(f) for f in rule["from"]]
                                    and ("TCP", lakekeeper) in ports(rule) for rule in lk["ingress"]))
                sw = by_kind(docs, "NetworkPolicy", "storage")["seaweedfs-data-plane-restrict"]["spec"]
                self.assertTrue(any(("analytics", app("trino")) in [peer(f) for f in rule["from"]]
                                    and ("TCP", s3) in ports(rule) for rule in sw["ingress"]))

    def test_cilium_switch_drops_only_the_fqdn_rule(self):
        # superset.ciliumFqdnEgress=false removes superset-package-index-egress and nothing else (D-NP-ANA-2).
        on = self.profiles["chart default"]
        self.assertIn("superset-package-index-egress", by_kind(on, "CiliumNetworkPolicy"))
        off = render(DATA, "beluga-data", "--set", "superset.ciliumFqdnEgress=false")
        self.assertEqual(by_kind(off, "CiliumNetworkPolicy"), {})
        strip = [d for d in on if not (d["kind"] == "CiliumNetworkPolicy"
                                       and d["metadata"]["name"] == "superset-package-index-egress")]
        self.assertEqual(len(strip), len(on) - 1)
        self.assertEqual(off, strip)

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        self.assertTrue((ROOT / "tests" / LIVE_TEST).is_file())


if __name__ == "__main__":
    unittest.main()
