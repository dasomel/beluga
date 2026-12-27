#!/usr/bin/env python3
"""D-NP-IAM-1 (#125 T-011/T-015): offline render checks for the iam default-deny.

For every shipped beluga-platform value profile (chart default, Vagrant Application with sso.yaml, Kakao Application)
and every beluga-data profile (chart default, sso, Vagrant, full, Kakao):
1. iam carries exactly the expected policies: a true namespace-wide default-deny (Ingress+Egress), DNS, the per-pod
   ingress/egress allows; a `to`/`from` on every rule; no CiliumNetworkPolicy (no iam pod uses the Kubernetes API);
   every policy carries the break-glass label beluga.internal/policy-set=iam-default-deny and nothing outside iam
   does; the runbooks delete by that label and pause beluga-root before beluga-platform.
2. Every allow is in an earlier ArgoCD sync-wave than the default-deny, which is after the namespace and before every
   workload (the Sync hooks included).
3. Every iam workload is selected by the policies through the label it really carries (the hooks' app labels).
4. Callers derived from the render: every rendered pod in either chart whose pod template or mounted ConfigMaps name
   keycloak/openldap/opa/openfga.iam is admitted by the iam ingress allows (DAG files run in the analytics
   app=airflow-trino-task task pods, not in Airflow), and no admitted peer lacks such a caller.
5. The other side: every egress rule in any rendered namespace that targets iam is admitted by an iam ingress allow on
   exactly the same ports for the same source pods, and every iam egress allow is admitted where it lands
   (postgres-main-ingress admits Keycloak and OpenFGA on 5432; victoria-metrics-egress names opa 8181).
6. Keycloak's own flows match its configuration (KC_DB_URL, LDAPS federation URL, single Service port 8080, health on
   the management port 9000 only), and the live test is registered.
7. The live test's LDAP-federation check is a read-only database query that fails closed, with no Keycloak admin login.
"""
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "gitops/charts/beluga-platform"
DATA = ROOT / "gitops/charts/beluga-data"
VALUES = ROOT / "gitops/values"
NS = "iam"
LIVE_TEST = "45-iam-netpol.sh"
SET_LABEL = {"beluga.internal/policy-set": "iam-default-deny"}
BREAK_GLASS = "-l beluga.internal/policy-set=iam-default-deny"
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
HOOKS = ["keycloak-clients", "keycloak-group-mapper", "keycloak-ldap-federation", "keycloak-role-migration",
         "keycloak-users"]
LDAP_HOOKS = ["openldap-init", "keycloak-ldap-federation"]


def ns_sel(name):
    return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": name}}}


def apps_in(namespace, *apps):
    peer = {"podSelector": {"matchExpressions": [{"key": "app", "operator": "In", "values": list(apps)}]}}
    return {**ns_sel(namespace), **peer} if namespace else peer


def app_in(namespace, app):
    peer = {"podSelector": {"matchLabels": {"app": app}}}
    return {**ns_sel(namespace), **peer} if namespace else peer


def tcp(*ports):
    return [{"protocol": "TCP", "port": p} for p in ports]


POSTGRES = {**ns_sel("database"), "podSelector": {"matchLabels": {"cnpg.io/cluster": "postgres-main"}}}
EXPECTED_NP = {
    "allow-cluster-dns": {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{
        "to": [{**ns_sel("kube-system"), "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]},
    "keycloak-ingress": {
        "podSelector": {"matchLabels": {"app": "keycloak"}}, "policyTypes": ["Ingress"],
        "ingress": [
            {"from": [apps_in("platform-system", "apisix", "manager-domain-api"),
                      apps_in("analytics", "trino", "airflow-trino-task"),
                      apps_in("lakehouse", "lakekeeper", "lakekeeper-bootstrap"),
                      apps_in("streaming", "flink-cluster", "flink-sql-submit"),
                      apps_in(None, *HOOKS)],
             "ports": tcp(8080)},
            {"from": [app_in(None, "keycloak")], "ports": tcp(7800, 57800)}]},
    "keycloak-egress": {
        "podSelector": {"matchLabels": {"app": "keycloak"}}, "policyTypes": ["Egress"],
        "egress": [{"to": [POSTGRES], "ports": tcp(5432)},
                   {"to": [app_in(None, "openldap")], "ports": tcp(636)},
                   {"to": [app_in(None, "keycloak")], "ports": tcp(7800, 57800)}]},
    "openldap-ingress": {
        "podSelector": {"matchLabels": {"app": "openldap"}}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [app_in(None, "keycloak")], "ports": tcp(636)},
                    {"from": [apps_in(None, *LDAP_HOOKS)], "ports": tcp(389)},
                    {"from": [app_in("analytics", "trino")], "ports": tcp(389, 636)},
                    {"from": [POSTGRES], "ports": tcp(389)}]},
    "opa-ingress": {
        "podSelector": {"matchLabels": {"app": "opa"}}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [app_in("analytics", "trino"), app_in("platform-system", "victoria-metrics")],
                     "ports": tcp(8181)}]},
    "openfga-ingress": {
        "podSelector": {"matchLabels": {"app": "openfga"}}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [apps_in("lakehouse", "lakekeeper", "lakekeeper-migrate", "lakekeeper-bootstrap")],
                     "ports": tcp(8081)}]},
    "openfga-egress": {
        "podSelector": {"matchLabels": {"app": "openfga"}}, "policyTypes": ["Egress"],
        "egress": [{"to": [POSTGRES], "ports": tcp(5432)}]},
    "keycloak-hooks-egress": {
        "podSelector": {"matchExpressions": [{"key": "app", "operator": "In", "values": HOOKS}]},
        "policyTypes": ["Egress"], "egress": [{"to": [app_in(None, "keycloak")], "ports": tcp(8080)}]},
    "openldap-hooks-egress": {
        "podSelector": {"matchExpressions": [{"key": "app", "operator": "In", "values": LDAP_HOOKS}]},
        "policyTypes": ["Egress"], "egress": [{"to": [app_in(None, "openldap")], "ports": tcp(389)}]},
    "default-deny-all": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
}
# iam Service name -> the app label of the pods behind it.
SERVICES = {"keycloak": "keycloak", "openldap": "openldap", "opa": "opa", "openfga": "openfga"}
IAM_HOST = re.compile(r"\b(keycloak|openldap|opa|openfga)\.iam(?:\.svc(?:\.cluster\.local)?)?\b")
# DAG files live in Airflow's ConfigMap but their token request runs in the KubernetesPodOperator task pod.
DAG_TASK = ("analytics", {"app": "airflow-trino-task"})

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
}
RUNBOOKS = [ROOT / "docs/runbooks/iam-network-policy.md", ROOT / "docs/runbooks/iam-network-policy-ko.md"]


def render(chart, release, *args):
    out = subprocess.check_output(["helm", "template", release, str(chart), "--namespace", "platform-system", *args],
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


def peer_admits(peer, src_ns, src_labels, own_ns):
    if "ipBlock" in peer:
        return False
    if "namespaceSelector" in peer:
        if not selects(peer["namespaceSelector"], {"kubernetes.io/metadata.name": src_ns}):
            return False
    elif src_ns != own_ns:
        return False
    return selects(peer.get("podSelector", {}), src_labels)


def admitted_ports(policies, dst_labels, src_ns, src_labels, own_ns=NS):
    """Ports on which an ingress allow selecting dst_labels admits the source."""
    ports = set()
    for np in policies.values():
        spec = np["spec"]
        if "Ingress" not in spec["policyTypes"] or not selects(spec["podSelector"], dst_labels):
            continue
        for rule in spec.get("ingress") or []:
            if any(peer_admits(p, src_ns, src_labels, own_ns) for p in rule.get("from") or []):
                ports |= {p["port"] for p in rule["ports"]}
    return ports


class IamNetpolRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.platform = {label: render(PLATFORM, "beluga-platform", *args) for label, args in PLATFORM_PROFILES.items()}
        cls.data = {label: render(DATA, "beluga-data", *args) for label, args in DATA_PROFILES.items()}

    def test_exact_policy_set_and_true_default_deny(self):
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                nps = by_kind(docs, "NetworkPolicy")
                self.assertEqual({n: p["spec"] for n, p in nps.items()}, EXPECTED_NP)
                self.assertEqual(by_kind(docs, "CiliumNetworkPolicy"), {}, "no iam pod uses the API or an FQDN")
                for pname, np in nps.items():
                    self.assertEqual(np["metadata"].get("labels"), SET_LABEL, f"{pname}: break-glass label")
                    for rule in np["spec"].get("egress") or []:
                        self.assertTrue(rule.get("to"), f"{pname}: egress rule without `to` (allow-all)")
                    for rule in np["spec"].get("ingress") or []:
                        self.assertTrue(rule.get("from"), f"{pname}: ingress rule without `from` (allow-all)")
                        for peer in rule["from"]:
                            self.assertNotIn("ipBlock", peer, f"{pname}: ipBlock peer")
                    if pname != "default-deny-all":
                        self.assertFalse(np["spec"]["podSelector"] == {} and "Ingress" in np["spec"]["policyTypes"],
                                         f"{pname}: namespace-wide ingress allow")
                labelled = [d for d in docs if (d["metadata"].get("labels") or {}).get("beluga.internal/policy-set")
                            == SET_LABEL["beluga.internal/policy-set"]]
                self.assertTrue(all(d["metadata"].get("namespace") == NS for d in labelled))
        for label, docs in self.data.items():
            with self.subTest(data_profile=label):
                self.assertFalse([d for d in docs if d["metadata"].get("namespace") == NS
                                  and d["kind"] in {"NetworkPolicy", "CiliumNetworkPolicy"}],
                                 "iam policies belong to beluga-platform only")

    def test_runbooks_break_glass_by_label_without_sso(self):
        for runbook in RUNBOOKS:
            with self.subTest(runbook=runbook.name):
                text = runbook.read_text(encoding="utf-8")
                self.assertIn(f"kubectl -n iam delete networkpolicy,ciliumnetworkpolicy {BREAK_GLASS}", text)
                root = text.index("kubectl -n argocd patch application beluga-root")
                child = text.index("kubectl -n argocd patch application beluga-platform")
                self.assertLess(root, child, "pause beluga-root before beluga-platform")
                self.assertNotIn("argocd app set", text.split("## ")[0])

    def test_allows_apply_before_the_deny_and_workloads_after(self):
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                nps = by_kind(docs, "NetworkPolicy")
                deny = wave(nps.pop("default-deny-all"))
                namespace = next(d for d in docs if d["kind"] == "Namespace" and d["metadata"]["name"] == NS)
                self.assertLess(wave(namespace), deny)
                for pname, policy in nps.items():
                    self.assertLess(wave(policy), deny, f"{pname} must be applied before default-deny-all")
                    self.assertGreater(wave(policy), wave(namespace))
                for workload in docs:
                    if workload["kind"] in WORKLOAD_KINDS and workload["metadata"].get("namespace") == NS:
                        self.assertGreater(wave(workload), deny, f"{workload['metadata']['name']} starts under the deny")

    def test_every_iam_workload_is_selected_by_its_label(self):
        expected = {"keycloak": "keycloak", "openldap": "openldap", "opa": "opa", "openfga": "openfga",
                    **{h: h for h in HOOKS}, "openldap-init": "openldap-init"}
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                workloads = {d["metadata"]["name"]: d for d in docs
                             if d["kind"] in WORKLOAD_KINDS and d["metadata"].get("namespace") == NS}
                self.assertEqual({n: (pod_template(w).get("metadata") or {}).get("labels") for n, w in workloads.items()},
                                 {n: {"app": a} for n, a in expected.items()})
                for name, workload in workloads.items():
                    spec = pod_template(workload)["spec"]
                    self.assertFalse(spec.get("hostNetwork"), f"{name}: hostNetwork bypasses pod policy")
                    # No iam pod talks to the API server (hence no CiliumNetworkPolicy): no kubectl, no client config.
                    text = json.dumps(spec)
                    self.assertNotIn("kubectl", text, f"{name}: API client in iam needs an API egress rule first")
                    self.assertNotIn("KUBERNETES_SERVICE_HOST", text)
                    self.assertFalse(spec.get("serviceAccountName"), f"{name}: dedicated ServiceAccount (API use?)")

    def test_callers_from_the_render_are_admitted(self):
        for plabel, pdocs in self.platform.items():
            for dlabel, ddocs in self.data.items():
                with self.subTest(platform=plabel, data=dlabel):
                    nps = by_kind(pdocs, "NetworkPolicy")
                    docs = pdocs + ddocs
                    data = {(d["metadata"].get("namespace"), d["metadata"]["name"]): json.dumps(d.get("data"))
                            for d in docs if d["kind"] == "ConfigMap"}
                    callers = set()
                    for doc in docs:
                        if doc["kind"] not in WORKLOAD_KINDS:
                            continue
                        ns = doc["metadata"].get("namespace")
                        tpl = pod_template(doc)
                        labels = (tpl.get("metadata") or {}).get("labels") or {}
                        own = json.dumps(tpl)
                        mounted = ""
                        for vol in tpl["spec"].get("volumes") or []:
                            sources = [vol] + ((vol.get("projected") or {}).get("sources") or [])
                            for src in sources:
                                if "configMap" in src:
                                    mounted += data.get((ns, src["configMap"]["name"]), "")
                        own_services = set(IAM_HOST.findall(own))
                        for service in own_services | set(IAM_HOST.findall(mounted)):
                            if (ns == "orchestration" and service not in own_services
                                    and DAG_TASK[1]["app"] in mounted):
                                src_ns, src_labels = DAG_TASK
                            else:
                                src_ns, src_labels = ns, labels
                            ports = admitted_ports(nps, {"app": SERVICES[service]}, src_ns, src_labels)
                            self.assertTrue(ports, f"{src_ns}/{src_labels} names {service}.iam but no iam allow "
                                                   f"admits it ({doc['kind']} {doc['metadata']['name']})")
                            callers.add((src_ns, tuple(sorted(src_labels.items())), service))
                    # Peers without a rendered pod naming the Service: the gateway (route upstream), the Flink
                    # session cluster (FlinkDeployment, SQL submitted by flink-sql-submit), Keycloak itself
                    # (LDAPS federation, set by keycloak-ldap-federation), PostgreSQL (pg_hba ldapserver), the
                    # keycloak-group-mapper (KC alias). Each is asserted in test_cross_namespace_counterparts.
                    self.assertIn(("lakehouse", (("app", "lakekeeper"),), "openfga"), callers)
                    self.assertIn(("analytics", (("app", "airflow-trino-task"),), "keycloak"), callers)
                    self.assertIn(("platform-system", (("app", "manager-domain-api"),), "keycloak"), callers)

    def test_cross_namespace_counterparts(self):
        """Every egress allow aimed at iam in any namespace is admitted here on exactly its ports, and back."""
        for plabel, pdocs in self.platform.items():
            for dlabel, ddocs in self.data.items():
                with self.subTest(platform=plabel, data=dlabel):
                    nps = by_kind(pdocs, "NetworkPolicy")
                    docs = pdocs + ddocs
                    seen = 0
                    for doc in docs:
                        src_ns = doc["metadata"].get("namespace")
                        if doc["kind"] != "NetworkPolicy" or src_ns == NS:
                            continue
                        spec = doc["spec"]
                        for rule in spec.get("egress") or []:
                            want = {p["port"] for p in rule.get("ports") or []}
                            for peer in rule.get("to") or []:
                                if peer.get("namespaceSelector", {}).get("matchLabels", {}).get(
                                        "kubernetes.io/metadata.name") != NS:
                                    continue
                                seen += 1
                                for dst in candidate_labels(peer.get("podSelector") or {}):
                                    for src in candidate_labels(spec["podSelector"]):
                                        got = admitted_ports(nps, dst, src_ns, src)
                                        self.assertEqual(want - got, set(),
                                                         f"{src_ns}/{doc['metadata']['name']} {src} -> iam {dst} "
                                                         f"{sorted(want)}: iam admits only {sorted(got)}")
                    self.assertGreaterEqual(seen, 10, "the caller namespaces' iam egress rules were not found")
                    # Our egress lands where it is admitted.
                    pg = by_kind(ddocs, "NetworkPolicy", "database")["postgres-main-ingress"]
                    for app in ("keycloak", "openfga"):
                        self.assertIn(5432, admitted_ports({"pg": pg}, {"cnpg.io/cluster": "postgres-main"}, NS,
                                                           {"app": app}, "database"))
                    vm = by_kind(pdocs, "NetworkPolicy", "platform-system")["victoria-metrics-egress"]["spec"]
                    self.assertIn({"to": [app_in("iam", "opa")], "ports": tcp(8181)}, vm["egress"])
                    # The gateway route's upstream is the Keycloak Service on 8080, admitted from app=apisix.
                    upstream = by_kind(pdocs, "ApisixUpstream")["keycloak"]["spec"]
                    self.assertEqual(upstream["externalNodes"],
                                     [{"type": "Domain", "name": "keycloak.iam.svc.cluster.local", "port": 8080}])
                    self.assertIn(8080, admitted_ports(nps, {"app": "keycloak"}, "platform-system", {"app": "apisix"}))

    def test_keycloak_flows_match_its_configuration(self):
        for label, docs in self.platform.items():
            with self.subTest(profile=label):
                kc = by_kind(docs, "Deployment")["keycloak"]["spec"]["template"]["spec"]
                container = kc["containers"][0]
                env = {e["name"]: e.get("value") for e in container["env"]}
                self.assertEqual(env["KC_DB_URL"],
                                 "jdbc:postgresql://postgres-main-rw.database.svc.cluster.local:5432/keycloak")
                self.assertEqual([p["containerPort"] for p in container["ports"]], [8080, 9000])
                for probe in ("readinessProbe", "livenessProbe"):
                    self.assertEqual(container[probe]["httpGet"]["port"], 9000)
                self.assertNotIn("--metrics-enabled=true", container["command"])
                # Default cache stack (jdbc-ping): JGroups on 7800 and FD_SOCK2 on 57800 between Keycloak pods.
                self.assertFalse([a for a in container["command"] if a.startswith(("--cache", "--cache-stack"))])
                self.assertEqual(by_kind(docs, "Service")["keycloak"]["spec"]["ports"],
                                 [{"name": "http", "port": 8080, "targetPort": 8080}])
                federation = json.dumps(by_kind(docs, "Job")["keycloak-ldap-federation"])
                self.assertIn('\\"connectionUrl\\": [\\"ldaps://openldap.iam.svc.cluster.local:636\\"]', federation)
                self.assertNotIn("ldap://openldap", federation)
                realm = by_kind(docs, "ConfigMap")["keycloak-realm"]["data"]
                for outbound in ("identityProviders\": [{", "backchannel.logout.url", "smtpServer\": {\""):
                    self.assertNotIn(outbound, json.dumps(realm), f"Keycloak outbound config ({outbound})")
                opa = by_kind(docs, "ConfigMap")["opa-config"]["data"]["config.yaml"]
                self.assertNotRegex(opa, r"(?m)^(services|bundles|status):", "OPA remote config needs an egress allow")
                scrape = yaml.safe_load(by_kind(docs, "ConfigMap", "platform-system")["victoria-metrics-scrape"]
                                        ["data"]["scrape.yml"])
                iam_targets = sorted(t for j in scrape["scrape_configs"] for c in j.get("static_configs", [])
                                     for t in c["targets"] if ".iam." in t)
                self.assertEqual(iam_targets, ["opa.iam.svc.cluster.local:8181"])

    def test_database_waits_can_succeed(self):
        """pg_isready without -U asks the OS for the user name. The PostgreSQL image has no entry for uid 1000, so
        it exits 3 (no attempt) forever, even with a healthy database (measured 2026-12-27)."""
        postgres_uid = 26
        docs = render(PLATFORM, "beluga-platform", "-f", str(VALUES / "sso.yaml")) + render(
            DATA, "beluga-data", "-f", str(VALUES / "sso.yaml"))
        waits = {}
        for doc in docs:
            if doc["kind"] not in WORKLOAD_KINDS:
                continue
            spec = pod_template(doc)["spec"]
            for container in spec.get("initContainers", []) + spec["containers"]:
                script = "\n".join(container.get("command", []) + container.get("args", []))
                for call in re.findall(r"pg_isready [^;\n]*", script):
                    uid = {**spec.get("securityContext", {}), **container.get("securityContext", {})}.get("runAsUser")
                    name = f"{doc['metadata']['name']}/{container['name']}"
                    waits[name] = call
                    if uid != postgres_uid:
                        self.assertRegex(call, r" -U \S+", f"{name} runs as uid {uid}")
        self.assertIn("keycloak/wait-for-database", waits)
        self.assertIn("openfga/wait-for-database", waits)

    def test_live_test_registered(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE_TEST}"', run_all)
        live = (ROOT / "tests" / LIVE_TEST).read_text(encoding="utf-8")
        for needle in ("/.well-known/openid-configuration", "grant_type", "expect_blocked",
                       "postgres-main-rw.database.svc.cluster.local", "up{job=\"opa\"}", *EXPECTED_NP):
            self.assertIn(needle, live)


class LiveFederationCheck(unittest.TestCase):
    """tests/45 reads the analyst's federation link from the Keycloak database, never with the Keycloak admin (#3)."""

    live = (ROOT / "tests" / LIVE_TEST).read_text(encoding="utf-8")

    def test_no_keycloak_admin_login(self):
        for pattern in (r"kcadm", r"KC_BOOTSTRAP_ADMIN", r"KEYCLOAK_ADMIN", r"keycloak-admin", r"credentials\.sh",
                        r"admin-cli", r"realms/master", r"/admin/(realms|master|serverinfo)", r"admin\.pass",
                        r"admin_token"):
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, self.live, re.I))

    def test_federation_check_runs_once_after_the_valid_grant(self):
        code = "\n".join(line for line in self.live.splitlines() if not line.lstrip().startswith("#"))
        uses = re.findall(r"^.*\brequire_ldap_federated\b(?!\(\)).*$", code, re.M)
        # Exactly one call, unindented: not in a branch, not `|| true`, not in a subshell.
        self.assertEqual(uses, ["require_ldap_federated"])
        valid_grant = re.search(r'^code="\$\(grant "\$\{CHECK_DIR\}/analyst\.pass"\)"\n'
                                r'if \[\[ "\$\{code\}" != "200" \]\].*?^fi$', code, re.M | re.S)
        self.assertIsNotNone(valid_grant, "the valid password grant and its status check were not found")
        self.assertGreater(code.index("\nrequire_ldap_federated\n"), valid_grant.end() - 1)

    def run_check(self, stdout="ldap", exec_rc=0, primary="postgres-main-1", sql_file=os.devnull):
        function = re.search(r"^require_ldap_federated\(\) \{.*?^\}$", self.live, re.M | re.S)
        self.assertIsNotNone(function, "require_ldap_federated() not found")
        script = "\n".join([
            "set -euo pipefail",
            'log_error() { echo "ERROR $*" >&2; }',
            'log_success() { echo "OK $*"; }',
            "kubectl() {",
            '  if [[ "$3" == get ]]; then printf %s "$STUB_PRIMARY"; return 0; fi',
            '  printf "%s\\n" "$*" >&2; printf "%s" "${@: -1}" >"$STUB_SQL"; printf %s "$STUB_OUT"; return "$STUB_RC"',
            "}",
            function.group(0),
            "require_ldap_federated",
        ])
        env = {"PATH": "/usr/bin:/bin", "STUB_OUT": stdout, "STUB_RC": str(exec_rc), "STUB_PRIMARY": primary,
               "STUB_SQL": str(sql_file)}
        return subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)

    def test_federated_user_passes_with_a_read_only_query(self):
        proc = self.run_check()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for needle in ("-n database exec postgres-main-1 -c postgres", "default_transaction_read_only=on",
                       "-d keycloak", "federation_link", "beluga-analyst"):
            self.assertIn(needle, proc.stderr)
        self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|CREATE|GRANT)\b", proc.stderr, re.I))

    def test_query_reads_the_analyst_of_realm_beluga_through_the_federation_link(self):
        """Run the script's SQL on a miniature of the Keycloak tables: the meaning is pinned, not the spelling."""
        with tempfile.TemporaryDirectory() as tmp:
            sql_file = Path(tmp) / "query.sql"
            self.assertEqual(self.run_check(sql_file=sql_file).returncode, 0)
            sql = sql_file.read_text(encoding="utf-8")

        def query(analyst_link):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript("""
                CREATE TABLE realm (id TEXT, name TEXT);
                CREATE TABLE component (id TEXT, provider_id TEXT, realm_id TEXT);
                CREATE TABLE user_entity (username TEXT, realm_id TEXT, federation_link TEXT);
                INSERT INTO realm VALUES ('r-b', 'beluga'), ('r-m', 'master');
                INSERT INTO component VALUES ('c-ldap', 'ldap', 'r-b'), ('c-krb', 'kerberos', 'r-b'),
                                             ('c-master', 'master-provider', 'r-m');
                INSERT INTO user_entity VALUES ('beluga-admin', 'r-b', 'c-ldap'),
                                               ('beluga-analyst', 'r-m', 'c-master');
            """)
            db.execute("INSERT INTO user_entity VALUES ('beluga-analyst', 'r-b', ?)", (analyst_link,))
            return [row[0] for row in db.execute(sql)]

        self.assertEqual(query("c-ldap"), ["ldap"])
        self.assertEqual(query("c-krb"), ["kerberos"])
        self.assertEqual(query(None), [])

    def test_fails_closed(self):
        for case in (dict(stdout=""), dict(stdout="kerberos"), dict(stdout="ldap\nldap"),
                     dict(exec_rc=1), dict(stdout="ldap", exec_rc=2), dict(primary="")):
            with self.subTest(case=case):
                proc = self.run_check(**case)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("ERROR", proc.stderr)
                self.assertNotIn("OK ", proc.stdout)


if __name__ == "__main__":
    unittest.main()
