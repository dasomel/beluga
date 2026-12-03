#!/usr/bin/env python3
"""Static/offline unit tests for scripts/ci/check-k8s-security-baseline.py (Issue #125).

Exercises the pure parsing/classification functions directly against synthetic
resource dicts, so it needs no live cluster and no `helm template` render.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "ci" / "check-k8s-security-baseline.py"
SPEC = importlib.util.spec_from_file_location("beluga_k8s_security_baseline", MODULE_PATH)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mod
SPEC.loader.exec_module(mod)


def container(name, *, run_as_non_root=None, allow_priv_esc=None, read_only_fs=None,
              seccomp=None, drop=None, add=None, privileged=None):
    sc = {}
    if run_as_non_root is not None:
        sc["runAsNonRoot"] = run_as_non_root
    if allow_priv_esc is not None:
        sc["allowPrivilegeEscalation"] = allow_priv_esc
    if read_only_fs is not None:
        sc["readOnlyRootFilesystem"] = read_only_fs
    if seccomp is not None:
        sc["seccompProfile"] = {"type": seccomp}
    if drop is not None or add is not None:
        sc["capabilities"] = {}
        if drop is not None:
            sc["capabilities"]["drop"] = drop
        if add is not None:
            sc["capabilities"]["add"] = add
    if privileged is not None:
        sc["privileged"] = privileged
    return {"name": name, "securityContext": sc} if sc else {"name": name}


RESTRICTED = dict(run_as_non_root=True, allow_priv_esc=False, read_only_fs=True,
                   seccomp="RuntimeDefault", drop=["ALL"])


class NetworkPolicyCoverageTests(unittest.TestCase):
    def test_empty_ingress_and_egress_is_default_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "deny-all", "namespace": "app"},
              "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}}
        cov = mod.network_policy_coverage([np])
        self.assertTrue(cov["app"]["defaultDenyIngress"])
        self.assertTrue(cov["app"]["defaultDenyEgress"])

    def test_scoped_pod_selector_does_not_count_as_default_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "scoped", "namespace": "app"},
              "spec": {"podSelector": {"matchLabels": {"app": "x"}}, "policyTypes": ["Ingress"]}}
        cov = mod.network_policy_coverage([np])
        self.assertFalse(cov["app"]["defaultDenyIngress"])

    def test_allow_rule_present_is_not_default_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "allow-dns", "namespace": "app"},
              "spec": {"podSelector": {}, "policyTypes": ["Egress"],
                       "egress": [{"ports": [{"port": 53}]}]}}
        cov = mod.network_policy_coverage([np])
        self.assertFalse(cov["app"]["defaultDenyEgress"])

    def test_omitted_policy_types_with_empty_selector_denies_ingress_only(self) -> None:
        # K8s defaults policyTypes to [Ingress] (+ Egress only if egress rules exist).
        np = {"kind": "NetworkPolicy", "metadata": {"name": "implicit", "namespace": "app"},
              "spec": {"podSelector": {}}}
        cov = mod.network_policy_coverage([np])
        self.assertTrue(cov["app"]["defaultDenyIngress"])
        self.assertFalse(cov["app"]["defaultDenyEgress"])

    def test_omitted_policy_types_with_ingress_rules_is_not_default_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "implicit-allow", "namespace": "app"},
              "spec": {"podSelector": {}, "ingress": [{"from": [{"podSelector": {}}]}]}}
        cov = mod.network_policy_coverage([np])
        self.assertFalse(cov["app"]["defaultDenyIngress"])

    def test_omitted_policy_types_with_egress_rules_is_not_default_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "implicit-egress", "namespace": "app"},
              "spec": {"podSelector": {}, "egress": [{"ports": [{"port": 53}]}]}}
        cov = mod.network_policy_coverage([np])
        self.assertFalse(cov["app"]["defaultDenyEgress"])

    def test_explicit_egress_only_type_does_not_deny_ingress(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"name": "egress-only", "namespace": "app"},
              "spec": {"podSelector": {}, "policyTypes": ["Egress"]}}
        cov = mod.network_policy_coverage([np])
        self.assertFalse(cov["app"]["defaultDenyIngress"])
        self.assertTrue(cov["app"]["defaultDenyEgress"])

    def test_namespace_with_no_networkpolicy_is_absent(self) -> None:
        cov = mod.network_policy_coverage([])
        self.assertEqual(cov, {})

    def test_omitted_policy_types_default_to_ingress_only(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"namespace": "app"},
              "spec": {"podSelector": {}}}
        cov = mod.network_policy_coverage([np])["app"]
        self.assertTrue(cov["defaultDenyIngress"])
        self.assertFalse(cov["defaultDenyEgress"])

    def test_omitted_policy_types_with_egress_rule_is_not_egress_deny(self) -> None:
        np = {"kind": "NetworkPolicy", "metadata": {"namespace": "app"},
              "spec": {"podSelector": {}, "egress": [{"to": [{"ipBlock": {"cidr": "10.0.0.0/8"}}]}]}}
        cov = mod.network_policy_coverage([np])["app"]
        self.assertTrue(cov["defaultDenyIngress"])
        self.assertFalse(cov["defaultDenyEgress"])

    def test_new_namespace_gap_fails_ratchet(self) -> None:
        report = {"namespaces": [{"namespace": "new", "podSecurityLabels": {}}],
                  "summary": {"namespacesWithoutDefaultDenyBothList": ["new"]},
                  "workloadsWithGaps": [], "exposures": []}
        errors = mod.gate_errors(report, set(mod.PSA_BASELINE), [])
        self.assertTrue(any("namespace new: missing full default-deny" in error
                            for error in errors))

    def test_workload_in_undeclared_namespace_fails_ratchet(self) -> None:
        resources = [{"kind": "Deployment", "_chart": "t",
                      "metadata": {"name": "app", "namespace": "undeclared"},
                      "spec": {"template": {"spec": {
                          "containers": [container("app", **RESTRICTED)]}}}}]
        report = mod.build_report(resources, {})
        self.assertIn("undeclared", report["summary"]["namespacesWithoutDefaultDenyBothList"])
        errors = mod.gate_errors(report, set(mod.PSA_BASELINE), resources)
        self.assertTrue(any("namespace undeclared: missing full default-deny" in error
                            for error in errors))
        self.assertIn("namespace undeclared: missing restricted PSA labels", errors)

    def test_maven_download_needs_fqdn_allow_after_egress_deny(self) -> None:
        resources = [
            {"kind": "NetworkPolicy", "metadata": {"namespace": "app"},
             "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}},
            {"kind": "Job", "metadata": {"namespace": "app"}, "spec": {"template": {"spec": {
                "containers": [{"command": ["curl https://repo1.maven.org/example.jar"]}]}}}},
        ]
        coverage = mod.network_policy_coverage(resources)
        self.assertIn("repo1.maven.org", mod.egress_preflight_errors(resources, coverage)[0])
        resources.append({"kind": "CiliumNetworkPolicy", "metadata": {"namespace": "app"},
                          "spec": {"egress": [{"toFQDNs": [{"matchName": "repo1.maven.org"}]}]}})
        self.assertEqual(mod.egress_preflight_errors(resources, coverage), [])

    def test_pip_install_needs_index_allow_unless_offline(self) -> None:
        """D-NP-ORCH-2: only --no-index on the install's own command (and no find-links) is offline."""
        # Built from parts so check-dependency-integrity.py does not read these fixtures as real installs.
        install = "pip" + " install"

        def errors_for(script: str) -> list[str]:
            resources = [
                {"kind": "NetworkPolicy", "metadata": {"namespace": "app"},
                 "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}},
                {"kind": "Deployment", "metadata": {"namespace": "app"}, "spec": {"template": {"spec": {
                    "containers": [{"command": ["bash", "-c", script]}]}}}},
            ]
            return mod.egress_preflight_errors(resources, mod.network_policy_coverage(resources))

        online = [
            f"{install} --no-cache-dir --require-hashes -r /pylock/a.txt && run",
            f"{install} --no-index --find-links https://example.org/wheels -r /pylock/a.txt",
            f"{install} --no-index -fhttps://example.org/wheels -r /pylock/a.txt",
            # The flag on a different command does not make this install offline.
            f"{install} -r /pylock/a.txt && echo --no-index",
            f"{install} --no-index -r /pylock/a.txt; uv {install} -r /pylock/b.txt",
            # A backslash-newline continues the same command: the find-links source still counts.
            f"{install} --no-index \\\n  --find-links https://example.org/wheels -r /pylock/a.txt",
            f"{install} --no-index \\\r\n  -fhttps://example.org/wheels -r /pylock/a.txt",
            # An escaped backslash followed by a continuation (odd run of three) still continues.
            f"{install} --no-index x\\\\\\\n  --find-links https://example.org/wheels -r /pylock/a.txt",
        ]
        for script in online:
            with self.subTest(script=script):
                self.assertEqual(len(errors_for(script)), 2, "pypi.org and files.pythonhosted.org expected")
        offline = [
            f"{install} --no-index --no-cache-dir --require-hashes -r /pylock/a.txt && \\\nairflow db migrate",
            f"uv {install} --no-index --require-hashes -r /pylock/a.txt",
            f"{install} --no-index \\\n  --require-hashes -r /pylock/a.txt",
            # An escaped backslash before the newline ends the command: the next line is a separate command.
            f"{install} --no-index -r /pylock/a.txt \\\\\n  echo --find-links https://example.org/wheels",
        ]
        for script in offline:
            with self.subTest(script=script):
                self.assertEqual(errors_for(script), [])


class WorkloadFindingsTests(unittest.TestCase):
    def _deployment(self, containers, pod_extra=None):
        spec = {"containers": containers, **(pod_extra or {})}
        return {"kind": "Deployment", "_chart": "t", "metadata": {"name": "d", "namespace": "app"},
                "spec": {"template": {"spec": spec}}}

    def test_fully_restricted_container_has_no_gaps(self) -> None:
        resource = self._deployment([container("c", **RESTRICTED)])
        workloads, review = mod.workload_findings([resource])
        self.assertEqual(review, [])
        self.assertEqual(workloads[0]["gaps"], [])

    def test_net_bind_service_add_is_allowed(self) -> None:
        resource = self._deployment([container("c", **RESTRICTED, add=["NET_BIND_SERVICE"])])
        workloads, _ = mod.workload_findings([resource])
        self.assertEqual(workloads[0]["gaps"], [])

    def test_disallowed_capability_add_fails_ratchet(self) -> None:
        resource = self._deployment([container("c", **RESTRICTED, add=["SYS_ADMIN"])])
        report = mod.build_report([resource], {})
        gap = "container c: capabilities.add includes SYS_ADMIN (only NET_BIND_SERVICE allowed)"
        self.assertIn(gap, report["workloadsWithGaps"][0]["gaps"])
        errors = mod.gate_errors(report, set(mod.PSA_BASELINE), [resource])
        self.assertTrue(any(gap in error and "new runtime gaps" in error for error in errors))

    def test_same_name_different_kind_runtime_gap_fails_ratchet(self) -> None:
        baseline_gap = "container apisix: readOnlyRootFilesystem not true"
        report = {"namespaces": [],
                  "summary": {"namespacesWithoutDefaultDenyBothList": []},
                  "workloadsWithGaps": [
                      {"kind": "Job", "namespace": "platform-system", "name": "apisix",
                       "gaps": ["container apisix: privileged:true"]},
                      {"kind": "Deployment", "namespace": "platform-system", "name": "apisix",
                       "gaps": [baseline_gap]},
                  ], "exposures": []}
        errors = mod.gate_errors(report, set(mod.PSA_BASELINE), [])
        self.assertTrue(any("('Job', 'platform-system', 'apisix')" in error
                            and "privileged:true" in error for error in errors))

    def test_missing_run_as_non_root_is_a_gap(self) -> None:
        params = {**RESTRICTED, "run_as_non_root": None}
        resource = self._deployment([container("c", **params)])
        workloads, _ = mod.workload_findings([resource])
        self.assertTrue(any("runAsNonRoot" in g for g in workloads[0]["gaps"]))

    def test_run_as_user_zero_is_a_gap_even_with_pod_run_as_non_root(self) -> None:
        # #125 T-012: restricted rejects UID 0; the container value overrides the pod value.
        root = container("c", **RESTRICTED)
        root["securityContext"]["runAsUser"] = 0
        resource = self._deployment([root], pod_extra={"securityContext": {"runAsNonRoot": True}})
        workloads, _ = mod.workload_findings([resource])
        self.assertIn("container c: runAsUser is 0", workloads[0]["gaps"])
        pod_root = self._deployment([container("c", **RESTRICTED)],
                                    pod_extra={"securityContext": {"runAsUser": 0}})
        workloads, _ = mod.workload_findings([pod_root])
        self.assertIn("container c: runAsUser is 0", workloads[0]["gaps"])
        override = container("c", **RESTRICTED)
        override["securityContext"]["runAsUser"] = 1000
        overridden = self._deployment([override], pod_extra={"securityContext": {"runAsUser": 0}})
        workloads, _ = mod.workload_findings([overridden])
        self.assertEqual(workloads[0]["gaps"], [])

    def test_t012_workloads_are_not_baselined(self) -> None:
        # #125 T-012: fixed workloads stay out of the ratchet, so any new gap on them fails the gate.
        for key in (("Deployment", "orchestration", "airflow-webserver"), ("Deployment", "analytics", "superset")):
            self.assertNotIn(key, mod.RUNTIME_BASELINE)

    def test_pod_level_seccomp_satisfies_container(self) -> None:
        params = {k: v for k, v in RESTRICTED.items() if k != "seccomp"}
        resource = self._deployment([container("c", **params)],
                                     pod_extra={"securityContext": {"seccompProfile": {"type": "RuntimeDefault"}}})
        workloads, _ = mod.workload_findings([resource])
        self.assertEqual(workloads[0]["gaps"], [])

    def test_host_network_is_flagged(self) -> None:
        resource = self._deployment([container("c", **RESTRICTED)], pod_extra={"hostNetwork": True})
        workloads, _ = mod.workload_findings([resource])
        self.assertIn("hostNetwork:true", workloads[0]["gaps"])

    def test_host_path_volume_is_flagged(self) -> None:
        resource = self._deployment([container("c", **RESTRICTED)],
                                     pod_extra={"volumes": [{"name": "v", "hostPath": {"path": "/etc"}}]})
        workloads, _ = mod.workload_findings([resource])
        self.assertTrue(any("hostPath" in g for g in workloads[0]["gaps"]))

    def test_operator_managed_kind_goes_to_manual_review_not_gaps(self) -> None:
        resource = {"kind": "Kafka", "_chart": "t", "metadata": {"name": "k", "namespace": "streaming"}}
        workloads, review = mod.workload_findings([resource])
        self.assertEqual(workloads, [])
        self.assertEqual(review[0]["kind"], "Kafka")

    def test_cronjob_pod_spec_is_reached(self) -> None:
        resource = {"kind": "CronJob", "_chart": "t", "metadata": {"name": "cj", "namespace": "app"},
                    "spec": {"jobTemplate": {"spec": {"template": {"spec": {
                        "containers": [container("c", **RESTRICTED)]}}}}}}
        workloads, _ = mod.workload_findings([resource])
        self.assertEqual(workloads[0]["gaps"], [])


class ExposureInventoryTests(unittest.TestCase):
    def test_cluster_ip_service_is_not_reported(self) -> None:
        svc = {"kind": "Service", "_chart": "t", "metadata": {"name": "s", "namespace": "app"},
               "spec": {"type": "ClusterIP"}}
        self.assertEqual(mod.exposure_inventory([svc]), [])

    def test_nodeport_and_loadbalancer_are_reported(self) -> None:
        for svc_type in ("NodePort", "LoadBalancer"):
            svc = {"kind": "Service", "_chart": "t", "metadata": {"name": "s", "namespace": "app"},
                   "spec": {"type": svc_type}}
            result = mod.exposure_inventory([svc])
            self.assertEqual(result[0]["serviceType"], svc_type)

    def test_apisix_route_hosts_are_collected(self) -> None:
        route = {"kind": "ApisixRoute", "_chart": "t", "metadata": {"name": "r", "namespace": "app"},
                 "spec": {"http": [{"match": {"hosts": ["a.example.test"]}}]}}
        result = mod.exposure_inventory([route])
        self.assertEqual(result[0]["hosts"], ["a.example.test"])


class EgressCandidateTests(unittest.TestCase):
    def test_internal_and_short_hosts_are_excluded(self) -> None:
        manifest = ("discovery.uri=http://trino:8080\n"
                    "endpoint: http://openfga.iam.svc.cluster.local:8080\n"
                    "host: https://sso.local.beluga.internal\n")
        self.assertEqual(mod.egress_candidates(manifest), [])

    def test_real_external_host_is_reported(self) -> None:
        manifest = "jar: https://repo1.maven.org/maven2/some.jar\n"
        self.assertEqual(mod.egress_candidates(manifest), ["repo1.maven.org"])

    def test_trailing_ellipsis_truncation_does_not_leak_a_fake_host(self) -> None:
        manifest = "comment: https://sso...를 참고\n"
        self.assertEqual(mod.egress_candidates(manifest), [])

    def test_ipv4_literal_is_excluded(self) -> None:
        manifest = "addr: http://192.168.77.200:9080\n"
        self.assertEqual(mod.egress_candidates(manifest), [])


class StrictGateTests(unittest.TestCase):
    NAMESPACE_ONLY = """
apiVersion: v1
kind: Namespace
metadata: {name: bare}
"""
    COMPLIANT = NAMESPACE_ONLY + """
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: deny-all, namespace: bare}
spec:
  podSelector: {}
  policyTypes: [Ingress, Egress]
"""

    # Profile renders also run the namespace-level gates (LimitRange, Pod Security labels), which a
    # one-namespace synthetic fixture cannot satisfy; tests that are not about them stub them out.
    @staticmethod
    def _namespace_gates_clean():
        stack = contextlib.ExitStack()
        for name in ("limitrange_errors", "psa_label_errors"):
            stack.enter_context(mock.patch.object(mod, name, return_value=[]))
        # Their built-in self-tests call the real gates, so they are stubbed with them.
        for name in ("operator_storage_self_test", "psa_self_test"):
            stack.enter_context(mock.patch.object(mod, name))
        return stack

    def _run(self, manifest, argv, profile_manifest=None):
        out, err = io.StringIO(), io.StringIO()
        def render(chart, extra_args=()):
            return profile_manifest if extra_args and profile_manifest is not None else manifest
        with mock.patch.object(mod, "render", side_effect=render), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return mod.main(argv)

    def test_unbaselined_gap_exits_nonzero_by_default(self) -> None:
        self.assertNotEqual(self._run(self.NAMESPACE_ONLY, []), 0)

    def test_gap_exits_nonzero_with_strict(self) -> None:
        self.assertNotEqual(self._run(self.NAMESPACE_ONLY, ["--strict"]), 0)

    def test_no_gap_exits_zero_with_strict(self) -> None:
        # The synthetic fixture is not the repository render, so repo baselines would read as stale.
        with mock.patch.object(mod, "gate_errors", return_value=[]), \
                mock.patch.object(mod, "connect_storage_self_test"), \
                mock.patch.object(mod, "connect_storage_errors", return_value=[]), \
                self._namespace_gates_clean():
            self.assertEqual(self._run(self.COMPLIANT, ["--strict"]), 0)

    def test_profile_render_runs_pod_security_gates(self) -> None:
        for gate in ("psa_label_errors", "pss_baseline_errors"):
            with self.subTest(gate=gate), \
                    mock.patch.object(mod, "gate_errors", return_value=[]), \
                    mock.patch.object(mod, "connect_storage_self_test"), \
                    mock.patch.object(mod, "connect_storage_errors", return_value=[]), \
                    self._namespace_gates_clean(), \
                    mock.patch.object(mod, gate, return_value=["synthetic"]):
                self.assertNotEqual(self._run(self.COMPLIANT, []), 0)

    def test_nondefault_profile_storage_gap_fails_even_with_clean_default(self) -> None:
        job = """
apiVersion: batch/v1
kind: Job
metadata: {name: unbounded, namespace: bare}
spec:
  template:
    spec:
      containers: [{name: writer}]
      volumes: [{name: tmp, emptyDir: {}}]
"""
        with mock.patch.object(mod, "gate_errors", return_value=[]), \
                mock.patch.object(mod, "connect_storage_self_test"), \
                mock.patch.object(mod, "connect_storage_errors", return_value=[]), \
                self._namespace_gates_clean():
            self.assertNotEqual(self._run(self.COMPLIANT, [], profile_manifest=job), 0)

    def test_workload_gap_counts_under_strict(self) -> None:
        deployment = self.COMPLIANT + """
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: d, namespace: bare}
spec:
  template:
    spec:
      containers:
        - name: c
"""
        self.assertNotEqual(self._run(deployment, []), 0)
        self.assertNotEqual(self._run(deployment, ["--strict"]), 0)


def chart_namespaces(**overrides):
    """Every chart-declared Namespace with the planned audit/warn labels (T-010 phase 1)."""
    owned = {**mod.OWNED_NAMESPACES, "beluga-platform": mod.OWNED_NAMESPACES["beluga-platform"] | {"cert-manager"}}
    result = []
    for chart, namespaces in owned.items():
        for ns in sorted(namespaces):
            labels = {"pod-security.kubernetes.io/audit": "restricted",
                      "pod-security.kubernetes.io/warn": mod.PSA_AUDIT_WARN[ns]}
            labels.update(overrides.get(ns, {}))
            result.append({"_chart": chart, "kind": "Namespace",
                           "metadata": {"name": ns, "labels": {k: v for k, v in labels.items() if v is not None}}})
    return result


class PodSecurityNamespaceLabelTests(unittest.TestCase):
    def test_planned_audit_and_warn_labels_pass(self) -> None:
        self.assertEqual(mod.psa_label_errors(chart_namespaces()), [])

    def test_levels_follow_the_documented_plan(self) -> None:
        # storage (D-FSYNC-4 root init) and streaming (operator-rendered pods) warn at baseline.
        baseline = {ns for ns, level in mod.PSA_AUDIT_WARN.items() if level == "baseline"}
        self.assertEqual(baseline, {"storage", "streaming"})
        self.assertTrue(set(mod.PSA_AUDIT_WARN.values()) <= set(mod.PSA_LEVELS))
        self.assertNotIn("kube-system", mod.PSA_AUDIT_WARN)
        self.assertNotIn("metallb-system", mod.PSA_AUDIT_WARN)

    def test_enforce_label_is_rejected_in_phase_one(self) -> None:
        for level in ("privileged", "baseline", "restricted"):
            errors = mod.psa_label_errors(chart_namespaces(iam={"pod-security.kubernetes.io/enforce": level}))
            self.assertEqual(len(errors), 1, level)
            self.assertIn("beluga-platform/iam", errors[0])

    def test_missing_or_weaker_label_is_rejected(self) -> None:
        cases = {
            "missing warn": {"pod-security.kubernetes.io/warn": None},
            "missing audit": {"pod-security.kubernetes.io/audit": None},
            "weaker audit": {"pod-security.kubernetes.io/audit": "baseline"},
            "weaker warn": {"pod-security.kubernetes.io/warn": "privileged"},
            "version pin": {"pod-security.kubernetes.io/warn-version": "v1.36"},
        }
        for name, override in cases.items():
            with self.subTest(name):
                self.assertTrue(mod.psa_label_errors(chart_namespaces(lakehouse=override)))

    def test_new_chart_namespace_needs_a_level(self) -> None:
        resources = chart_namespaces() + [{"_chart": "beluga-data", "kind": "Namespace",
                                           "metadata": {"name": "new-ns"}}]
        errors = mod.psa_label_errors(resources)
        self.assertEqual(len(errors), 1)
        self.assertIn("new-ns", errors[0])

    def test_undeclared_owned_namespace_is_rejected(self) -> None:
        resources = [r for r in chart_namespaces() if r["metadata"]["name"] != "analytics"]
        errors = mod.psa_label_errors(resources)
        self.assertEqual(len(errors), 1)
        self.assertIn("beluga-data/analytics", errors[0])

    def test_cert_manager_label_is_checked_only_when_declared(self) -> None:
        without = [r for r in chart_namespaces() if r["metadata"]["name"] != "cert-manager"]
        self.assertEqual(mod.psa_label_errors(without), [])


class PodSecurityBaselineTests(unittest.TestCase):
    def deployment(self, pod, annotations=None):
        return {"kind": "Deployment", "metadata": {"name": "d", "namespace": "ns"},
                "spec": {"template": {"metadata": {"annotations": annotations or {}}, "spec": pod}}}

    def test_restricted_pod_has_no_baseline_violation(self) -> None:
        pod = {"securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"},
                                   "sysctls": [{"name": "net.ipv4.ip_unprivileged_port_start", "value": "0"}]},
               "containers": [container("c", **RESTRICTED)]}
        self.assertEqual(mod.pss_baseline_errors([self.deployment(pod)]), [])

    def test_root_without_capabilities_is_baseline_compliant(self) -> None:
        # The D-FSYNC-4 sync-data-dir shape: restricted gap, but allowed by baseline.
        pod = {"initContainers": [{"name": "sync", "securityContext": {"runAsUser": 0,
                                                                        "capabilities": {"drop": ["ALL"]}}}],
               "containers": [{"name": "c"}]}
        self.assertEqual(mod.pss_baseline_errors([self.deployment(pod)]), [])

    def test_each_baseline_violation_is_reported(self) -> None:
        cases = {
            "hostNetwork": ({"hostNetwork": True, "containers": [{"name": "c"}]}, None),
            "hostPID": ({"hostPID": True, "containers": [{"name": "c"}]}, None),
            "hostPath": ({"volumes": [{"name": "h", "hostPath": {"path": "/var"}}], "containers": [{"name": "c"}]}, None),
            "privileged init": ({"initContainers": [container("i", privileged=True)], "containers": [{"name": "c"}]}, None),
            "SYS_ADMIN": ({"containers": [container("c", add=["SYS_ADMIN"])]}, None),
            "NET_RAW": ({"containers": [container("c", add=["NET_RAW"])]}, None),
            "hostPort": ({"containers": [{"name": "c", "ports": [{"containerPort": 8080, "hostPort": 8080}]}]}, None),
            "unsafe sysctl": ({"securityContext": {"sysctls": [{"name": "vm.max_map_count", "value": "262144"}]},
                               "containers": [{"name": "c"}]}, None),
            "seccomp Unconfined": ({"containers": [container("c", seccomp="Unconfined")]}, None),
            "appArmor field": ({"securityContext": {"appArmorProfile": {"type": "Unconfined"}},
                                "containers": [{"name": "c"}]}, None),
            "appArmor annotation": ({"containers": [{"name": "c"}]},
                                    {"container.apparmor.security.beta.kubernetes.io/c": "unconfined"}),
            "procMount": ({"containers": [{"name": "c", "securityContext": {"procMount": "Unmasked"}}]}, None),
            "SELinux user": ({"containers": [{"name": "c", "securityContext": {"seLinuxOptions": {"user": "x"}}}]}, None),
        }
        for name, (pod, annotations) in cases.items():
            with self.subTest(name):
                self.assertTrue(mod.pss_baseline_errors([self.deployment(pod, annotations)]))

    def test_allowed_capabilities_and_apparmor_values_pass(self) -> None:
        pod = {"containers": [container("c", add=["NET_BIND_SERVICE", "CHOWN"])]}
        annotations = {"container.apparmor.security.beta.kubernetes.io/c": "runtime/default"}
        self.assertEqual(mod.pss_baseline_errors([self.deployment(pod, annotations)]), [])

    def test_cronjob_and_flink_pod_templates_are_reached(self) -> None:
        cronjob = {"kind": "CronJob", "metadata": {"name": "cj", "namespace": "ns"},
                   "spec": {"jobTemplate": {"spec": {"template": {"spec": {"hostIPC": True,
                                                                            "containers": [{"name": "c"}]}}}}}}
        self.assertTrue(mod.pss_baseline_errors([cronjob]))
        for role in ("podTemplate", "jobManager", "taskManager"):
            template = {"spec": {"containers": [container("flink-main-container", privileged=True)]}}
            spec = {"podTemplate": template} if role == "podTemplate" else {role: {"podTemplate": template}}
            flink = {"kind": "FlinkDeployment", "metadata": {"name": "f", "namespace": "streaming"}, "spec": spec}
            with self.subTest(role):
                self.assertTrue(mod.pss_baseline_errors([flink]))

    def test_baseline_violation_fails_the_default_gate(self) -> None:
        report = {"namespaces": [], "summary": {"namespacesWithoutDefaultDenyBothList": []},
                  "workloadsWithGaps": [], "exposures": []}
        pod = {"hostNetwork": True, "containers": [{"name": "c"}]}
        with mock.patch.object(mod, "PSA_BASELINE", frozenset()), \
                mock.patch.object(mod, "RUNTIME_BASELINE", {}), \
                mock.patch.object(mod, "SERVICE_BASELINE", set()), \
                mock.patch.object(mod, "EXTRA_DEFAULT_DENY_BASELINE", set()), \
                mock.patch.object(mod, "limitrange_errors", return_value=[]), \
                mock.patch.object(mod, "psa_label_errors", return_value=[]), \
                mock.patch.object(mod, "connect_storage_errors", return_value=[]):
            errors = mod.gate_errors(report, set(), [self.deployment(pod)])
        self.assertEqual(len(errors), 1)
        self.assertIn("violates Pod Security baseline: hostNetwork:true", errors[0])


class DocumentsTests(unittest.TestCase):
    def test_list_kind_is_expanded(self) -> None:
        manifest = """
apiVersion: v1
kind: List
items:
  - apiVersion: v1
    kind: Namespace
    metadata: {name: a}
  - apiVersion: v1
    kind: Namespace
    metadata: {name: b}
"""
        docs = mod.documents(manifest, "t")
        self.assertEqual([d["metadata"]["name"] for d in docs], ["a", "b"])

    def test_non_mapping_document_raises(self) -> None:
        with self.assertRaises(ValueError):
            mod.documents("- just\n- a\n- list\n", "t")


if __name__ == "__main__":
    unittest.main(verbosity=2)
