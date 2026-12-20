#!/usr/bin/env python3
"""Read-only live GitOps drift check (Issue #39, criteria 2/3/5 slice).

Compares the LIVE cluster against Git and classifies every finding as
`expected` | `tolerated` | `unauthorized`:

  sync      ArgoCD Application not Synced, or synced at a revision other than the expected
            one (default: local `origin/main`, which must equal `git ls-remote origin main`;
            there is NO fallback to HEAD; pass --expect-revision to name it explicitly).
  resource  a tracked resource is OutOfSync. `tolerated` when the app's own spec.ignoreDifferences
            matches it by kind/group/name/namespace (read from the app, never hardcoded; the rule's
            FIELDS are not compared, so the cause is not verified) or when ArgoCD reports no status
            for it (sync-hook Jobs, see docs/configuration-sources.md section 2.D); otherwise
            `unauthorized`.
  image     a live Deployment/StatefulSet/DaemonSet/CronJob container or initContainer image
            differs from the image rendered from the charts (Git Application values for the selected root), compared per
            container NAME and kind; a missing or extra container is a `container` finding.
  missing   a declared Application or declared workload is absent from the cluster.
  undeclared  a workload that is live AND Argo-tracked but absent from the chart render:
            its image cannot be checked, so it fails (unauthorized) rather than being skipped.
  health    Progressing/Degraded/... is reported separately: it is NOT drift, class `tolerated`.
  untracked a live Service/NetworkPolicy/Role/RoleBinding in a namespace that holds at least one Argo-tracked
            namespaced resource (scope derived from the expected Applications' live status.resources, never hardcoded) that
            is NOT Argo-tracked (matched by group/kind/namespace/name). `expected` when it has a controller
            ownerReference or any ownerReference to an Argo-tracked owner in its namespace (generated state);
            `tolerated` when it exactly matches scripts/ops/drift-untracked-baseline.yaml (bootstrap-installed from a
            locked upstream artifact; content NOT checked); otherwise `unauthorized`.
  baseline  a baseline entry that does not tolerate any live in-scope object (stale): `tolerated`, so it stays visible.
  syncpolicy  a live-only property: an expected Application whose committed gitops/apps/*.yaml declares
            spec.syncPolicy.automated.prune/selfHeal true but whose LIVE value is not true (automated block absent,
            flag false/absent, or automated.enabled false): `unauthorized` (sync paused or policy edited out of band;
            record a break-glass exception and restore). Apps without a committed syncPolicy are not compared.

A kubectl permission/credential error (Forbidden/Unauthorized/credentials required/exec plugin) is exit 2 and is NOT skippable with --skip-if-unreachable:
missing read access is not an unreachable cluster.

Coverage: Applications (sync status/revision and automated prune/selfHeal vs Git), their tracked resources' sync status, workload images, and the PRESENCE of
Service/NetworkPolicy/Role/RoleBinding objects in GitOps-managed namespaces (untracked additions). The CONTENT of
those objects is NOT compared beyond Argo's own sync status. NOT covered: ClusterRole/ClusterRoleBinding,
ConfigMap/Secret contents, and namespaces with no Argo-tracked resource (e.g. kube-system, metallb-system,
cnpg-system, cilium-secrets, default, kube-public). Controller ownerReferences are trusted without verifying that
the owner exists: an object carrying a controller ownerReference, or any ownerReference naming an Argo-tracked owner
(e.g. a forged reference to the real owner's UID), is classed `expected`, so deliberate tampering can evade this check;
it detects accidental/unauthorized drift, not an adversarial actor. The untracked check needs the objects input: in file modes without it the report says
`untracked_checked: false` (it is NOT a pass for that check). Live workloads that are neither
rendered from the repo charts nor Argo-tracked (operators, upstream manifests, add-ons) are
listed under `skipped`: a drifted image there is NOT detected.

READ-ONLY: the only cluster call is `kubectl get ... -o json` (enforced in kubectl_get).
Exit 0 = no unauthorized drift, 1 = unauthorized drift, 2 = cluster unreachable / unreadable
or malformed input / unverifiable expected revision (fail closed, never 1; `--skip-if-unreachable` turns an unreachable CLUSTER into exit 0,
never a kubectl permission error).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKLOAD_KINDS = ("Deployment", "StatefulSet", "DaemonSet", "CronJob")
# (group, kind) of the namespaced objects the `untracked` check lists; core group is "".
UNTRACKED_KINDS = {("", "Service"), ("networking.k8s.io", "NetworkPolicy"),
                   ("rbac.authorization.k8s.io", "Role"), ("rbac.authorization.k8s.io", "RoleBinding")}
UNTRACKED_RESOURCES = ("services,networkpolicies.networking.k8s.io,roles.rbac.authorization.k8s.io,"
                       "rolebindings.rbac.authorization.k8s.io")
BASELINE_FILE = REPO_ROOT / "scripts" / "ops" / "drift-untracked-baseline.yaml"
UPSTREAM_INVENTORY = REPO_ROOT / "scripts" / "ci" / "bootstrap-upstream-images.yaml"
EXIT_OK, EXIT_DRIFT, EXIT_INPUT = 0, 1, 2
# kubectl stderr fragments of an authentication/authorization failure (lower-cased match). Such a failure is
# a plain InputError (exit 2, never skippable): missing read access is not an unreachable cluster.
PERMISSION_MARKERS = ("forbidden", "unauthorized", "cannot list resource",
                      "the server has asked for the client to provide credentials", "exec plugin", "getting credentials")
SYNC_FLAGS = ("prune", "selfHeal")


class InputError(Exception):
    """Unreadable input (exit 2)."""


class ClusterUnreachable(InputError):
    """Cluster unreachable (exit 2, or 0 with --skip-if-unreachable)."""


def finding(check: str, cls: str, subject: str, detail: str) -> dict:
    return {"check": check, "class": cls, "subject": subject, "detail": detail}


def kubectl_get(resources: str) -> dict:
    """The ONLY cluster access: `kubectl get <resources> -A -o json`. Never a mutating verb."""
    cmd = [os.environ.get("KUBECTL", "kubectl"), "get", resources, "-A", "-o", "json", "--request-timeout=30s"]
    assert cmd[1] == "get"
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClusterUnreachable(f"kubectl get {resources}: {exc}") from exc
    if out.returncode != 0:
        err = out.stderr.strip()
        if any(m in err.lower() for m in PERMISSION_MARKERS):
            raise InputError(f"kubectl get {resources}: permission denied ({err}); this is NOT a drift verdict and "
                             "is not skippable: grant read-only get/list on the checked resources")
        raise ClusterUnreachable(f"kubectl get {resources}: {err or out.returncode}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise InputError(f"kubectl get {resources}: invalid JSON: {exc}") from exc


def read_json(path: str) -> object:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc


def items_of(doc: object, what: str) -> list[dict]:
    if isinstance(doc, list):
        return [i for i in doc if isinstance(i, dict)]
    if isinstance(doc, dict) and isinstance(doc.get("items"), list):
        return [i for i in doc["items"] if isinstance(i, dict)]
    raise InputError(f"{what}: expected a kubectl List with an 'items' array")


def git_out(*cmd: str, timeout: int = 30) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(REPO_ROOT), *cmd], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def expected_revision(override: str | None) -> tuple[str, str]:
    """(sha, source). Without --expect-revision the local origin/main must be resolvable AND equal
    to the remote tip (`git ls-remote`, read-only); otherwise fail closed (exit 2): a stale local ref
    would let a cluster still on the old SHA pass. No fallback to HEAD."""
    if override:
        return override, "--expect-revision"
    local = git_out("rev-parse", "--verify", "origin/main")
    if not local:
        raise InputError("cannot resolve origin/main: run `git fetch origin` or pass --expect-revision <sha>")
    remote = git_out("ls-remote", "origin", "refs/heads/main")
    if not remote:
        raise InputError("cannot verify origin/main against the remote (git ls-remote origin main failed); "
                         "pass --expect-revision <sha> explicitly")
    remote_sha = remote.split()[0]
    if remote_sha != local:
        raise InputError(f"local origin/main {local[:12]} is stale (remote tip {remote_sha[:12]}): "
                         "run `git fetch origin` or pass --expect-revision <sha>")
    return local, "origin/main (verified equal to git ls-remote origin main)"


def wid(kind: str, namespace: str, name: str) -> str:
    return f"{kind}/{namespace}/{name}"


def sub(d: dict, key: str, what: str) -> dict:
    """d[key] as an object; absent/null -> {}; any other type is malformed input (exit 2)."""
    v = d.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise InputError(f"unexpected input: {what}.{key} is {type(v).__name__}, expected an object")
    return v


def meta_of(obj: dict, what: str) -> tuple[str, str]:
    m = obj.get("metadata")
    if not isinstance(m, dict):
        raise InputError(f"unexpected input: {what} has no metadata object")
    name = m.get("name")
    if not isinstance(name, str) or not name:
        raise InputError(f"unexpected input: {what} metadata.name missing or not a string")
    return name, str(m.get("namespace") or "default")


def pod_containers(obj: dict, what: str) -> dict[str, dict[str, str | None]]:
    """{'containers': {name: image}, 'initContainers': {name: image}} of a workload object."""
    spec = sub(obj, "spec", what)
    if obj.get("kind") == "CronJob":
        spec = sub(sub(spec, "jobTemplate", what), "spec", what)
    pod = sub(sub(spec, "template", what), "spec", what)
    res: dict[str, dict[str, str | None]] = {}
    for section in ("containers", "initContainers"):
        entries = pod.get(section)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise InputError(f"unexpected input: {what} {section} is {type(entries).__name__}, expected a list")
        found: dict[str, str | None] = {}
        for c in entries:
            if not isinstance(c, dict) or not isinstance(c.get("name"), str):
                raise InputError(f"unexpected input: {what} {section} entry without a string name")
            found[c["name"]] = c.get("image")
        res[section] = found
    return res


# D-DRIFT-1: live source path sets select only repository-owned roots, never Helm overrides.
# Cost: render the full overlay to identify it; escape hatch: add a reviewed root manifest.
DEFAULT_ROOT = frozenset({"gitops/apps"})


def source_paths(root: dict) -> frozenset[str]:
    what = "Application/beluga-root"
    spec = sub(root, "spec", what)
    if ("source" in spec) == ("sources" in spec):
        raise InputError(f"{what}: exactly one of spec.source or spec.sources is required")
    if "source" in spec:
        sources = [spec["source"]]
    else:
        sources = spec["sources"]
    if not isinstance(sources, list) or any(
        not isinstance(source, dict) or not isinstance(source.get("path"), str) for source in sources
    ):
        raise InputError(f"{what}: source must be an object; sources must be a list of objects with string path")
    return frozenset(source["path"] for source in sources)


def kustomize_docs(directory: Path) -> list[dict]:
    import yaml

    out = subprocess.run(["kubectl", "kustomize", str(directory)], capture_output=True,
                         text=True, check=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return list(yaml.safe_load_all(out.stdout))


def root_sources() -> dict[frozenset[str], Path]:
    """Allow-list from committed roots, including the rendered full root patch."""
    import yaml

    try:
        roots = {}
        for manifest, directory in (
            ("gitops/apps/app-of-apps.yaml", "gitops/apps"),
            ("csp/kakao-cloud/gitops/app-of-apps-kakao.yaml", "csp/kakao-cloud/gitops/apps"),
        ):
            root = yaml.safe_load((REPO_ROOT / manifest).read_text())
            roots[source_paths(root)] = REPO_ROOT / directory
        directory = REPO_ROOT / "gitops/profiles/full"
        root = next(doc for doc in kustomize_docs(directory)
                    if isinstance(doc, dict) and meta_of(doc, "committed Application")[0] == "beluga-root")
        roots[source_paths(root)] = directory
        return roots
    except (OSError, subprocess.SubprocessError, yaml.YAMLError, StopIteration) as exc:
        raise InputError(f"cannot read committed roots: {exc!r}") from exc


def deployed_root(apps: list[dict]) -> frozenset[str]:
    root = next((a for a in apps if meta_of(a, "Application")[0] == "beluga-root"), None)
    return DEFAULT_ROOT if root is None else source_paths(root)


def committed_data_app(root_paths: frozenset[str]) -> dict:
    """Read repository-owned Applications; full is the committed Kustomize overlay."""
    import yaml

    roots = root_sources()
    directory = roots.get(root_paths, roots[DEFAULT_ROOT])
    if directory == REPO_ROOT / "gitops/profiles/full":
        docs = kustomize_docs(directory)
    else:
        docs = [yaml.safe_load((directory / "beluga-data.yaml").read_text())]
    for doc in docs:
        if isinstance(doc, dict) and meta_of(doc, "committed Application")[0] == "beluga-data":
            return doc
    raise InputError("committed root has no beluga-data Application")


def repository_path(base: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise InputError(f"invalid repository-relative path: {value!r}")
    resolved = (base / value).resolve()
    if not resolved.is_relative_to(REPO_ROOT.resolve()):
        raise InputError(f"path escapes repository: {value}")
    return resolved


def data_helm_command(app: dict) -> list[str]:
    spec = sub(app, "spec", "committed Application/beluga-data")
    source = sub(spec, "source", "committed Application/beluga-data")
    chart = repository_path(REPO_ROOT, source.get("path"))
    namespace = sub(spec, "destination", "committed Application/beluga-data").get("namespace")
    if not isinstance(namespace, str) or not namespace:
        raise InputError("committed beluga-data destination.namespace must be a nonempty string")
    helm = sub(source, "helm", "committed Application/beluga-data")
    if "parameters" in helm:
        raise InputError("committed beluga-data helm.parameters is forbidden")
    values = helm.get("valueFiles", [])
    if not isinstance(values, list):
        raise InputError("committed beluga-data helm.valueFiles must be a list")
    command = ["helm", "template", "beluga-data", str(chart), "--namespace", namespace]
    for value in values:
        command += ["-f", str(repository_path(chart, value))]
    return command


def declared_from_charts(apps: list[dict] | None = None) -> dict[str, dict]:
    """Declared containers from Git; live source paths only select an allow-listed root."""
    import yaml  # PyYAML is already a pinned CI dependency (requirements-ci.txt)

    spec = importlib.util.spec_from_file_location("gen_inventory", REPO_ROOT / "scripts" / "generate_platform_asset_inventory.py")
    gen = importlib.util.module_from_spec(spec)
    declared: dict[str, dict] = {}
    try:
        spec.loader.exec_module(gen)
        for chart in gen.CHARTS:
            chart_name = chart if isinstance(chart, str) else getattr(chart, "name", None)
            if chart_name == "beluga-data":
                app = committed_data_app(deployed_root(apps or []))
                command = data_helm_command(app)
                out = subprocess.run(command, capture_output=True, text=True, check=True,
                                     env={**os.environ, "KUBECONFIG": os.devnull})
                docs = yaml.safe_load_all(out.stdout)
            else:
                docs = gen.render_chart(chart)
            for doc in docs:
                if not isinstance(doc, dict):
                    continue
                if doc.get("kind") in WORKLOAD_KINDS:
                    name, ns = meta_of(doc, f"rendered {doc['kind']}")
                    key = wid(doc["kind"], ns, name)
                    declared[key] = pod_containers(doc, key)
    except (OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        # exit 2, never a traceback (exit 1 means unauthorized drift)
        raise InputError(f"cannot render charts (helm required): {exc!r}") from exc
    return declared


def check_declared(doc: object) -> dict[str, dict]:
    """--declared-file shape: {'Kind/ns/name': {'containers': {name: image}, 'initContainers': {name: image}}}."""
    if not isinstance(doc, dict):
        raise InputError("declared-file: expected an object keyed by Kind/namespace/name")
    for key, v in doc.items():
        if not isinstance(v, dict) or any(not isinstance(v.get(s, {}), dict) for s in ("containers", "initContainers")):
            raise InputError(f"declared-file: {key!r} must be {{'containers': {{name: image}}, 'initContainers': {{...}}}}")
    return doc


def committed_applications() -> list[dict]:
    """Every Application document committed in gitops/apps/*.yaml (the declared set), in file order."""
    import yaml  # PyYAML is already a pinned CI dependency (requirements-ci.txt)

    docs = []
    try:
        for path in sorted((REPO_ROOT / "gitops" / "apps").glob("*.yaml")):
            for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                if isinstance(doc, dict) and doc.get("kind") == "Application":
                    meta_of(doc, f"committed Application in {path.name}")
                    docs.append(doc)
    except (OSError, yaml.YAMLError) as exc:
        raise InputError(f"cannot read declared Applications in gitops/apps: {exc!r}") from exc
    return docs


def declared_app_names() -> list[str]:
    return [meta_of(doc, "committed Application")[0] for doc in committed_applications()]


def automated_of(app: dict, what: str) -> dict | None:
    """spec.syncPolicy.automated as an object, or None when absent/null; any other type is malformed (exit 2)."""
    policy = sub(sub(app, "spec", what), "syncPolicy", what)
    if policy.get("automated") is None:
        return None
    return sub(policy, "automated", what)


def syncpolicy_findings(name: str, live: dict, committed: dict | None) -> list[dict]:
    """Live-only rule: automated prune/selfHeal declared true in Git must be true live."""
    if committed is None:
        return []
    want = automated_of(committed, f"committed Application/{name}")
    declared = [f for f in SYNC_FLAGS if want is not None and want.get(f) is True]
    if not declared:
        return []
    what = f"Application/{name}"
    got = automated_of(live, what)
    hint = "(sync paused? record a break-glass exception and restore)"
    if got is None:
        return [finding("syncpolicy", "unauthorized", what,
                        f"live syncPolicy.automated is absent, Git declares {'/'.join(declared)} true {hint}")]
    out = []
    if got.get("enabled") is False and want.get("enabled") is not False:
        out.append(finding("syncpolicy", "unauthorized", what,
                           f"live automated.enabled is False, Git does not disable automated sync {hint}"))
    for flag in declared:
        value = got.get(flag)
        if value is not True:
            shown = "absent" if flag not in got else repr(value)
            out.append(finding("syncpolicy", "unauthorized", what,
                               f"live automated.{flag} is {shown}, Git declares true {hint}"))
    return out


def locked_artifact_urls() -> set[str]:
    """`url:` values of the locked upstream artifact inventory (scripts/ci/bootstrap-upstream-images.yaml)."""
    import yaml

    try:
        doc = yaml.safe_load(UPSTREAM_INVENTORY.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise InputError(f"cannot read {UPSTREAM_INVENTORY}: {exc!r}") from exc
    artifacts = doc.get("artifacts") if isinstance(doc, dict) else None
    if not isinstance(artifacts, list):
        raise InputError(f"{UPSTREAM_INVENTORY}: expected an 'artifacts' list")
    return {a["url"] for a in artifacts if isinstance(a, dict) and isinstance(a.get("url"), str)}


def load_baseline(path: Path | None = None, urls: set[str] | None = None) -> list[dict]:
    """Reviewed untracked-object baseline: exact {kind, namespace, name, source}; any violation is exit 2."""
    import yaml

    path = BASELINE_FILE if path is None else path
    try:
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise InputError(f"cannot read baseline {path}: {exc!r}") from exc
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        raise InputError(f"baseline {path}: expected an 'entries' list")
    urls = locked_artifact_urls() if urls is None else urls
    kinds = {k for _, k in UNTRACKED_KINDS}
    seen: set[tuple[str, str, str]] = set()
    out = []
    for n, e in enumerate(entries):
        what = f"baseline {path} entry {n}"
        if not isinstance(e, dict) or set(e) != {"kind", "namespace", "name", "source"}:
            raise InputError(f"{what}: must have exactly kind, namespace, name, source")
        if any(not isinstance(e[k], str) or not e[k].strip() or e[k] != e[k].strip() for k in e):
            raise InputError(f"{what}: kind/namespace/name/source must be nonempty strings")
        if e["kind"] not in kinds:
            raise InputError(f"{what}: kind {e['kind']!r} is not one of {sorted(kinds)}")
        if any(c in e["name"] + e["namespace"] for c in "*?["):
            raise InputError(f"{what}: exact names only, no globs")
        if e["source"] not in urls:
            raise InputError(f"{what}: source {e['source']!r} is not a url of {UPSTREAM_INVENTORY.name}")
        key = (e["kind"], e["namespace"], e["name"])
        if key in seen:
            raise InputError(f"{what}: duplicate {wid(*key)}")
        seen.add(key)
        out.append(dict(e))
    return out


def api_group(api_version: object, what: str) -> str:
    if not isinstance(api_version, str) or not api_version:
        raise InputError(f"unexpected input: {what} apiVersion missing or not a string")
    return api_version.rsplit("/", 1)[0] if "/" in api_version else ""


def owner_refs(obj: dict, what: str) -> list[dict]:
    refs = sub(obj, "metadata", what).get("ownerReferences")
    if refs is None:
        return []
    if not isinstance(refs, list) or any(
        not isinstance(r, dict) or not isinstance(r.get("kind"), str) or not isinstance(r.get("name"), str)
        or not isinstance(r.get("apiVersion"), str) for r in refs
    ):
        raise InputError(f"unexpected input: {what} metadata.ownerReferences must be a list of objects "
                         "with string apiVersion/kind/name")
    return refs


def untracked_findings(objects: list[dict], tracked: set[tuple[str, str, str, str]],
                       baseline: list[dict]) -> tuple[list[dict], list[str], int]:
    """(findings, scope namespaces, objects checked) of the `untracked` and `baseline` checks."""
    scope = sorted({ns for _, _, ns, _ in tracked})
    by_key = {(e["kind"], e["namespace"], e["name"]): e for e in baseline}
    used: set[tuple[str, str, str]] = set()
    out, checked = [], 0
    for obj in objects:
        kind = obj.get("kind")
        if not isinstance(kind, str) or not kind:
            raise InputError("unexpected input: object without a string kind")
        group = api_group(obj.get("apiVersion"), f"{kind} object")
        name, _ = meta_of(obj, f"{kind} object")
        what = f"{kind}/{name}"
        ns = obj["metadata"].get("namespace")
        if not isinstance(ns, str) or not ns:
            raise InputError(f"unexpected input: {what} metadata.namespace missing or not a string")
        refs = owner_refs(obj, what)
        if (group, kind) not in UNTRACKED_KINDS or ns not in scope:
            continue
        checked += 1
        if (group, kind, ns, name) in tracked:
            continue
        subject = wid(kind, ns, name)
        tracked_owner = next((r for r in refs if (api_group(r["apiVersion"], what), r["kind"], ns, r["name"]) in tracked), None)
        controller = next((r for r in refs if r.get("controller") is True), None)
        if tracked_owner is not None:
            out.append(finding("untracked", "expected", subject,
                               f"generated by Argo-tracked owner {tracked_owner['kind']}/{tracked_owner['name']} "
                               f"(ownerReference controller={tracked_owner.get('controller')!r})"))
        elif controller is not None:
            out.append(finding("untracked", "expected", subject,
                               f"generated by controller {controller['kind']}/{controller['name']}; owner existence not verified"))
        elif (kind, ns, name) in by_key:
            used.add((kind, ns, name))
            out.append(finding("untracked", "tolerated", subject,
                               f"installed outside GitOps by {by_key[(kind, ns, name)]['source']}; content NOT checked"))
        else:
            out.append(finding("untracked", "unauthorized", subject,
                               f"untracked {kind} in a GitOps-managed namespace: not Argo-tracked, no controller owner, "
                               "not in the bootstrap baseline"))
    for key in sorted(set(by_key) - used):
        out.append(finding("baseline", "tolerated", wid(*key),
                           "baseline entry not live (or not untracked) in a GitOps-managed namespace; "
                           "remove it or confirm the bootstrap"))
    return out, scope, checked


def ignored(res: dict, rules: list[dict]) -> bool:
    for rule in rules:
        if rule.get("kind") != res.get("kind"):
            continue
        if rule.get("group", "") != res.get("group", ""):
            continue
        if rule.get("name") not in (None, res.get("name")):
            continue
        if rule.get("namespace") not in (None, res.get("namespace")):
            continue
        return True
    return False


def container_findings(key: str, got: dict, want: dict) -> list[dict]:
    out = []
    for section, label in (("containers", "container"), ("initContainers", "initContainer")):
        g, w = got.get(section, {}), want.get(section) or {}
        for name in sorted(set(g) | set(w)):
            subject = f"{key} {label}/{name}"
            if name not in g:
                out.append(finding("container", "unauthorized", subject, "declared container absent from the live workload"))
            elif name not in w:
                out.append(finding("container", "unauthorized", subject, "live container not declared in the chart render"))
            elif g[name] != w[name]:
                out.append(finding("image", "unauthorized", subject, f"live image {g[name]!r} != declared {w[name]!r}"))
    return out


def evaluate(apps: list[dict], workloads: list[dict], declared: dict[str, dict],
             expected_apps: list[str], revision: str, revision_source: str = "explicit",
             objects: list[dict] | None = None, baseline: list[dict] | None = None,
             committed: dict[str, dict] | None = None) -> dict:
    """`objects` None = the untracked check was not performed (reported, never a silent pass).
    `committed`: committed Applications by name for the syncpolicy rule (None = read gitops/apps)."""
    findings: list[dict] = []
    if committed is None:
        committed = {meta_of(d, "committed Application")[0]: d for d in committed_applications()}
    by_name = {meta_of(a, "Application")[0]: a for a in apps}
    managed: set[str] = set()
    tracked: set[tuple[str, str, str, str]] = set()
    root_paths = deployed_root(apps)
    if root_paths not in root_sources():
        findings.append(finding("source", "unauthorized", "Application/beluga-root",
                                f"unknown root source paths {sorted(root_paths)!r}; using default Git root render"))

    for name in expected_apps:
        app = by_name.get(name)
        if app is None:
            findings.append(finding("missing", "unauthorized", f"Application/{name}", "declared in gitops/apps but absent from cluster"))
            continue
        what = f"Application/{name}"
        findings.extend(syncpolicy_findings(name, app, committed.get(name)))
        status = sub(app, "status", what)
        sync = sub(status, "sync", what)
        revs = sync.get("revisions") if sync.get("revisions") is not None else ([sync["revision"]] if sync.get("revision") else [])
        if not isinstance(revs, list):
            raise InputError(f"unexpected input: {what} status.sync.revisions is not a list")
        if sync.get("status") != "Synced":
            findings.append(finding("sync", "unauthorized", what, f"sync status is {sync.get('status')!r}, expected 'Synced'"))
        if revision not in revs:
            findings.append(finding("sync", "unauthorized", what, f"synced revision {revs or None} != expected {revision}"))
        health = sub(status, "health", what).get("status")
        if health != "Healthy":
            findings.append(finding("health", "tolerated", what, f"health is {health!r} (not drift)"))
        rules = sub(app, "spec", what).get("ignoreDifferences")
        if rules is None:
            rules = []
        if not isinstance(rules, list) or any(not isinstance(r, dict) for r in rules):
            raise InputError(f"unexpected input: {what} spec.ignoreDifferences must be a list of objects")
        resources = status.get("resources")
        if resources is None:
            resources = []
        if not isinstance(resources, list) or any(not isinstance(r, dict) for r in resources):
            raise InputError(f"unexpected input: {what} status.resources must be a list of objects")
        if not resources:
            findings.append(finding("resource", "tolerated", what, "no tracked resources reported (nothing to check; verify the app is populated)"))
        for res in resources:
            rid = wid(str(res.get("kind", "?")), str(res.get("namespace", "")), str(res.get("name", "?")))
            subject = f"{rid} (app {name})"
            if res.get("kind") in WORKLOAD_KINDS:
                managed.add(rid)
            if res.get("namespace") and isinstance(res.get("kind"), str) and isinstance(res.get("name"), str):
                tracked.add((str(res.get("group") or ""), res["kind"], str(res["namespace"]), res["name"]))
            rhealth = sub(res, "health", subject).get("status")
            if rhealth not in (None, "Healthy"):
                findings.append(finding("health", "tolerated", subject, f"health is {rhealth!r} (not drift)"))
            rstatus = res.get("status")
            if rstatus is None:
                findings.append(finding("resource", "tolerated", subject, "no sync status reported (sync-hook / untracked; docs section 2.D)"))
            elif rstatus == "OutOfSync":
                if ignored(res, rules):
                    findings.append(finding("resource", "tolerated", subject, "OutOfSync and matches an ignoreDifferences rule by kind/group/name/namespace; "
                                                                  "Argo applies the rule before computing sync status, but the field-level cause is NOT verified"))
                else:
                    findings.append(finding("resource", "unauthorized", subject, "OutOfSync and not covered by spec.ignoreDifferences"))
            elif rstatus != "Synced":
                findings.append(finding("resource", "tolerated", subject, f"sync status {rstatus!r}"))

    live = {}
    for w in workloads:
        wname, wns = meta_of(w, "workload")
        live[wid(str(w.get("kind", "?")), wns, wname)] = w
    for key in sorted(declared):
        obj = live.get(key)
        if obj is None:
            findings.append(finding("missing", "unauthorized", key, "declared workload absent from cluster"))
            continue
        findings.extend(container_findings(key, pod_containers(obj, key), declared[key]))
    for key in sorted(managed - set(live) - set(declared)):
        findings.append(finding("missing", "unauthorized", key, "Argo-tracked workload absent from live workload list"))
    for key in sorted((managed & set(live)) - set(declared)):
        findings.append(finding("undeclared", "unauthorized", key,
                                "live and Argo-tracked but absent from the chart render: image cannot be checked"))
    skipped = sorted(k for k in live if k not in declared and k not in managed)

    scope: list[str] = []
    checked = 0
    if objects is not None:
        extra, scope, checked = untracked_findings(objects, tracked, baseline or [])
        findings.extend(extra)

    findings.sort(key=lambda f: (f["check"], f["subject"], f["class"], f["detail"]))
    return {
        "expected_revision": revision,
        "expected_revision_source": revision_source,
        "coverage": "ArgoCD Applications (sync status/revision; automated prune/selfHeal vs the committed gitops/apps Application), tracked-resource sync status, per-container images of workloads rendered from the repo charts, "
                    "and presence of untracked Service/NetworkPolicy/Role/RoleBinding objects in namespaces holding Argo-tracked resources "
                    "(only when untracked_checked is true). Their content is NOT compared beyond Argo sync status; ClusterRole/"
                    "ClusterRoleBinding, ConfigMap/Secret contents and namespaces without Argo-tracked resources are NOT covered; "
                    "controller ownerReferences are trusted without verifying the owner exists; images of skipped workloads are NOT checked.",
        "untracked_checked": objects is not None,
        "untracked": {"scope_namespaces": scope, "objects_checked": checked},
        "workloads": {"live": len(live), "image_checked": len(set(live) & set(declared))},
        "summary": {c: sum(1 for f in findings if f["class"] == c) for c in ("expected", "tolerated", "unauthorized")},
        "findings": findings,
        "skipped": [f"{k}: not rendered by the repo charts and not Argo-tracked (operator/upstream/add-on); image NOT checked" for k in skipped],
    }


def human_summary(report: dict) -> str:
    s = report["summary"]
    lines = [f"expected revision {report['expected_revision']} (source: {report['expected_revision_source']})",
             f"live drift check @ {report['expected_revision'][:12]}: unauthorized={s['unauthorized']} "
             f"expected={s['expected']} tolerated={s['tolerated']} skipped={len(report['skipped'])} "
             f"(image-checked {report['workloads']['image_checked']} of {report['workloads']['live']} live workloads)"]
    for f in report["findings"]:
        if f["class"] == "unauthorized":
            lines.append(f"  UNAUTHORIZED {f['check']}: {f['subject']} - {f['detail']}")
    for f in report["findings"]:
        if f["check"] == "resource" and f["class"] == "tolerated":
            lines.append(f"  tolerated resource: {f['subject']} - {f['detail']}")
    if report["untracked_checked"]:
        u = report["untracked"]
        counts = {c: sum(1 for f in report["findings"] if f["check"] == "untracked" and f["class"] == c)
                  for c in ("expected", "tolerated", "unauthorized")}
        lines.append(f"  untracked-object check: {u['objects_checked']} Service/NetworkPolicy/Role/RoleBinding objects in "
                     f"{len(u['scope_namespaces'])} GitOps-managed namespaces; not Argo-tracked: expected={counts['expected']} "
                     f"(controller/owner-generated) tolerated={counts['tolerated']} (bootstrap baseline, content NOT checked) "
                     f"unauthorized={counts['unauthorized']}")
    else:
        lines.append("  WARNING: untracked-object check NOT PERFORMED (no objects input): untracked Service/NetworkPolicy/"
                     "Role/RoleBinding additions were NOT checked")
    for f in report["findings"]:
        if f["check"] == "baseline":
            lines.append(f"  stale baseline: {f['subject']} - {f['detail']}")
    for f in report["findings"]:
        if f["check"] == "health":
            lines.append(f"  health (not drift): {f['subject']} - {f['detail']}")
    if report["skipped"]:
        lines.append(f"  NOT CHECKED (image drift undetected) - {len(report['skipped'])} workloads:")
        lines.extend(f"    {k.split(': ', 1)[0]}" for k in report["skipped"])
    lines.append("RESULT: " + ("FAIL (unauthorized drift)" if s["unauthorized"] else "PASS (no unauthorized drift)"))
    return "\n".join(lines)


def gather(args: argparse.Namespace) -> tuple[list[dict], list[dict], list[dict] | None]:
    """(apps, workloads, objects); objects is None when a file mode did not supply them."""
    if args.objects_file and not args.apps_file:
        raise InputError("--objects-file requires --apps-file and --workloads-file (use the 'objects' key with --from-file)")
    if args.from_file:
        dump = read_json(args.from_file)
        if not isinstance(dump, dict):
            raise InputError(f"{args.from_file}: expected an object with 'applications' and 'workloads'")
        objects = None if dump.get("objects") is None else items_of(dump["objects"], "objects")
        return items_of(dump.get("applications"), "applications"), items_of(dump.get("workloads"), "workloads"), objects
    if bool(args.apps_file) != bool(args.workloads_file):
        raise InputError("--apps-file and --workloads-file must be given together")
    if args.apps_file:
        objects = items_of(read_json(args.objects_file), "objects-file") if args.objects_file else None
        return (items_of(read_json(args.apps_file), "apps-file"), items_of(read_json(args.workloads_file), "workloads-file"),
                objects)
    apps = items_of(kubectl_get("applications.argoproj.io"), "applications")
    workloads = items_of(kubectl_get("deployments,statefulsets,daemonsets,cronjobs"), "workloads")
    objects = items_of(kubectl_get(UNTRACKED_RESOURCES), "objects")
    return apps, workloads, objects


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only live GitOps drift check (Issue #39)")
    ap.add_argument("--from-file", help="combined JSON {'applications': <kubectl list>, 'workloads': <kubectl list>, "
                                        "optional 'objects': <kubectl list of services/networkpolicies/roles/rolebindings>}")
    ap.add_argument("--apps-file", help="kubectl get applications.argoproj.io -A -o json dump")
    ap.add_argument("--workloads-file", help="kubectl get deploy,sts,ds,cronjob -A -o json dump")
    ap.add_argument("--objects-file", help="kubectl get services,networkpolicies,roles,rolebindings -A -o json dump "
                                           "(with --apps-file/--workloads-file; without it the untracked check is NOT performed)")
    ap.add_argument("--declared-file", help="JSON {'Kind/ns/name': {'containers': {name: image}, 'initContainers': {...}}} instead of rendering the charts")
    ap.add_argument("--expect-revision", help="expected Git revision (default: local origin/main, verified against git ls-remote; no HEAD fallback)")
    ap.add_argument("--out", help="write the JSON report here instead of stdout")
    ap.add_argument("--skip-if-unreachable", action="store_true", help="exit 0 with a message when the cluster is unreachable")
    args = ap.parse_args(argv)
    try:
        apps, workloads, objects = gather(args)
        baseline = load_baseline()
        revision, source = expected_revision(args.expect_revision)
        declared = check_declared(read_json(args.declared_file)) if args.declared_file else declared_from_charts(apps)
        committed = committed_applications()
        names = [meta_of(d, "committed Application")[0] for d in committed]
        report = evaluate(apps, workloads, declared, names, revision, source, objects, baseline,
                          {n: d for n, d in zip(names, committed)})
    except ClusterUnreachable as exc:
        if args.skip_if_unreachable:
            print(f"SKIPPED: cluster unreachable ({exc}); no drift check performed", file=sys.stderr)
            return EXIT_OK
        print(f"error: cluster unreachable: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        print(f"error: unreadable/unexpected input shape ({exc!r}); this is NOT a drift verdict", file=sys.stderr)
        return EXIT_INPUT
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(human_summary(report), file=sys.stderr)
    return EXIT_DRIFT if report["summary"]["unauthorized"] else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
