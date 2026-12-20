#!/usr/bin/env python3
"""Offline fixture tests for scripts/ops/check-live-drift.py (Issue #39). No cluster is contacted."""
import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ops/check-live-drift.py"
SPEC = importlib.util.spec_from_file_location("check_live_drift", SCRIPT)
cld = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cld)

REV = "a" * 40
IGNORE = [{"group": "apps", "kind": "StatefulSet", "jqPathExpressions": [".spec.volumeClaimTemplates[]?.status"]}]
DECLARED = {"Deployment/ns/web": {"containers": {"web": "repo/web:1.0"}, "initContainers": {}},
            "StatefulSet/ns/db": {"containers": {"db": "repo/db:2.0"}, "initContainers": {"init": "repo/init:1"}}}


AUTOMATED = {"prune": True, "selfHeal": True}


def app(name="app1", sync="Synced", rev=REV, health="Healthy", resources=None, ignore=None, sync_policy=None):
    """sync_policy None = the committed default `automated: {prune: true, selfHeal: true}`."""
    policy = {"automated": dict(AUTOMATED)} if sync_policy is None else sync_policy
    return {"metadata": {"name": name},
            "spec": {"ignoreDifferences": ignore or [], "syncPolicy": policy,
                     **({"source": {"path": "gitops/apps"}} if name == "beluga-root" else {})},
            "status": {"sync": {"status": sync, "revision": rev}, "health": {"status": health},
                       "resources": resources if resources is not None else [
                           {"kind": "Deployment", "name": "web", "namespace": "ns", "status": "Synced", "group": "apps"},
                           {"kind": "StatefulSet", "name": "db", "namespace": "ns", "status": "Synced", "group": "apps"}]}}


def workload(kind, name, images, init=()):
    """images/init: {container name: image}, or a list (auto-named c0..)."""
    if not isinstance(images, dict):
        images = {f"c{n}": i for n, i in enumerate(images)}
    pod = {"containers": [{"name": n, "image": i} for n, i in images.items()],
           "initContainers": [{"name": n, "image": i} for n, i in dict(init).items()]}
    return {"kind": kind, "metadata": {"namespace": "ns", "name": name}, "spec": {"template": {"spec": pod}}}


def workloads():
    return [workload("Deployment", "web", {"web": "repo/web:1.0"}),
            workload("StatefulSet", "db", {"db": "repo/db:2.0"}, init={"init": "repo/init:1"}),
            workload("Deployment", "operator-managed", {"op": "x/op:1"})]


def run(apps=None, wl=None, declared=None):
    return cld.evaluate(apps if apps is not None else [app()], wl if wl is not None else workloads(),
                        declared if declared is not None else DECLARED, ["app1"], REV)


def classes(report, check):
    return sorted(f["class"] for f in report["findings"] if f["check"] == check)


class EvaluateTests(unittest.TestCase):
    def test_clean_state_passes_and_operator_workload_is_skipped(self):
        r = run()
        self.assertEqual(r["summary"]["unauthorized"], 0)
        self.assertEqual(len(r["skipped"]), 1)
        self.assertIn("operator-managed", r["skipped"][0])

    def test_changed_image_tag_is_unauthorized(self):
        wl = workloads()
        wl[0]["spec"]["template"]["spec"]["containers"][0]["image"] = "repo/web:9.9"
        r = run(wl=wl)
        self.assertEqual(classes(r, "image"), ["unauthorized"])

    def test_changed_init_container_image_is_unauthorized(self):
        wl = workloads()
        wl[1]["spec"]["template"]["spec"]["initContainers"][0]["image"] = "repo/init:2"
        self.assertEqual(classes(run(wl=wl), "image"), ["unauthorized"])

    def test_out_of_sync_resource_not_ignored_is_unauthorized(self):
        a = app()
        a["status"]["resources"][0]["status"] = "OutOfSync"
        self.assertEqual(classes(run(apps=[a]), "resource"), ["unauthorized"])

    def test_out_of_sync_resource_matching_ignore_rule_is_tolerated_field_not_verified(self):
        a = app(ignore=IGNORE)
        a["status"]["resources"][1]["status"] = "OutOfSync"
        r = run(apps=[a])
        self.assertEqual(classes(r, "resource"), ["tolerated"])
        self.assertEqual(r["summary"]["expected"], 0)
        self.assertEqual(r["summary"]["unauthorized"], 0)
        self.assertIn("NOT verified", r["findings"][0]["detail"])
        self.assertIn("tolerated resource: StatefulSet/ns/db", cld.human_summary(r))

    def test_ignore_differences_scoped_to_kind(self):
        a = app(ignore=IGNORE)
        a["status"]["resources"][0]["status"] = "OutOfSync"  # Deployment, rule is StatefulSet only
        self.assertEqual(classes(run(apps=[a]), "resource"), ["unauthorized"])

    def test_wrong_revision_is_unauthorized(self):
        self.assertEqual(classes(run(apps=[app(rev="b" * 40)]), "sync"), ["unauthorized"])

    def test_app_not_synced_is_unauthorized(self):
        self.assertIn("unauthorized", classes(run(apps=[app(sync="OutOfSync")]), "sync"))

    def test_progressing_only_is_not_drift(self):
        r = run(apps=[app(health="Progressing")])
        self.assertEqual(classes(r, "health"), ["tolerated"])
        self.assertEqual(r["summary"]["unauthorized"], 0)

    def test_missing_status_key_is_tolerated(self):
        a = app()
        a["status"]["resources"].append({"kind": "Job", "name": "hook", "namespace": "ns"})
        del a["status"]["resources"][0]["status"]
        r = run(apps=[a])
        self.assertEqual(classes(r, "resource"), ["tolerated", "tolerated"])
        self.assertEqual(r["summary"]["unauthorized"], 0)

    def test_missing_app_and_workload_are_unauthorized(self):
        r = run(apps=[], wl=workloads()[1:])
        self.assertEqual(classes(r, "missing"), ["unauthorized", "unauthorized"])

    def test_emptying_containers_is_unauthorized(self):
        wl = workloads()
        wl[0]["spec"]["template"]["spec"]["containers"] = []
        r = run(wl=wl)
        self.assertEqual(classes(r, "container"), ["unauthorized"])
        self.assertEqual(r["summary"]["unauthorized"], 1)

    def test_extra_container_is_unauthorized(self):
        wl = workloads()
        wl[0]["spec"]["template"]["spec"]["containers"].append({"name": "sidecar", "image": "evil:1"})
        self.assertEqual(classes(run(wl=wl), "container"), ["unauthorized"])

    def test_duplicate_image_across_container_and_init_is_not_collapsed(self):
        decl = {"Deployment/ns/web": {"containers": {"web": "repo/x:1"}, "initContainers": {"init": "repo/x:1"}}}
        wl = [workload("Deployment", "web", {"web": "repo/x:1"})]  # init container removed
        r = run(wl=wl, declared=decl)
        self.assertEqual(classes(r, "container"), ["unauthorized"])

    def test_swapped_images_between_containers_is_unauthorized(self):
        decl = {"Deployment/ns/web": {"containers": {"a": "r/a:1", "b": "r/b:1"}, "initContainers": {}}}
        wl = [workload("Deployment", "web", {"a": "r/b:1", "b": "r/a:1"})]
        self.assertEqual(classes(run(wl=wl, declared=decl), "image"), ["unauthorized", "unauthorized"])

    def test_tracked_live_workload_absent_from_render_fails(self):
        a = app()
        a["status"]["resources"].append({"kind": "Deployment", "name": "operator-managed", "namespace": "ns", "status": "Synced", "group": "apps"})
        r = run(apps=[a])
        self.assertEqual(classes(r, "undeclared"), ["unauthorized"])
        self.assertEqual(r["skipped"], [])

    def test_empty_resources_on_synced_app_is_noted(self):
        r = run(apps=[app(resources=[])], declared={}, wl=[])
        self.assertEqual(classes(r, "resource"), ["tolerated"])
        self.assertIn("no tracked resources", r["findings"][0]["detail"])
        self.assertIn("tolerated resource: Application/app1 - no tracked resources", cld.human_summary(r))

    def test_report_names_expected_revision_source(self):
        r = cld.evaluate([app()], workloads(), DECLARED, ["app1"], REV, "origin/main (test)")
        self.assertEqual(r["expected_revision_source"], "origin/main (test)")
        self.assertIn("source: origin/main (test)", cld.human_summary(r))
        self.assertIn("NOT CHECKED", cld.human_summary(r))

    def test_report_is_deterministic(self):
        a = app()
        a["status"]["resources"][0]["status"] = "OutOfSync"
        self.assertEqual(json.dumps(run(apps=[a]), sort_keys=True), json.dumps(run(apps=[copy.deepcopy(a)]), sort_keys=True))


COMMITTED = {"app1": {"kind": "Application", "metadata": {"name": "app1"},
                      "spec": {"syncPolicy": {"automated": dict(AUTOMATED)}}}}


def srun(live_policy, committed=None):
    return cld.evaluate([app(sync_policy=live_policy)], workloads(), DECLARED, ["app1"], REV,
                        committed=COMMITTED if committed is None else committed)


def sfind(report):
    return [(f["class"], f["subject"], f["detail"]) for f in report["findings"] if f["check"] == "syncpolicy"]


class SyncPolicyTests(unittest.TestCase):
    def test_all_true_is_no_finding(self):
        r = srun({"automated": {"prune": True, "selfHeal": True}, "syncOptions": ["ServerSideApply=true"]})
        self.assertEqual(sfind(r), [])
        self.assertEqual(r["summary"]["unauthorized"], 0)

    def test_self_heal_false_is_unauthorized(self):
        r = srun({"automated": {"prune": True, "selfHeal": False}})
        self.assertEqual([(c, s) for c, s, _ in sfind(r)], [("unauthorized", "Application/app1")])
        self.assertIn("live automated.selfHeal is False, Git declares true", sfind(r)[0][2])
        self.assertIn("break-glass", sfind(r)[0][2])
        self.assertIn("UNAUTHORIZED syncpolicy: Application/app1", cld.human_summary(r))

    def test_prune_false_is_unauthorized(self):
        r = srun({"automated": {"prune": False, "selfHeal": True}})
        self.assertEqual(len(sfind(r)), 1)
        self.assertIn("live automated.prune is False", sfind(r)[0][2])

    def test_flag_absent_is_unauthorized(self):
        r = srun({"automated": {"prune": True}})
        self.assertIn("live automated.selfHeal is absent", sfind(r)[0][2])

    def test_automated_missing_is_unauthorized(self):
        for policy in ({}, {"automated": None}, {"syncOptions": ["CreateNamespace=true"]}):
            with self.subTest(policy=policy):
                r = srun(policy)
                self.assertEqual(len(sfind(r)), 1)
                self.assertEqual(sfind(r)[0][0], "unauthorized")
                self.assertIn("live syncPolicy.automated is absent, Git declares prune/selfHeal true", sfind(r)[0][2])
        a = app()
        del a["spec"]["syncPolicy"]
        r = cld.evaluate([a], workloads(), DECLARED, ["app1"], REV, committed=COMMITTED)
        self.assertEqual(len(sfind(r)), 1)

    def test_automated_enabled_false_is_unauthorized(self):
        r = srun({"automated": {"prune": True, "selfHeal": True, "enabled": False}})
        self.assertEqual(len(sfind(r)), 1)
        self.assertIn("automated.enabled is False", sfind(r)[0][2])

    def test_no_committed_sync_policy_emits_nothing(self):
        for committed in ({}, {"app1": {"kind": "Application", "metadata": {"name": "app1"}, "spec": {}}},
                          {"app1": {"kind": "Application", "metadata": {"name": "app1"},
                                    "spec": {"syncPolicy": {"automated": {}}}}}):
            with self.subTest(committed=committed):
                self.assertEqual(sfind(srun({}, committed=committed)), [])

    def test_git_false_live_false_is_no_finding(self):
        committed = {"app1": {"kind": "Application", "metadata": {"name": "app1"},
                              "spec": {"syncPolicy": {"automated": {"prune": False, "selfHeal": True}}}}}
        self.assertEqual(sfind(srun({"automated": {"prune": False, "selfHeal": True}}, committed=committed)), [])

    def test_malformed_sync_policy_raises_input_error(self):
        for policy in ("none", {"automated": "yes"}):
            with self.subTest(policy=policy), self.assertRaises(cld.InputError):
                srun(policy)
        bad = {"app1": {"kind": "Application", "metadata": {"name": "app1"}, "spec": {"syncPolicy": {"automated": []}}}}
        with self.assertRaises(cld.InputError):
            srun({"automated": dict(AUTOMATED)}, committed=bad)

    def test_unreadable_committed_applications_is_input_error(self):
        with tempfile.TemporaryDirectory() as d:
            apps_dir = Path(d) / "gitops" / "apps"
            apps_dir.mkdir(parents=True)
            (apps_dir / "x.yaml").write_text("kind: Application\nmetadata: {}\n")
            with mock.patch.object(cld, "REPO_ROOT", Path(d)), self.assertRaises(cld.InputError):
                cld.committed_applications()
            (apps_dir / "x.yaml").write_text("kind: Application\nmetadata: [\n")
            with mock.patch.object(cld, "REPO_ROOT", Path(d)), self.assertRaises(cld.InputError):
                cld.committed_applications()

    def test_committed_apps_declare_automated_true(self):
        committed = {cld.meta_of(d, "x")[0]: d for d in cld.committed_applications()}
        self.assertEqual(sorted(committed), sorted(cld.declared_app_names()))
        for name, doc in committed.items():
            with self.subTest(name=name):
                live = app(name=name, sync_policy={"automated": {"prune": True, "selfHeal": False}})
                self.assertEqual(len(cld.syncpolicy_findings(name, live, doc)), 1)

    def test_default_committed_is_read_from_gitops_apps(self):
        names = cld.declared_app_names()
        apps = [app(name=n, resources=[]) for n in names]
        apps[0]["spec"]["syncPolicy"] = {}
        r = cld.evaluate(apps, [], {}, names, REV)
        self.assertEqual([s for _, s, _ in sfind(r)], [f"Application/{names[0]}"])


GROUPS = {"Service": "v1", "NetworkPolicy": "networking.k8s.io/v1", "Role": "rbac.authorization.k8s.io/v1",
          "RoleBinding": "rbac.authorization.k8s.io/v1"}
URL = "https://example.invalid/locked.yaml"


def obj(kind, name, ns="ns", owners=None, api_version=None):
    meta = {"name": name, "namespace": ns}
    if owners is not None:
        meta["ownerReferences"] = owners
    return {"apiVersion": api_version or GROUPS[kind], "kind": kind, "metadata": meta}


def tracked_app(extra=(), name="app1"):
    """app() plus Argo-tracked Service/NetworkPolicy/RoleBinding and a Kafka CR in namespace ns."""
    a = app(name=name)
    a["status"]["resources"] += [
        {"kind": "Service", "name": "web", "namespace": "ns", "status": "Synced"},
        {"kind": "NetworkPolicy", "name": "web", "namespace": "ns", "status": "Synced", "group": "networking.k8s.io"},
        {"kind": "RoleBinding", "name": "web", "namespace": "ns", "status": "Synced", "group": "rbac.authorization.k8s.io"},
        {"kind": "Kafka", "name": "k", "namespace": "ns", "status": "Synced", "group": "kafka.strimzi.io"},
        *extra]
    return a


def urun(objects, baseline=(), apps=None):
    return cld.evaluate(apps or [tracked_app()], workloads(), DECLARED, ["app1"], REV,
                        objects=objects, baseline=[{"kind": k, "namespace": n, "name": m, "source": URL}
                                                    for k, n, m in baseline])


def ufind(report, check="untracked"):
    return [(f["class"], f["subject"]) for f in report["findings"] if f["check"] == check]


class UntrackedTests(unittest.TestCase):
    def test_tracked_objects_not_reported(self):
        r = urun([obj("Service", "web"), obj("NetworkPolicy", "web"), obj("RoleBinding", "web")])
        self.assertEqual(ufind(r), [])
        self.assertTrue(r["untracked_checked"])
        self.assertEqual(r["untracked"], {"scope_namespaces": ["ns"], "objects_checked": 3})
        self.assertEqual(r["summary"]["unauthorized"], 0)

    def test_controller_owned_is_expected(self):
        r = urun([obj("Service", "db-rw", owners=[{"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster",
                                                   "name": "pg", "controller": True}])])
        self.assertEqual(ufind(r), [("expected", "Service/ns/db-rw")])
        self.assertIn("controller Cluster/pg; owner existence not verified", r["findings"][0]["detail"])
        self.assertEqual(r["summary"]["expected"], 1)

    def test_non_controller_owner_untracked_is_unauthorized(self):
        r = urun([obj("Role", "x", owners=[{"apiVersion": "v1", "kind": "ConfigMap", "name": "cm"}])])
        self.assertEqual(ufind(r), [("unauthorized", "Role/ns/x")])

    def test_non_controller_owner_that_is_argo_tracked_is_expected(self):
        # Strimzi sets controller: false on objects it generates from the (Argo-tracked) Kafka CR
        owner = {"apiVersion": "kafka.strimzi.io/v1beta2", "kind": "Kafka", "name": "k", "controller": False}
        r = urun([obj("RoleBinding", "k-role", owners=[owner])])
        self.assertEqual(ufind(r), [("expected", "RoleBinding/ns/k-role")])
        self.assertIn("Argo-tracked owner Kafka/k", r["findings"][0]["detail"])

    def test_tracked_owner_requires_matching_group(self):
        owner = {"apiVersion": "evil.example/v1", "kind": "Kafka", "name": "k", "controller": False}
        self.assertEqual(ufind(urun([obj("RoleBinding", "k-role", owners=[owner])])), [("unauthorized", "RoleBinding/ns/k-role")])

    def test_baseline_match_is_tolerated(self):
        r = urun([obj("Service", "argocd-server")], baseline=[("Service", "ns", "argocd-server")])
        self.assertEqual(ufind(r), [("tolerated", "Service/ns/argocd-server")])
        self.assertIn(f"installed outside GitOps by {URL}; content NOT checked", r["findings"][0]["detail"])
        self.assertEqual(ufind(r, "baseline"), [])

    def test_baseline_is_exact_kind_and_name(self):
        r = urun([obj("RoleBinding", "argocd-server"), obj("Service", "argocd-server-x")],
                 baseline=[("Role", "ns", "argocd-server"), ("Service", "ns", "argocd-server")])
        self.assertEqual(sorted(ufind(r)), [("unauthorized", "RoleBinding/ns/argocd-server"),
                                            ("unauthorized", "Service/ns/argocd-server-x")])

    def test_unknown_untracked_objects_are_unauthorized(self):
        r = urun([obj("Service", "backdoor"), obj("NetworkPolicy", "allow-all"), obj("RoleBinding", "admin")])
        self.assertEqual(sorted(ufind(r)), [("unauthorized", "NetworkPolicy/ns/allow-all"),
                                            ("unauthorized", "RoleBinding/ns/admin"),
                                            ("unauthorized", "Service/ns/backdoor")])
        self.assertEqual(r["summary"]["unauthorized"], 3)
        self.assertIn("UNAUTHORIZED untracked: Service/ns/backdoor", cld.human_summary(r))

    def test_out_of_scope_namespace_ignored(self):
        r = urun([obj("Service", "kube-dns", ns="kube-system"), obj("RoleBinding", "x", ns="metallb-system")])
        self.assertEqual(ufind(r), [])
        self.assertEqual(r["untracked"]["objects_checked"], 0)

    def test_scope_comes_from_tracked_resources(self):
        a = tracked_app([{"kind": "ConfigMap", "name": "c", "namespace": "other", "status": "Synced"},
                         {"kind": "ClusterRole", "name": "cr", "status": "Synced", "group": "rbac.authorization.k8s.io"}])
        r = urun([obj("Service", "s", ns="other")], apps=[a])
        self.assertEqual(r["untracked"]["scope_namespaces"], ["ns", "other"])
        self.assertEqual(ufind(r), [("unauthorized", "Service/other/s")])

    def test_group_mismatch_is_not_tracked(self):
        a = tracked_app([{"kind": "Service", "name": "kn", "namespace": "ns", "status": "Synced", "group": "serving.knative.dev"}])
        r = urun([obj("Service", "kn")], apps=[a])
        self.assertEqual(ufind(r), [("unauthorized", "Service/ns/kn")])

    def test_other_kinds_and_groups_are_not_listed(self):
        r = urun([obj("Service", "kn", api_version="serving.knative.dev/v1"), obj("Service", "cm", api_version="v1") | {"kind": "ConfigMap"}])
        self.assertEqual(ufind(r), [])

    def test_stale_baseline_entry_is_tolerated_finding(self):
        r = urun([obj("Service", "web")], baseline=[("Service", "ns", "gone"), ("Role", "elsewhere", "r")])
        self.assertEqual(ufind(r, "baseline"), [("tolerated", "Role/elsewhere/r"), ("tolerated", "Service/ns/gone")])
        self.assertEqual(r["summary"]["unauthorized"], 0)
        self.assertIn("stale baseline: Service/ns/gone", cld.human_summary(r))

    def test_baseline_entry_for_tracked_object_is_stale(self):
        r = urun([obj("Service", "web")], baseline=[("Service", "ns", "web")])
        self.assertEqual(ufind(r), [])
        self.assertEqual(ufind(r, "baseline"), [("tolerated", "Service/ns/web")])

    def test_scope_ignores_applications_that_are_not_expected(self):
        r = cld.evaluate([app(), tracked_app(name="stray")], workloads(), DECLARED, ["app1"], REV,
                         objects=[obj("Service", "web")], baseline=[])
        self.assertEqual(ufind(r), [("unauthorized", "Service/ns/web")])

    def test_objects_not_supplied_is_reported_not_passed(self):
        r = cld.evaluate([tracked_app()], workloads(), DECLARED, ["app1"], REV)
        self.assertFalse(r["untracked_checked"])
        self.assertEqual(ufind(r), [])
        self.assertIn("untracked-object check NOT PERFORMED", cld.human_summary(r))

    def test_untracked_report_is_deterministic(self):
        objs = [obj("Service", "b"), obj("Service", "a"), obj("RoleBinding", "a")]
        one = urun(objs, baseline=[("Role", "ns", "z")])
        two = urun(list(reversed(copy.deepcopy(objs))), baseline=[("Role", "ns", "z")])
        self.assertEqual(json.dumps(one, sort_keys=True), json.dumps(two, sort_keys=True))

    def test_malformed_objects_raise_input_error(self):
        for bad in ({"apiVersion": "v1", "kind": "Service", "metadata": None},
                    {"apiVersion": "v1", "kind": "Service", "metadata": {"namespace": "ns"}},
                    {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "x"}},
                    {"kind": "Service", "metadata": {"name": "x", "namespace": "ns"}},
                    {"apiVersion": "v1", "metadata": {"name": "x", "namespace": "ns"}},
                    obj("Service", "x", owners="Cluster/pg"),
                    obj("Service", "x", owners=["Cluster/pg"]),
                    obj("Service", "x", owners=[{"kind": "Cluster", "name": "pg"}])):
            with self.subTest(bad=bad), self.assertRaises(cld.InputError):
                urun([bad])


class BaselineTests(unittest.TestCase):
    def load(self, entries, urls=frozenset({URL})):
        import yaml

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.yaml"
            p.write_text(yaml.safe_dump({"entries": entries}))
            return cld.load_baseline(p, set(urls))

    def test_valid_entry_loads(self):
        e = {"kind": "Service", "namespace": "argocd", "name": "argocd-server", "source": URL}
        self.assertEqual(self.load([e]), [e])

    def test_invalid_baselines_raise(self):
        ok = {"kind": "Service", "namespace": "argocd", "name": "argocd-server", "source": URL}
        cases = {"bad kind": [{**ok, "kind": "ClusterRole"}],
                 "duplicate": [ok, dict(ok)],
                 "unknown source": [{**ok, "source": "https://example.invalid/other.yaml"}],
                 "missing field": [{k: v for k, v in ok.items() if k != "source"}],
                 "extra field": [{**ok, "note": "x"}],
                 "empty name": [{**ok, "name": ""}],
                 "non-string": [{**ok, "namespace": 3}],
                 "glob": [{**ok, "name": "argocd-*"}],
                 "entry not object": ["Service/argocd/argocd-server"],
                 "entries not list": {"kind": "Service"}}
        for label, entries in cases.items():
            with self.subTest(label), self.assertRaises(cld.InputError):
                self.load(entries)

    def test_committed_baseline_loads_with_locked_sources(self):
        entries = cld.load_baseline()
        self.assertTrue(entries)
        urls = cld.locked_artifact_urls()
        self.assertTrue(all(e["source"] in urls for e in entries))
        self.assertTrue({e["kind"] for e in entries} <= {"Service", "NetworkPolicy", "Role", "RoleBinding"})


class RealChartsTests(unittest.TestCase):
    def test_declared_charts_render_and_clean_synthetic_cluster_passes(self):
        declared = cld.declared_from_charts()
        self.assertTrue(declared)
        names = cld.declared_app_names()
        self.assertIn("beluga-platform", names)
        wl = []
        for key, images in declared.items():
            kind, ns, name = key.split("/")
            w = workload(kind, name, {n: i for n, i in images["containers"].items()}, init=images["initContainers"])
            w["metadata"]["namespace"] = ns
            if kind == "CronJob":
                w["spec"] = {"jobTemplate": {"spec": w["spec"]}}
            wl.append(w)
        apps = [app(name=n, resources=[]) for n in names]
        self.assertEqual(cld.evaluate(apps, wl, declared, names, REV)["summary"]["unauthorized"], 0)

    def test_full_and_kakao_roots_render_profile_workloads(self):
        import yaml

        full = app(name="beluga-root", resources=[])
        full["spec"]["source"]["path"] = "gitops/profiles/full"
        kakao = yaml.safe_load((ROOT / "csp/kakao-cloud/gitops/app-of-apps-kakao.yaml").read_text())
        kakao["status"] = app(resources=[])["status"]
        for root in (full, kakao):
            with self.subTest(spec=root["spec"]):
                declared = cld.declared_from_charts([root])
                self.assertIn("Deployment/governance/openmetadata", declared)
                self.assertIn("Deployment/governance/opensearch", declared)
                self.assertIn("Deployment/analytics/trino-worker", declared)
                committed = cld.committed_data_app(cld.deployed_root([root]))
                command = cld.data_helm_command(committed)
                self.assertTrue(any(v.endswith("profile-full.yaml") for v in command))
                self.assertEqual(command[command.index("--namespace") + 1], "storage")
                if root is kakao:
                    self.assertTrue(any(v.endswith("domain-kakao.yaml") for v in command))
                wl = []
                for key, images in declared.items():
                    kind, ns, name = key.split("/")
                    w = workload(kind, name, images["containers"], init=images["initContainers"])
                    w["metadata"]["namespace"] = ns
                    if kind == "CronJob":
                        w["spec"] = {"jobTemplate": {"spec": w["spec"]}}
                    wl.append(w)
                apps = [root] + [app(name=n, resources=[]) for n in cld.declared_app_names()
                                 if n != "beluga-root"]
                with tempfile.TemporaryDirectory() as d:
                    ap, wp = Path(d) / "apps.json", Path(d) / "workloads.json"
                    ap.write_text(json.dumps({"items": apps}))
                    wp.write_text(json.dumps({"items": wl}))
                    result = subprocess.run([sys.executable, str(SCRIPT), "--apps-file", str(ap),
                                             "--workloads-file", str(wp), "--expect-revision", REV],
                                            capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["summary"]["unauthorized"], 0)

    def test_kakao_source_order_is_irrelevant(self):
        import yaml

        root = yaml.safe_load((ROOT / "csp/kakao-cloud/gitops/app-of-apps-kakao.yaml").read_text())
        original = cld.deployed_root([root])
        root["spec"]["sources"].reverse()
        self.assertEqual(cld.deployed_root([root]), original)

    def test_live_helm_fields_cannot_change_git_baseline(self):
        live = app(name="beluga-data", resources=[])
        live["spec"] = {"source": {"path": "/tmp/attacker", "helm": {
            "valueFiles": None, "parameters": [{"name": "trino.image", "value": "evil:1"}],
        }}, "destination": {"namespace": "attacker"}}
        self.assertEqual(cld.declared_from_charts([live]), cld.declared_from_charts())

    def test_unknown_root_is_drift_and_falls_back_to_default_render(self):
        root = app(name="beluga-root", resources=[])
        root["spec"]["source"]["path"] = "/tmp/attacker"
        declared = cld.declared_from_charts([root])
        self.assertEqual(declared, cld.declared_from_charts())
        report = cld.evaluate([root], [], declared, [], REV)
        self.assertEqual(classes(report, "source"), ["unauthorized"])
        detail = next(f["detail"] for f in report["findings"] if f["check"] == "source")
        self.assertEqual(detail, "unknown root source paths ['/tmp/attacker']; using default Git root render")

    def test_committed_app_rejects_chart_and_value_paths_outside_repo(self):
        original = cld.committed_data_app(cld.DEFAULT_ROOT)
        for field in ("path", "valueFiles"):
            for value in ("../../../../outside", "/tmp/outside"):
                with self.subTest(field=field, value=value):
                    fixture = copy.deepcopy(original)
                    source = fixture["spec"]["source"]
                    if field == "path":
                        source["path"] = value
                    else:
                        source["helm"]["valueFiles"] = [value]
                    with mock.patch.object(cld, "committed_data_app", return_value=fixture):
                        with self.assertRaises(cld.InputError):
                            cld.declared_from_charts()

    def test_committed_helm_rejects_parameters_and_malformed_values(self):
        for field, value in (("parameters", []), ("parameters", None),
                             ("parameters", [{"name": "trino.image", "value": "evil:1"}]),
                             ("valueFiles", None), ("valueFiles", "."), ("valueFiles", [None])):
            with self.subTest(field=field, value=value):
                fixture = cld.committed_data_app(cld.DEFAULT_ROOT)
                fixture["spec"]["source"]["helm"][field] = value
                with self.assertRaises(cld.InputError):
                    cld.data_helm_command(fixture)
        fixture["spec"]["source"]["helm"] = "."
        with self.assertRaises(cld.InputError):
            cld.data_helm_command(fixture)

    def test_helm_render_uses_null_kubeconfig(self):
        real_run = subprocess.run
        with mock.patch.object(cld.subprocess, "run", wraps=real_run) as run_mock:
            cld.declared_from_charts()
        helm_calls = [c for c in run_mock.call_args_list if c.args[0][0] == "helm"]
        self.assertTrue(helm_calls)
        for call in helm_calls:
            self.assertEqual(call.kwargs["env"]["KUBECONFIG"], os.devnull)


class MalformedShapeTests(unittest.TestCase):
    """Malformed input must raise InputError (exit 2), never a drift verdict or a bare traceback."""

    def bad(self, mutate_app=None, mutate_wl=None, declared=None):
        a, wl = app(), workloads()
        if mutate_app:
            mutate_app(a)
        if mutate_wl:
            mutate_wl(wl)
        with self.assertRaises(cld.InputError):
            run(apps=[a], wl=wl, declared=declared)

    def test_null_metadata(self):
        self.bad(lambda a: a.update(metadata=None))

    def test_string_metadata(self):
        self.bad(lambda a: a.update(metadata="x"))

    def test_sync_is_string(self):
        self.bad(lambda a: a["status"].update(sync="Synced"))

    def test_resource_entry_is_string(self):
        self.bad(lambda a: a["status"].update(resources=["Deployment/web"]))

    def test_resources_is_string(self):
        self.bad(lambda a: a["status"].update(resources="none"))

    def test_resource_health_is_string(self):
        self.bad(lambda a: a["status"]["resources"][0].update(health="Healthy"))

    def test_ignore_differences_is_string(self):
        self.bad(lambda a: a["spec"].update(ignoreDifferences="all"))

    def test_ignore_differences_entry_is_string(self):
        self.bad(lambda a: a["spec"].update(ignoreDifferences=["all"]))

    def test_status_is_list(self):
        self.bad(lambda a: a.update(status=[]))

    def test_workload_null_metadata(self):
        self.bad(mutate_wl=lambda wl: wl[0].update(metadata=None))

    def test_workload_containers_not_list(self):
        self.bad(mutate_wl=lambda wl: wl[0]["spec"]["template"]["spec"].update(containers="web"))

    def test_workload_container_entry_not_object(self):
        self.bad(mutate_wl=lambda wl: wl[0]["spec"]["template"]["spec"].update(containers=["web"]))

    def test_workload_spec_is_string(self):
        self.bad(mutate_wl=lambda wl: wl[0].update(spec="x"))

    def test_declared_file_shape(self):
        for doc in ([], {"Deployment/ns/web": ["img:1"]}, {"Deployment/ns/web": {"containers": ["x"]}}):
            with self.assertRaises(cld.InputError):
                cld.check_declared(doc)


class ExpectedRevisionTests(unittest.TestCase):
    def patched(self, outputs):
        def fake(*cmd, timeout=30):
            return outputs.get(cmd[0])
        return mock.patch.object(cld, "git_out", fake)

    def test_explicit_revision_needs_no_git(self):
        with self.patched({}):
            self.assertEqual(cld.expected_revision(REV), (REV, "--expect-revision"))

    def test_unresolvable_origin_main_is_exit_2_class_error_not_head(self):
        with self.patched({"rev-parse": None}):
            with self.assertRaises(cld.InputError) as cm:
                cld.expected_revision(None)
        self.assertIn("--expect-revision", str(cm.exception))

    def test_remote_unreachable_fails_closed(self):
        with self.patched({"rev-parse": REV, "ls-remote": None}):
            with self.assertRaises(cld.InputError):
                cld.expected_revision(None)

    def test_stale_local_origin_main_fails(self):
        with self.patched({"rev-parse": REV, "ls-remote": ("b" * 40) + "\trefs/heads/main"}):
            with self.assertRaises(cld.InputError) as cm:
                cld.expected_revision(None)
        self.assertIn("stale", str(cm.exception))

    def test_fresh_origin_main_reports_source(self):
        with self.patched({"rev-parse": REV, "ls-remote": REV + "\trefs/heads/main"}):
            sha, src = cld.expected_revision(None)
        self.assertEqual(sha, REV)
        self.assertIn("ls-remote", src)


def cli_apps():
    """Every declared Application; beluga-data carries the tracked resources (scope only counts expected apps)."""
    return [tracked_app(name=n) if n == "beluga-data" else app(name=n, resources=[]) for n in cld.declared_app_names()]


class CliTests(unittest.TestCase):
    def cli(self, *args, env=None):
        e = {**os.environ, **(env or {})}
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e)

    def files(self, d, apps, wl):
        paths = []
        for name, data in (("apps.json", {"items": apps}), ("wl.json", {"items": wl}), ("decl.json", DECLARED)):
            p = Path(d) / name
            p.write_text(json.dumps(data))
            paths.append(str(p))
        return paths

    def test_exit_codes_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            a, w, decl = self.files(d, [app()], workloads())
            base = ["--apps-file", a, "--workloads-file", w, "--declared-file", decl, "--expect-revision", REV]
            # apps declared in gitops/apps are not in this tiny fixture, so they are reported missing
            r = self.cli(*base)
            self.assertEqual(r.returncode, 1)
            self.assertIn("RESULT: FAIL", r.stderr)

    def test_missing_beluga_data_without_declared_file_is_drift(self):
        with tempfile.TemporaryDirectory() as d:
            a, w, _ = self.files(d, [], [])
            result = self.cli("--apps-file", a, "--workloads-file", w, "--expect-revision", REV)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("UNAUTHORIZED missing: Application/beluga-data", result.stderr)
            findings = json.loads(result.stdout)["findings"]
            self.assertTrue(any(f["check"] == "missing" and f["subject"] == "Application/beluga-data"
                                for f in findings))

    def test_clean_files_exit_0_and_report_is_json(self):
        with tempfile.TemporaryDirectory() as d:
            a, w, decl = self.files(d, [app(name=n, resources=[]) for n in cld.declared_app_names()], workloads())
            r = self.cli("--apps-file", a, "--workloads-file", w, "--declared-file", decl, "--expect-revision", REV)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["summary"]["unauthorized"], 0)
            self.assertIn("RESULT: PASS", r.stderr)

    def test_malformed_shapes_exit_2_not_1_and_no_traceback(self):
        names = cld.declared_app_names()
        for mutate in (lambda a: a.update(metadata=None), lambda a: a["status"].update(sync="Synced"),
                       lambda a: a["status"].update(resources=["x"])):
            apps = [app(name=n, resources=[]) for n in names]
            mutate(apps[0])
            with tempfile.TemporaryDirectory() as d:
                ap, w, decl = self.files(d, apps, workloads())
                r = self.cli("--apps-file", ap, "--workloads-file", w, "--declared-file", decl, "--expect-revision", REV)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_malformed_root_sources_exit_2(self):
        specs = [{}, {"source": {}, "sources": []}, {"source": None}, {"source": "bad"},
                 {"source": {}}, {"source": {"path": None}}, {"sources": "bad"},
                 {"sources": None}, {"sources": ["bad"]}, {"sources": [{}]},
                 {"sources": [{"path": None}]}, {"sources": [{"path": 123}]}]
        for spec in specs:
            with self.subTest(spec=spec), tempfile.TemporaryDirectory() as d:
                root = app(name="beluga-root", resources=[])
                root["spec"] = spec
                with self.assertRaises(cld.InputError):
                    cld.deployed_root([root])
                ap, w, decl = self.files(d, [root], [])
                result = self.cli("--apps-file", ap, "--workloads-file", w,
                                  "--declared-file", decl, "--expect-revision", REV)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_no_expect_revision_and_unresolvable_origin_is_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            ap, w, decl = self.files(d, [app()], workloads())
            # a throwaway git dir with no origin: REPO_ROOT-based git cannot be redirected, so use a fake `git` on PATH
            fake = Path(d) / "git"
            fake.write_text("#!/bin/sh\nexit 1\n")
            fake.chmod(0o755)
            r = self.cli("--apps-file", ap, "--workloads-file", w, "--declared-file", decl,
                         env={"PATH": f"{d}:{os.environ['PATH']}"})
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("--expect-revision", r.stderr)

    def test_unreadable_input_is_exit_2(self):
        r = self.cli("--apps-file", "/nonexistent/a.json", "--workloads-file", "/nonexistent/w.json", "--expect-revision", REV)
        self.assertEqual(r.returncode, 2)

    def test_unreachable_cluster_fails_closed(self):
        r = self.cli("--expect-revision", REV, env={"KUBECTL": "/nonexistent/kubectl"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("unreachable", r.stderr)

    def test_skip_if_unreachable_exits_0_with_message(self):
        r = self.cli("--expect-revision", REV, "--skip-if-unreachable", env={"KUBECTL": "/nonexistent/kubectl"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("SKIPPED", r.stderr)

    def fake_kubectl(self, d, stderr):
        fake = Path(d) / "kubectl"
        fake.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit 1\n")
        fake.chmod(0o755)
        return str(fake)

    def test_forbidden_is_not_skippable(self):
        msgs = ('Error from server (Forbidden): applications.argoproj.io is forbidden: User "x" cannot list resource '
                '"applications" in API group "argoproj.io" at the cluster scope',
                "error: You must be logged in to the server (Unauthorized)",
                "error: the server has asked for the client to provide credentials (get applications.argoproj.io)",
                "Unable to connect to the server: getting credentials: exec: executable aws not found")
        for msg in msgs:
            with self.subTest(msg=msg), tempfile.TemporaryDirectory() as d:
                kubectl = self.fake_kubectl(d, msg)
                for extra in ((), ("--skip-if-unreachable",)):
                    r = self.cli("--expect-revision", REV, *extra, env={"KUBECTL": kubectl})
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn("permission denied", r.stderr)
                    self.assertIn("NOT a drift verdict", r.stderr)
                    self.assertNotIn("SKIPPED", r.stderr)

    def test_connection_refused_is_skippable(self):
        with tempfile.TemporaryDirectory() as d:
            kubectl = self.fake_kubectl(d, "The connection to the server 127.0.0.1:6443 was refused - "
                                           "did you specify the right host or port?")
            r = self.cli("--expect-revision", REV, "--skip-if-unreachable", env={"KUBECTL": kubectl})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SKIPPED", r.stderr)
            r = self.cli("--expect-revision", REV, env={"KUBECTL": kubectl})
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("unreachable", r.stderr)

    def test_skip_flag_does_not_hide_unreadable_file(self):
        r = self.cli("--from-file", "/nonexistent/x.json", "--skip-if-unreachable", "--expect-revision", REV)
        self.assertEqual(r.returncode, 2)

    def test_chart_render_failures_exit_2_not_traceback(self):
        import contextlib
        import io
        for exc in ("yaml.YAMLError('bad yaml')", "subprocess.CalledProcessError(1, 'helm')", "OSError('no helm')"):
            with self.subTest(exc=exc), tempfile.TemporaryDirectory() as d:
                fake_root = Path(d) / "root"
                (fake_root / "scripts").mkdir(parents=True)
                (fake_root / "scripts" / "generate_platform_asset_inventory.py").write_text(
                    "import subprocess\nimport yaml\nCHARTS = ['x']\n"
                    f"def render_chart(chart):\n    raise {exc}\n")
                a, w, _ = self.files(d, [app()], workloads())
                err = io.StringIO()
                with mock.patch.object(cld, "REPO_ROOT", fake_root), contextlib.redirect_stderr(err):
                    rc = cld.main(["--apps-file", a, "--workloads-file", w, "--expect-revision", REV])
                self.assertEqual(rc, 2)
                self.assertIn("cannot render charts", err.getvalue())

    def test_kubectl_only_ever_gets_the_get_verb(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "argv.log"
            fake = Path(d) / "kubectl"
            fake.write_text(f"#!/bin/sh\necho \"$1 $2\" >> {log}\necho '{{\"items\": []}}'\n")
            fake.chmod(0o755)
            decl = Path(d) / "decl.json"
            decl.write_text("{}")
            r = self.cli("--declared-file", str(decl), "--expect-revision", REV, env={"KUBECTL": str(fake)})
            calls = log.read_text().splitlines()
            self.assertEqual({c.split()[0] for c in calls}, {"get"})
            self.assertIn(f"get {cld.UNTRACKED_RESOURCES}", calls)
            self.assertEqual(len(calls), 3)
            self.assertTrue(json.loads(r.stdout)["untracked_checked"])

    def from_file(self, d, objects=None):
        dump = {"applications": {"items": cli_apps()},
                "workloads": {"items": workloads()}}
        if objects is not None:
            dump["objects"] = {"items": objects}
        p = Path(d) / "dump.json"
        p.write_text(json.dumps(dump))
        decl = Path(d) / "decl.json"
        decl.write_text(json.dumps(DECLARED))
        return ["--from-file", str(p), "--declared-file", str(decl), "--expect-revision", REV]

    def test_from_file_with_objects_end_to_end(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "report.json"
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cld.main(self.from_file(d, [obj("Service", "web"), obj("Service", "backdoor")]) + ["--out", str(out)])
            self.assertEqual(rc, 1, err.getvalue())
            report = json.loads(out.read_text())
            self.assertTrue(report["untracked_checked"])
            self.assertEqual(ufind(report), [("unauthorized", "Service/ns/backdoor")])
            # every committed baseline entry is stale against this fixture: visible, not failing
            self.assertEqual(len(ufind(report, "baseline")), len(cld.load_baseline()))
            self.assertIn("UNAUTHORIZED untracked: Service/ns/backdoor", err.getvalue())
            self.assertIn("untracked-object check: 2 ", err.getvalue())

    def test_from_file_clean_objects_exit_0(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.cli(*self.from_file(d, [obj("Service", "web")]))
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_file_modes_without_objects_warn_and_report_unchecked(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.cli(*self.from_file(d))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(json.loads(r.stdout)["untracked_checked"])
            self.assertIn("untracked-object check NOT PERFORMED", r.stderr)
            a, w, decl = self.files(d, cli_apps(), workloads())
            r = self.cli("--apps-file", a, "--workloads-file", w, "--declared-file", decl, "--expect-revision", REV)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(json.loads(r.stdout)["untracked_checked"])
            self.assertIn("untracked-object check NOT PERFORMED", r.stderr)

    def test_objects_file_with_apps_file(self):
        with tempfile.TemporaryDirectory() as d:
            a, w, decl = self.files(d, cli_apps(), workloads())
            o = Path(d) / "objects.json"
            o.write_text(json.dumps({"items": [obj("RoleBinding", "admin")]}))
            r = self.cli("--apps-file", a, "--workloads-file", w, "--objects-file", str(o), "--declared-file", decl,
                         "--expect-revision", REV)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual(ufind(json.loads(r.stdout)), [("unauthorized", "RoleBinding/ns/admin")])

    def test_objects_file_without_apps_file_and_malformed_objects_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            o = Path(d) / "objects.json"
            o.write_text(json.dumps({"items": []}))
            r = self.cli("--objects-file", str(o), "--expect-revision", REV)
            self.assertEqual(r.returncode, 2, r.stderr)
            for bad in ("nope", {"items": [obj("Service", "x", owners="bad")]},
                        {"items": [{"apiVersion": "v1", "kind": "Service", "metadata": "x"}]}):
                args = self.from_file(d)
                dump = json.loads(Path(args[1]).read_text())
                dump["objects"] = bad
                Path(args[1]).write_text(json.dumps(dump))
                r = self.cli(*args)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_invalid_committed_baseline_is_exit_2(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "b.yaml"
            bad.write_text("entries:\n  - {kind: ClusterRole, namespace: x, name: y, source: z}\n")
            err = io.StringIO()
            with mock.patch.object(cld, "BASELINE_FILE", bad), contextlib.redirect_stderr(err):
                rc = cld.main(self.from_file(d, []))
            self.assertEqual(rc, 2)
            self.assertIn("baseline", err.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=1)
