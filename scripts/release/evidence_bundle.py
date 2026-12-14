#!/usr/bin/env python3
"""Build and offline-verify the Beluga release evidence bundle (Issue #100).

Bundle = CycloneDX SBOM + release license inventory + declared-state platform asset
inventory (#42) + NOTICE + LICENSE + THIRD-PARTY-LICENSES + manifest.json (version, commit,
build identity) + SHA256SUMS over every other file. The build identity is the GitHub Actions run
(repository, workflow ref, ref, sha, run id/attempt, runner) taken from GitHub's default
environment variables and validated strictly, or `{"builder": "local"}` for a dry run, which
`verify` rejects unless told to allow it. `verify` needs
no network, but does need a checkout of the release commit: it recomputes
checksums, cross-checks the manifest, SBOM and inventory, and requires the shipped
NOTICE/LICENSE, the SBOM's VERSIONS.md components and (D-UPS-27) its dependency lock-file SHA-256
bindings and VERSIONS.md image pins to match that checkout. The asset
inventory is NOT regenerated at verify time (that needs helm at the CI-pinned version, and
other versions may render differently): verify checks its shape and that the shipped
Markdown is exactly the generator's rendering of the shipped JSON.
Fail closed: a missing, extra, altered or
unparsable file fails.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SUMS = "SHA256SUMS"
MANIFEST = "manifest.json"
SBOM = "sbom.cdx.json"
INV_JSON = "release-license-inventory.json"
INV_MD = "release-license-inventory.md"
ASSET_JSON = "platform-asset-inventory.json"
ASSET_MD = "platform-asset-inventory.md"
NOTICE_NAME = "NOTICE"
LICENSE_NAME = "LICENSE"
THIRD_PARTY = "THIRD-PARTY-LICENSES"
REQUIRED = (MANIFEST, SBOM, INV_JSON, INV_MD, ASSET_JSON, ASSET_MD, NOTICE_NAME, LICENSE_NAME, THIRD_PARTY)
SCHEMA = "beluga-release-evidence/v2"
RELEASE_WORKFLOW = ".github/workflows/release.yml"
VERSION_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SUM_LINE_RE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)")
# GitHub default variables (docs.github.com/en/actions/reference/workflows-and-actions/variables).
# Values are runner-provided, but still validated before they reach any file.
BUILD_FIELDS = {
    "server_url": ("GITHUB_SERVER_URL", re.compile(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?")),
    "repository": ("GITHUB_REPOSITORY", re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")),
    "workflow_ref": ("GITHUB_WORKFLOW_REF", re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+@refs/tags/[0-9A-Za-z.-]+")),
    "ref": ("GITHUB_REF", re.compile(r"refs/tags/[0-9A-Za-z.-]+")),
    "sha": ("GITHUB_SHA", COMMIT_RE),
    "run_id": ("GITHUB_RUN_ID", re.compile(r"[1-9][0-9]{0,19}")),
    "run_attempt": ("GITHUB_RUN_ATTEMPT", re.compile(r"[1-9][0-9]{0,4}")),
    "runner_os": ("RUNNER_OS", re.compile(r"Linux|Windows|macOS")),
    "runner_arch": ("RUNNER_ARCH", re.compile(r"X86|X64|ARM|ARM64")),
}
LOCAL_BUILD = {"builder": "local"}


class EvidenceError(ValueError):
    pass


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_identity(version: str, commit: str) -> None:
    if not VERSION_RE.fullmatch(version):
        raise EvidenceError(f"version {version!r} is not vMAJOR.MINOR.PATCH")
    if not COMMIT_RE.fullmatch(commit):
        raise EvidenceError(f"commit {commit!r} is not a 40-hex sha")


def github_build_identity(env, version: str, commit: str) -> dict:
    """Build identity of the current GitHub Actions run; fail closed outside one or on any mismatch."""
    if env.get("GITHUB_ACTIONS") != "true":
        raise EvidenceError("github-actions build identity requested outside GitHub Actions (GITHUB_ACTIONS != true)")
    identity = {"builder": "github-actions"}
    for key, (var, _rx) in BUILD_FIELDS.items():
        identity[key] = env.get(var, "")
    check_build(identity, version, commit, allow_local=False)
    return identity


def check_build(identity: object, version: str, commit: str, allow_local: bool) -> None:
    if identity == LOCAL_BUILD:
        if not allow_local:
            raise EvidenceError("bundle was built locally (builder: local), not by the release workflow")
        return
    if (not isinstance(identity, dict) or identity.get("builder") != "github-actions"
            or set(identity) != {"builder", *BUILD_FIELDS}):
        raise EvidenceError("manifest build identity malformed")
    for key, (var, rx) in BUILD_FIELDS.items():
        if not isinstance(identity[key], str) or not rx.fullmatch(identity[key]):
            raise EvidenceError(f"build {key} ({var}) missing or malformed: {identity[key]!r}")
    if identity["sha"] != commit:
        raise EvidenceError(f"build sha {identity['sha']} != release commit {commit}")
    if identity["ref"] != f"refs/tags/{version}":
        raise EvidenceError(f"build ref {identity['ref']} != refs/tags/{version}")
    if identity["workflow_ref"] != f"{identity['repository']}/{RELEASE_WORKFLOW}@{identity['ref']}":
        raise EvidenceError(f"build workflow_ref {identity['workflow_ref']} is not {RELEASE_WORKFLOW} at the release tag")


def build(out: Path, version: str, commit: str, versions_md: Path, notice: Path, policy: Path,
          rendered: str | None = None, license_file: Path = REPO_ROOT / "LICENSE",
          asset_inventory: dict | None = None, build_identity: dict | None = None,
          dependency_root: Path = REPO_ROOT) -> None:
    check_identity(version, commit)
    build_identity = build_identity if build_identity is not None else dict(LOCAL_BUILD)
    check_build(build_identity, version, commit, allow_local=True)
    sbom_mod = _load("release_generate_sbom", "scripts/release/generate_sbom.py")
    inv_mod = _load("release_license_inventory", "scripts/generate_release_license_inventory.py")
    # Gate order matters: any failure aborts before a bundle exists (no partial evidence).
    inventory = inv_mod.build_inventory(versions_md, notice, policy)  # raises on unapproved license
    bom = sbom_mod.build_bom(version, commit, versions_md, policy,
                             rendered if rendered is not None else sbom_mod.render_charts(),
                             dependency_root=dependency_root, build=build_identity)
    tpl_mod = _load("release_third_party_licenses", "scripts/release/third_party_licenses.py")
    third_party = tpl_mod.render_from_root(versions_md.parent, versions_md, notice, policy)
    # Same generator functions as the committed docs/drift gate; renders both charts via helm (CI pin v3.16.4).
    asset_mod = _load("release_asset_inventory", "scripts/generate_platform_asset_inventory.py")
    if asset_inventory is None:
        asset_inventory = asset_mod.build_inventory(versions_md.parent)
    out.mkdir(parents=True, exist_ok=True)
    (out / NOTICE_NAME).write_bytes(notice.read_bytes())
    (out / LICENSE_NAME).write_bytes(license_file.read_bytes())
    (out / THIRD_PARTY).write_text(third_party, encoding="utf-8")
    (out / SBOM).write_text(json.dumps(bom, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / INV_JSON).write_text(json.dumps(inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / INV_MD).write_text(inv_mod.render_markdown(inventory), encoding="utf-8")
    (out / ASSET_JSON).write_text(json.dumps(asset_inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / ASSET_MD).write_text(asset_mod.render_markdown_en(asset_inventory), encoding="utf-8")
    (out / MANIFEST).write_text(json.dumps(
        {"schema": SCHEMA, "version": version, "commit": commit, "build": build_identity,
         "sbom": SBOM, "license_inventory": [INV_JSON, INV_MD], "asset_inventory": [ASSET_JSON, ASSET_MD],
         "notice": [NOTICE_NAME, LICENSE_NAME], "third_party_licenses": THIRD_PARTY}, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    lines = [f"{sha256(out / name)}  {name}" for name in sorted(REQUIRED)]
    (out / SUMS).write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_asset_inventory(assets: object, assets_md: str, asset_mod) -> None:
    sections = ("workloads", "customResources", "images", "storage")
    if not isinstance(assets, dict) or not isinstance(assets.get("summary"), dict):
        raise EvidenceError("asset inventory malformed")
    if assets.get("charts") != list(asset_mod.CHARTS) or assets.get("profiles") != list(asset_mod.PROFILES):
        raise EvidenceError("asset inventory charts/profiles do not match the generator")
    for key in sections:
        if not isinstance(assets.get(key), list) or not assets[key]:
            raise EvidenceError(f"asset inventory section empty or malformed: {key}")
    counts = {"workloads": "workloads", "customResources": "customResources", "images": "images", "storageAssets": "storage"}
    if any(assets["summary"].get(k) != len(assets[v]) for k, v in counts.items()):
        raise EvidenceError("asset inventory summary does not match its sections")
    try:
        rendered = asset_mod.render_markdown_en(assets)
    except (KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError(f"asset inventory cannot be rendered: {exc!r}") from exc
    if rendered != assets_md:
        raise EvidenceError("asset inventory Markdown does not match its JSON")


def verify(bundle: Path, expect_commit: str | None = None, repo_root: Path = REPO_ROOT, *,
           notice: Path | None = None, license_file: Path | None = None,
           versions_md: Path | None = None, policy: Path | None = None, asset_md: Path | None = None,
           allow_local_build: bool = False, dependency_root: Path | None = None) -> None:
    # Overrides exist so `build` can verify against the exact inputs it built from (default: repo_root).
    dependency_root = dependency_root or repo_root
    notice = notice or repo_root / NOTICE_NAME
    license_file = license_file or repo_root / LICENSE_NAME
    versions_md = versions_md or repo_root / "VERSIONS.md"
    policy = policy or repo_root / "policies/license-policy.yaml"
    asset_md = asset_md or repo_root / "docs" / ASSET_MD
    if not bundle.is_dir():
        raise EvidenceError(f"{bundle} is not a directory")
    sums_path = bundle / SUMS
    if not sums_path.is_file():
        raise EvidenceError(f"{SUMS} missing")
    listed: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        match = SUM_LINE_RE.fullmatch(line)
        if not match:
            raise EvidenceError(f"malformed {SUMS} line: {line!r}")
        digest, name = match.groups()
        if name in listed or name == SUMS:
            raise EvidenceError(f"duplicate/illegal {SUMS} entry: {name}")
        listed[name] = digest
    if set(listed) != set(REQUIRED):
        raise EvidenceError(f"{SUMS} must list exactly {sorted(REQUIRED)}, got {sorted(listed)}")
    present = {p.name for p in bundle.iterdir()}
    extra = present - set(listed) - {SUMS}
    if extra:
        raise EvidenceError(f"unlisted files in bundle: {sorted(extra)}")
    for name, digest in listed.items():
        path = bundle / name
        if path.is_symlink():
            raise EvidenceError(f"symlink not allowed in bundle: {name}")
        if not path.is_file():
            raise EvidenceError(f"listed file missing: {name}")
        if sha256(path) != digest:
            raise EvidenceError(f"checksum mismatch: {name}")
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
        bom = json.loads((bundle / SBOM).read_text(encoding="utf-8"))
        inventory = json.loads((bundle / INV_JSON).read_text(encoding="utf-8"))
        assets = json.loads((bundle / ASSET_JSON).read_text(encoding="utf-8"))
        assets_md = (bundle / ASSET_MD).read_text(encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"unparsable evidence file: {exc}") from exc
    # v1 bundles (v0.1.0, v0.2.0) verify with the scripts of their own release commit (verify always
    # needs a checkout of the release commit), so this code accepts only the current schema.
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise EvidenceError("manifest schema mismatch")
    check_identity(str(manifest.get("version")), str(manifest.get("commit")))
    check_build(manifest.get("build"), manifest["version"], manifest["commit"], allow_local_build)
    if expect_commit is not None and manifest["commit"] != expect_commit:
        raise EvidenceError(f"manifest commit {manifest['commit']} != expected {expect_commit}")
    sbom_mod = _load("release_generate_sbom", "scripts/release/generate_sbom.py")
    try:
        sbom_mod.validate_bom(bom)
    except (ValueError, AttributeError, TypeError) as exc:
        raise EvidenceError(f"SBOM invalid: {exc}") from exc
    try:
        props = {p["name"]: p["value"] for p in bom["metadata"]["properties"]}
        sbom_version = bom["metadata"]["component"]["version"]
        matches = props["beluga:source-commit"] == manifest["commit"] and sbom_version == manifest["version"]
    except (KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError(f"SBOM metadata malformed: {exc!r}") from exc
    if not matches:
        raise EvidenceError("SBOM metadata does not match manifest version/commit")
    expected_build_props = {p["name"]: p["value"] for p in sbom_mod.build_properties(manifest["build"])}
    shipped_build_props = {k: v for k, v in props.items() if k.startswith("beluga:build-")}
    if shipped_build_props != expected_build_props:
        raise EvidenceError("SBOM build metadata does not match the manifest build identity")
    if not isinstance(inventory, list) or not inventory:
        raise EvidenceError("license inventory empty")
    asset_mod = _load("release_asset_inventory", "scripts/generate_platform_asset_inventory.py")
    check_asset_inventory(assets, assets_md, asset_mod)
    if asset_md.is_symlink():
        raise EvidenceError(f"checked-out docs/{ASSET_MD} must not be a symlink")
    try:
        same = (bundle / ASSET_MD).read_bytes() == asset_md.read_bytes()
    except OSError as exc:
        raise EvidenceError(f"cannot compare {ASSET_MD} with checkout: {exc}") from exc
    if not same:
        raise EvidenceError(f"{ASSET_MD} differs from the checked-out docs/{ASSET_MD} (stale inventory; verify from the release commit)")
    for name, source in ((NOTICE_NAME, notice), (LICENSE_NAME, license_file)):
        if source.is_symlink():
            raise EvidenceError(f"checked-out {name} must not be a symlink")
        try:
            same = (bundle / name).read_bytes() == source.read_bytes()
        except OSError as exc:
            raise EvidenceError(f"cannot compare {name} with checkout: {exc}") from exc
        if not same:
            raise EvidenceError(f"{name} differs from the checked-out {name} (verify from the release commit)")
    try:
        expected = sorted(c["name"] for c in sbom_mod.versions_components(
            versions_md, policy))
    except (OSError, ValueError, KeyError) as exc:
        raise EvidenceError(f"cannot parse checked-out VERSIONS.md: {exc}") from exc
    shipped = sorted(c["name"] for c in bom["components"]
                     if any(p.get("name") == "beluga:source" and p.get("value") == "VERSIONS.md"
                            for p in c.get("properties", [])))
    if shipped != expected:
        raise EvidenceError("SBOM VERSIONS.md components do not match the checked-out VERSIONS.md")
    check_dependency_bindings(bom, sbom_mod, dependency_root, versions_md)
    # Deterministic and helm-free, so (unlike the asset inventory) it is regenerated from the checkout.
    tpl_mod = _load("release_third_party_licenses", "scripts/release/third_party_licenses.py")
    try:
        expected_tpl = tpl_mod.render_from_root(repo_root, versions_md, notice, policy)
        shipped_tpl = (bundle / THIRD_PARTY).read_bytes()  # bytes: read_text() would normalise CRLF
    except (OSError, UnicodeError, ValueError, KeyError) as exc:
        raise EvidenceError(f"cannot regenerate {THIRD_PARTY} from the checkout: {exc}") from exc
    if shipped_tpl != expected_tpl.encode("utf-8"):
        raise EvidenceError(f"{THIRD_PARTY} differs from its regeneration from the checkout (verify from the release commit)")


def _by_source(bom: dict, source: str) -> dict[str, dict]:
    return {c["bom-ref"]: c for c in bom["components"]
            if any(p.get("name") == "beluga:source" and p.get("value") == source for p in c.get("properties", []))}


def check_dependency_bindings(bom: dict, sbom_mod, dependency_root: Path, versions_md: Path) -> None:
    """D-UPS-27: the SBOM's lock-file SHA-256 bindings and VERSIONS.md image pins must equal their recomputation
    from the checkout, so the attested SBOM names exactly the dependency set of the release commit."""
    try:
        expected_locks = {c["bom-ref"]: c for c in sbom_mod.lock_file_components(dependency_root, versions_md)}
        expected_images = {c["bom-ref"]: c for c in sbom_mod.versions_image_components(versions_md)}
    except (OSError, UnicodeError, ValueError) as exc:
        raise EvidenceError(f"cannot recompute the dependency bindings from the checkout: {exc}") from exc
    for label, shipped, expected in (("dependency lock file", _by_source(bom, sbom_mod.LOCK_SOURCE), expected_locks),
                                     ("VERSIONS.md image pin", _by_source(bom, sbom_mod.VERSIONS_PIN_SOURCE),
                                      expected_images)):
        missing = sorted(set(expected) - set(shipped))
        extra = sorted(set(shipped) - set(expected))
        changed = sorted(ref for ref in set(expected) & set(shipped) if expected[ref] != shipped[ref])
        if missing or extra or changed:
            raise EvidenceError(f"SBOM {label} bindings do not match the checkout (verify from the release commit): "
                                f"missing {missing}, unexpected {extra}, differing {changed}")


def same_run(published: Path, rebuilt: Path) -> None:
    """Re-run check for an already published release: same workflow run, same evidence.

    Every file must be byte-identical except `manifest.json` and `SHA256SUMS`, which may differ only
    by the manifest's `build.run_attempt` (and so the manifest's checksum line). A different run id,
    tag, commit or any other byte fails: the published release stays as it is and the job fails.
    """
    names = {p.name for p in published.iterdir()}
    if names != {p.name for p in rebuilt.iterdir()}:
        raise EvidenceError(f"published release files {sorted(names)} differ from the rebuilt bundle's")
    for name in sorted(names - {MANIFEST, SUMS}):
        if (published / name).read_bytes() != (rebuilt / name).read_bytes():
            raise EvidenceError(f"published {name} differs from the rebuilt bundle")
    try:
        old = json.loads((published / MANIFEST).read_text(encoding="utf-8"))
        new = json.loads((rebuilt / MANIFEST).read_text(encoding="utf-8"))
        old_attempt, new_attempt = old["build"].pop("run_attempt"), new["build"].pop("run_attempt")
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError(f"cannot compare manifests: {exc!r}") from exc
    if old != new:
        raise EvidenceError("published manifest differs from the rebuilt one beyond build.run_attempt "
                            "(a different workflow run, tag or commit)")

    def sums(path: Path) -> list[str]:
        return [line for line in path.read_text(encoding="utf-8").splitlines() if not line.endswith(f"  {MANIFEST}")]
    if sums(published / SUMS) != sums(rebuilt / SUMS):
        raise EvidenceError(f"published {SUMS} differs from the rebuilt one beyond the manifest line")
    print(f"published release matches this workflow run (run_attempt {old_attempt} -> {new_attempt})")


ATTEST_ACTION = "actions/attest-build-provenance@"
BUNDLE_GLOB = "dist/evidence/*"
VERIFY_LOOP = re.compile(r'(?m)^\s*for f in dist/evidence/\*; do\s*$')
VERIFY_CALL = re.compile(r'gh attestation verify "\$f" ')


def check_release_workflow(path: Path = REPO_ROOT / RELEASE_WORKFLOW) -> None:
    """D-UPS-27: the release job attests every bundle file (SHA256SUMS included) and verifies each published asset.

    Required shape of the `release` job: exactly one attest-build-provenance step, after the offline evidence verify,
    whose only subject input is `subject-path: dist/evidence/*`; then a step looping `gh attestation verify` over
    that same glob; then the publish step uploading that glob. `subject-checksums` (the checksum file's own digest is
    never a subject) or any narrower subject fails."""
    try:
        import yaml
    except ImportError as exc:
        raise EvidenceError("PyYAML is required to check the release workflow") from exc
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        steps = doc["jobs"]["release"]["steps"]
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise EvidenceError(f"cannot read the release job steps from {path}: {exc!r}") from exc
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        raise EvidenceError(f"{path}: release job steps malformed")

    def runs(step: dict) -> str:
        return step.get("run") if isinstance(step.get("run"), str) else ""
    attest = [i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith(ATTEST_ACTION)]
    if len(attest) != 1:
        raise EvidenceError(f"{path}: release job needs exactly one {ATTEST_ACTION} step, found {len(attest)}")
    with_ = steps[attest[0]].get("with") or {}
    if not isinstance(with_, dict):
        raise EvidenceError(f"{path}: the attestation step's `with` is malformed")
    subjects = {key for key in with_ if str(key).startswith("subject-")}
    if subjects != {"subject-path"} or str(with_["subject-path"]).split() != [BUNDLE_GLOB]:
        raise EvidenceError(f"{path}: the attestation must take `subject-path: {BUNDLE_GLOB}` as its only subject so "
                            f"SHA256SUMS and every published file are attested (got {dict(with_)!r}) (D-UPS-27)")
    offline = [i for i, step in enumerate(steps) if "make release-evidence-verify" in runs(step)]
    verify = [i for i, step in enumerate(steps) if VERIFY_LOOP.search(runs(step)) and VERIFY_CALL.search(runs(step))]
    publish = [i for i, step in enumerate(steps) if "gh release create" in runs(step) and BUNDLE_GLOB in runs(step)]
    if not offline or offline[0] > attest[0]:
        raise EvidenceError(f"{path}: the offline evidence verify must run before the attestation (D-UPS-27)")
    if not verify or verify[0] < attest[0]:
        raise EvidenceError(f"{path}: after the attestation a step must run `gh attestation verify \"$f\"` for every "
                            f"`{BUNDLE_GLOB}` file (D-UPS-27)")
    if not publish or publish[0] < verify[0]:
        raise EvidenceError(f"{path}: the release must publish `{BUNDLE_GLOB}` after verifying its attestation")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--version", required=True)
    b.add_argument("--commit", required=True)
    b.add_argument("--versions", type=Path, default=REPO_ROOT / "VERSIONS.md")
    b.add_argument("--notice", type=Path, default=REPO_ROOT / "NOTICE")
    b.add_argument("--policy", type=Path, default=REPO_ROOT / "policies/license-policy.yaml")
    b.add_argument("--rendered", type=Path, help="pre-rendered manifests (default: helm template)")
    b.add_argument("--build-identity", required=True, choices=("github-actions", "local"),
                   help="github-actions: read and validate the GitHub run from the environment (release.yml); local: dry run")
    v = sub.add_parser("verify")
    v.add_argument("bundle", type=Path)
    v.add_argument("--expect-commit")
    v.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="checkout of the release commit (default: this repo)")
    v.add_argument("--allow-local-build", action="store_true", help="accept a dry-run bundle (builder: local)")
    v.add_argument("--dependency-root", type=Path,
                   help="tree whose dependency lock files the SBOM must bind (D-UPS-27; default: --repo-root)")
    w = sub.add_parser("check-workflow", help="D-UPS-27: the release job attests and verifies every bundle file")
    w.add_argument("workflow", type=Path, nargs="?", default=REPO_ROOT / RELEASE_WORKFLOW)
    r = sub.add_parser("same-run", help="re-run check: published release assets vs this run's bundle")
    r.add_argument("published", type=Path)
    r.add_argument("rebuilt", type=Path)
    args = parser.parse_args()
    try:
        if args.cmd == "build":
            identity = (github_build_identity(os.environ, args.version, args.commit)
                        if args.build_identity == "github-actions" else dict(LOCAL_BUILD))
            build(args.out, args.version, args.commit, args.versions, args.notice, args.policy,
                  args.rendered.read_text(encoding="utf-8") if args.rendered else None, build_identity=identity)
            # the asset inventory and THIRD-PARTY-LICENSES were built from the checkout next to --versions,
            # so compare with that one (LICENSE: build copies this repository's)
            verify(args.out, args.commit, args.versions.parent, asset_md=args.versions.parent / "docs" / ASSET_MD,
                   notice=args.notice, license_file=REPO_ROOT / LICENSE_NAME, versions_md=args.versions,
                   policy=args.policy, allow_local_build=args.build_identity == "local", dependency_root=REPO_ROOT)
            print(f"evidence bundle build PASS (output: {args.out})")
        elif args.cmd == "verify":
            verify(args.bundle, args.expect_commit, args.repo_root, allow_local_build=args.allow_local_build,
                   dependency_root=args.dependency_root)
            print(f"evidence bundle verify PASS ({args.bundle})")
        elif args.cmd == "check-workflow":
            check_release_workflow(args.workflow)
            print(f"release workflow attestation shape PASS ({args.workflow})")
        else:
            same_run(args.published, args.rebuilt)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, ImportError, subprocess.SubprocessError) as exc:  # SbomError is a ValueError; SubprocessError = helm failure in build
        print(f"evidence bundle {args.cmd} FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
