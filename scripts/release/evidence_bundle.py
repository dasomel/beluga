#!/usr/bin/env python3
"""Build and offline-verify the Beluga release evidence bundle (Issue #100).

Bundle = CycloneDX SBOM + release license inventory + declared-state platform asset
inventory (#42) + declared-state sizing report (#40) + declared-state certificate inventory (#47) + contracts.json (#78) + NOTICE + LICENSE + THIRD-PARTY-LICENSES + the Trivy JSON
reports of the sast.yml run that gated the release commit with that run's identity (#31) + manifest.json (version,
commit, build identity) + SHA256SUMS over every other file. The build identity is the GitHub Actions run
(repository, workflow ref, ref, sha, run id/attempt, runner) taken from GitHub's default
environment variables and validated strictly, or `{"builder": "local"}` for a dry run, which
`verify` rejects unless told to allow it. `verify` needs
no network, but does need a checkout of the release commit: it recomputes
checksums, cross-checks the manifest, SBOM and inventory, and requires the shipped
NOTICE/LICENSE, the SBOM's VERSIONS.md components and (D-UPS-27) its dependency lock-file SHA-256
bindings and VERSIONS.md image pins to match that checkout. (#666) The whole component list must equal its
regeneration from the checkout, including the images declared by the locked upstream artifacts
(bootstrap-upstream-images.yaml minus `overridden_by` entries); only which images the charts render is not
recomputed. The asset
inventory is NOT regenerated at verify time (that needs helm at the CI-pinned version, and
other versions may render differently): verify checks its shape and that the shipped
Markdown is exactly the generator's rendering of the shipped JSON. The sizing report (declared
requests/limits per RAM profile, no measured usage) is regenerated from the checkout at verify time and
must be byte-identical (needs Helm, like the build). The certificate inventory (#47, owner decision D6: rendered
cert-manager Certificates joined with policies/certificate-inventory.yaml; no Secret data, no live expiry) is
regenerated and compared the same way.
The Trivy reports (CRITICAL config, HIGH config, secrets) must each be
Trivy JSON `SchemaVersion` 2 with no unsuppressed finding at the severity that blocks in sast.yml
(`check_security_results`), and `sast-identity.json` must name the bundle commit; build refuses
missing or extra inputs and verify re-checks the shipped copies.
`contracts.json` (#78) lists every contract under `contracts/` of the dependency root (path, kind, id, version,
SHA-256 of the checkout's bytes; see `contract_listing`) and `verify` requires it to equal its regeneration byte for
byte. It says which versions the released commit holds, not that they were approved or tested.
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
SIZING_JSON = "sizing-report.json"
SIZING_MD = "sizing-report.md"
CERT_JSON = "certificate-inventory.json"
CERT_MD = "certificate-inventory.md"
CONTRACTS = "contracts.json"
CONTRACTS_SCHEMA = "beluga-release-contracts/v1"
NOTICE_NAME = "NOTICE"
LICENSE_NAME = "LICENSE"
THIRD_PARTY = "THIRD-PARTY-LICENSES"
# #31: Trivy results of the sast.yml run the release gate verified (artifacts sast-trivy-config / sast-trivy-secrets).
TRIVY_CRITICAL = "trivy-critical.json"
TRIVY_HIGH = "trivy-high.json"
TRIVY_SECRETS = "trivy-secrets.json"
SAST_IDENTITY = "sast-identity.json"
SAST_FILES = (TRIVY_CRITICAL, TRIVY_HIGH, TRIVY_SECRETS, SAST_IDENTITY)
SAST_WORKFLOW = ".github/workflows/sast.yml"
# Scan binding (review M3), from sast.yml's `scan-ref` and Trivy v0.70.0's report fields: Trivy sets ArtifactName to the
# scan target as given (pkg/fanal/artifact/local/fs.go: `cmp.Or(Original, filepath.Clean(rootPath))`). Both config scans
# use `scan-ref: rendered`, which has no `.git`, so their type is `filesystem`. The secret scan uses `scan-ref: .`, the
# checkout root: Trivy switches the type to `repository` when go-git can read the `.git` there, else keeps `filesystem`.
# `Results` is `omitempty` (pkg/types/report.go): config scans emit one Result per scanned config file even with no
# failure, so the key is required there; a clean secret scan has no Result at all, so there it may be absent.
TRIVY_SCAN_BINDING = {
    TRIVY_CRITICAL: ("rendered", {"filesystem"}, True),
    TRIVY_HIGH: ("rendered", {"filesystem"}, True),
    TRIVY_SECRETS: (".", {"repository", "filesystem"}, False),
}
REQUIRED = (MANIFEST, SBOM, INV_JSON, INV_MD, ASSET_JSON, ASSET_MD, SIZING_JSON, SIZING_MD,
            CERT_JSON, CERT_MD, CONTRACTS, NOTICE_NAME, LICENSE_NAME, THIRD_PARTY, *SAST_FILES)
SCHEMA = "beluga-release-evidence/v4"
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


def _trivy_report(directory: Path, name: str) -> dict:
    try:
        report = json.loads((directory / name).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"Trivy report {name} unreadable: {exc}") from exc
    if not isinstance(report, dict) or report.get("SchemaVersion") != 2:
        raise EvidenceError(f"Trivy report {name} is not Trivy JSON SchemaVersion 2")
    artifact_name, artifact_types, results_required = TRIVY_SCAN_BINDING[name]
    if report.get("ArtifactName") != artifact_name or report.get("ArtifactType") not in artifact_types:
        raise EvidenceError(f"Trivy report {name} is not the sast.yml scan of {artifact_name!r} "
                            f"(ArtifactName={report.get('ArtifactName')!r}, ArtifactType={report.get('ArtifactType')!r})")
    if results_required and "Results" not in report:
        raise EvidenceError(f"Trivy report {name} has no Results (a config scan lists every scanned file)")
    results = report.get("Results")
    if "Results" in report and (not isinstance(results, list) or not all(isinstance(r, dict) for r in results)):
        raise EvidenceError(f"Trivy report {name} Results malformed")
    return report


def _findings(report: dict, kind: str, name: str) -> list[dict]:
    out = []
    for result in report.get("Results") or []:
        items = result.get(kind)
        if items is None:
            continue
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise EvidenceError(f"Trivy report {name} {kind} malformed")
        out += [{**item, "_target": result.get("Target")} for item in items]
    return out


def check_security_results(directory: Path, commit: str) -> None:
    """#31: the Trivy reports that gated `commit` are present, parse, and hold nothing that blocks in sast.yml.

    `directory` holds exactly SAST_FILES (anything else there is only rejected by `check_sast_dir`). Blocking, per
    sast.yml: a CRITICAL misconfiguration in the CRITICAL config report (KSV-0041 path-scoped ignore already applied
    by Trivy, so suppressed findings are absent); in the HIGH config report, the HIGH debt ratchet of
    scripts/ci/check-trivy-high-ratchet.py (its frozen baseline digest and new/stale comparison, reused, not
    re-implemented); a HIGH or CRITICAL secret in the secret report. A finding counts unless its `Status` is `PASS`.
    Limit: the ratchet maps a HIGH finding to a workload through the rendered manifests, which the bundle does not
    hold, so any HIGH finding fails here even if a future baseline listed it (today the baseline is empty, #117).
    Each report must also carry the ArtifactName/ArtifactType of its own scan (TRIVY_SCAN_BINDING), so the three files
    cannot be swapped, and the config reports must have `Results`.
    `sast-identity.json` must be exactly {run_id, run_attempt, head_sha, workflow} of a sast.yml run on `commit`."""
    for name in SAST_FILES:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise EvidenceError(f"security result {name} missing (or not a regular file)")
    try:
        identity = json.loads((directory / SAST_IDENTITY).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{SAST_IDENTITY} unreadable: {exc}") from exc
    if not isinstance(identity, dict) or set(identity) != {"run_id", "run_attempt", "head_sha", "workflow"}:
        raise EvidenceError(f"{SAST_IDENTITY} must hold exactly run_id, run_attempt, head_sha and workflow")
    for key in ("run_id", "run_attempt"):
        if type(identity[key]) is not int or identity[key] < 1:
            raise EvidenceError(f"{SAST_IDENTITY} {key} is not a positive integer")
    if identity["workflow"] != SAST_WORKFLOW:
        raise EvidenceError(f"{SAST_IDENTITY} workflow {identity['workflow']!r} is not {SAST_WORKFLOW}")
    if identity["head_sha"] != commit:
        raise EvidenceError(f"{SAST_IDENTITY} head_sha {identity['head_sha']!r} != release commit {commit} "
                            f"(the Trivy results are not those of the released commit)")
    critical = _trivy_report(directory, TRIVY_CRITICAL)
    high = _trivy_report(directory, TRIVY_HIGH)
    secrets = _trivy_report(directory, TRIVY_SECRETS)
    blocking = [(TRIVY_CRITICAL, f) for f in _findings(critical, "Misconfigurations", TRIVY_CRITICAL)
                if f.get("Severity") == "CRITICAL" and f.get("Status") != "PASS"]
    blocking += [(TRIVY_SECRETS, f) for f in _findings(secrets, "Secrets", TRIVY_SECRETS)
                 if f.get("Severity") in {"HIGH", "CRITICAL"}]
    if blocking:
        shown = ", ".join(f"{name}: {f.get('Severity')} {f.get('ID') or f.get('RuleID')} in {f['_target']}"
                          for name, f in blocking[:5])
        raise EvidenceError(f"{len(blocking)} blocking Trivy finding(s): {shown}")
    _findings(high, "Misconfigurations", TRIVY_HIGH)  # shape check
    ratchet = _load("release_trivy_high_ratchet", "scripts/ci/check-trivy-high-ratchet.py")
    try:
        errors = ratchet.compare(high, directory / ".rendered-manifests-not-bundled", ratchet.load_baseline())
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ratchet.yaml.YAMLError) as exc:
        raise EvidenceError(f"{TRIVY_HIGH} fails the HIGH ratchet: a HIGH finding cannot be accepted without the "
                            f"rendered manifests ({exc})") from exc
    if errors:
        raise EvidenceError(f"{TRIVY_HIGH} fails the HIGH ratchet: {'; '.join(errors[:5])}")


def check_sast_dir(directory: Path, commit: str) -> None:
    """Build input / gate hand-off: exactly SAST_FILES, nothing else, passing `check_security_results`."""
    if not directory.is_dir():
        raise EvidenceError(f"security results directory {directory} missing")
    present = {p.name for p in directory.iterdir()}
    if present != set(SAST_FILES):
        raise EvidenceError(f"security results directory must hold exactly {sorted(SAST_FILES)}: "
                            f"missing {sorted(set(SAST_FILES) - present)}, unexpected {sorted(present - set(SAST_FILES))}")
    check_security_results(directory, commit)


def render_sizing(root: Path, report: dict | None = None) -> tuple[str, str]:
    """(sizing-report.json, sizing-report.md) text for the checkout at `root` (renders both charts via helm).

    Same generator functions as `scripts/generate_sizing_report.py`; deterministic (sorted keys, no timestamps).
    """
    sizing_mod = _load("release_sizing_report", "scripts/generate_sizing_report.py")
    if report is None:
        try:
            rendered, profiles = sizing_mod.render_all(root / "scripts" / "common" / "env.sh", root)
        except sizing_mod._inventory.yaml.YAMLError as exc:
            raise EvidenceError(f"sizing report: unparsable YAML: {exc}") from exc
        report = sizing_mod.build_report(rendered, profiles)
    return sizing_mod.serialize(report)


def render_certificate_inventory(root: Path) -> tuple[str, str]:
    """(certificate-inventory.json, certificate-inventory.md) text for the checkout at `root` (helm render + policies).

    Same builder as the `make validate` gate (`scripts/ci/check-certificate-inventory.py`); deterministic.
    """
    cert_mod = _load("release_certificate_inventory", "scripts/ci/check-certificate-inventory.py")
    try:
        return cert_mod.serialize(cert_mod.build_report(cert_mod.render_profiles(root), root))
    except cert_mod.yaml.YAMLError as exc:
        raise EvidenceError(f"certificate inventory: unparsable YAML: {exc}") from exc


def _contract_entry(root: Path, rel: str, kind: str, data_mod, api_mod) -> dict:
    """One contracts.json entry; the file must be readable strict JSON that really is a contract of `kind`."""
    try:
        raw = (root / rel).read_bytes()
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=data_mod.unique_pairs)
        if kind == "data-contract":
            data_mod.text_fields(doc, ("kind", "id", "version"), "contract")
            if doc["kind"] != "DataContract":
                raise ValueError(f"contract.kind: expected DataContract, got {doc['kind']!r}")
            if not re.fullmatch(r"\d+\.\d+\.\d+", doc["version"]):
                raise ValueError(f"contract.version: expected major.minor.patch, got {doc['version']!r}")
            ident, version = doc["id"], doc["version"]
        elif kind == "api-contract":
            api_mod.inventory(doc)  # the drift gate's own profile (OpenAPI or registered JSON Schema)
            info = api_mod.contract_info(doc)
            api_mod.parse_version(info["version"], "info.version")
            ident, version = info["title"], info["version"]
        else:
            data_mod.text_fields(doc, ("$schema", "$id", "title"), "schema")
            ident, version = doc["$id"], None  # a JSON Schema declares no version: none is invented
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise EvidenceError(f"{rel}: unreadable or not a {kind}: {exc}") from exc
    return {"path": rel, "kind": kind, "id": ident, "version": version, "sha256": hashlib.sha256(raw).hexdigest()}


def contract_listing(root: Path) -> str:
    """#78: the `contracts.json` text for the checkout at `root`.

    What counts as a contract comes from the two contract gates themselves: `head_contracts` of
    check-data-contracts.py (data contracts, and no unread JSON), its OTHER_GATE_PATHS (the intake schema) and
    `discover` of check-api-contract-drift.py (API contracts). Every other entry under contracts/ must be a
    `README.md` or an `observed-*.json` drift fixture (neither is a contract, so neither is listed); anything else,
    and any symlink, fails. Files that Git ignores do not count (contract_tree.py). Sorted by path; no timestamp or host data."""
    top = root / "contracts"
    if top.is_symlink() or not top.is_dir():
        raise EvidenceError(f"contracts: {top} is missing, not a directory or a symlink")

    tree = _load("release_contract_tree", "scripts/ci/contract_tree.py")
    try:
        files = tree.files(root)  # the shared listing: Git-ignored files out, symlinks rejected
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"contracts: {exc}") from exc
    for rel in sorted(files):
        if not (root / rel).is_file():
            raise EvidenceError(f"{rel}: not a regular file")
    data_mod = _load("release_data_contracts", "scripts/ci/check-data-contracts.py")
    api_mod = _load("release_api_contracts", "scripts/ci/check-api-contract-drift.py")
    try:
        data = [p.relative_to(root).as_posix() for p in data_mod.head_contracts(root)]
        apis, errors = api_mod.discover(root)
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"contracts: {exc}") from exc
    if errors:
        raise EvidenceError(f"contracts: {'; '.join(errors)}")
    if not data:
        raise EvidenceError("contracts: no data contract (contracts/<name>.json)")
    kinds = {rel: "data-contract" for rel in data}
    kinds.update({declared.relative_to(root).as_posix(): "api-contract" for declared, _, _ in apis})
    kinds.update({p: "json-schema" for p in data_mod.OTHER_GATE_PATHS if not p.endswith("/")})
    for rel in sorted(set(files) - set(kinds)):
        fixture = rel.startswith(data_mod.API_LINK_ROOT) and api_mod.OBSERVED.fullmatch(rel.rsplit("/", 1)[1])
        if not (fixture or rel.rsplit("/", 1)[1] == "README.md"):
            raise EvidenceError(f"{rel}: unclassified file under contracts/ (not a contract, observed-*.json or README.md)")
    entries, seen = [], {}
    for rel in sorted(kinds):
        entry = _contract_entry(root, rel, kinds[rel], data_mod, api_mod)
        if entry["id"] in seen:
            raise EvidenceError(f"duplicate contract id {entry['id']!r}: {seen[entry['id']]} and {rel}")
        seen[entry["id"]] = rel
        entries.append(entry)
    return json.dumps({"schema": CONTRACTS_SCHEMA, "contracts": entries}, ensure_ascii=False, sort_keys=True,
                      indent=2) + "\n"


def check_contract_listing(shipped: Path, root: Path) -> None:
    """#78: the shipped contracts.json must equal its regeneration from `root`, byte for byte."""
    expected = contract_listing(root).encode("utf-8")
    actual = shipped.read_bytes()
    if actual == expected:
        return
    try:
        old = {e["path"]: e for e in json.loads(actual).get("contracts", [])}
        new = {e["path"]: e for e in json.loads(expected)["contracts"]}
        missing, extra = sorted(set(new) - set(old)), sorted(set(old) - set(new))
        differing = sorted(p for p in set(new) & set(old) if new[p] != old[p])
    except (UnicodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError(f"{CONTRACTS} unreadable: {exc!r}") from exc
    raise EvidenceError(f"{CONTRACTS} differs from its regeneration from the checkout (verify from the release commit): "
                        f"missing {missing}, unexpected {extra}, differing {differing}")


def build(out: Path, version: str, commit: str, versions_md: Path, notice: Path, policy: Path,
          rendered: str | None = None, license_file: Path = REPO_ROOT / "LICENSE",
          asset_inventory: dict | None = None, sizing_report: dict | None = None, build_identity: dict | None = None,
          dependency_root: Path = REPO_ROOT, sast_dir: Path | None = None) -> None:
    check_identity(version, commit)
    build_identity = build_identity if build_identity is not None else dict(LOCAL_BUILD)
    check_build(build_identity, version, commit, allow_local=True)
    if sast_dir is None:
        raise EvidenceError("no security results directory given (#31: the Trivy reports that gated the commit)")
    check_sast_dir(sast_dir, commit)
    contracts = contract_listing(dependency_root)
    sbom_mod = _load("release_generate_sbom", "scripts/release/generate_sbom.py")
    inv_mod = _load("release_license_inventory", "scripts/generate_release_license_inventory.py")
    # Gate order matters: any failure aborts before a bundle exists (no partial evidence).
    inventory = inv_mod.build_inventory(versions_md, notice, policy)  # raises on unapproved license
    bom = sbom_mod.build_bom(version, commit, versions_md, policy,
                             rendered if rendered is not None else sbom_mod.render_charts(),
                             dependency_root=dependency_root, build=build_identity)
    tpl_mod = _load("release_third_party_licenses", "scripts/release/third_party_licenses.py")
    third_party = tpl_mod.render_from_root(versions_md.parent, versions_md, notice, policy)
    # Same generator functions as the committed docs/drift gate; renders both charts via helm (CI pin v4.3.3).
    asset_mod = _load("release_asset_inventory", "scripts/generate_platform_asset_inventory.py")
    if asset_inventory is None:
        asset_inventory = asset_mod.build_inventory(versions_md.parent)
    sizing_json, sizing_md = render_sizing(versions_md.parent, sizing_report)
    cert_json, cert_md = render_certificate_inventory(versions_md.parent)
    out.mkdir(parents=True, exist_ok=True)
    (out / NOTICE_NAME).write_bytes(notice.read_bytes())
    (out / LICENSE_NAME).write_bytes(license_file.read_bytes())
    (out / THIRD_PARTY).write_text(third_party, encoding="utf-8")
    (out / SBOM).write_text(json.dumps(bom, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / INV_JSON).write_text(json.dumps(inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / INV_MD).write_text(inv_mod.render_markdown(inventory), encoding="utf-8")
    (out / ASSET_JSON).write_text(json.dumps(asset_inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (out / ASSET_MD).write_text(asset_mod.render_markdown_en(asset_inventory), encoding="utf-8")
    (out / SIZING_JSON).write_text(sizing_json, encoding="utf-8")
    (out / SIZING_MD).write_text(sizing_md, encoding="utf-8")
    (out / CERT_JSON).write_text(cert_json, encoding="utf-8")
    (out / CERT_MD).write_text(cert_md, encoding="utf-8")
    (out / CONTRACTS).write_text(contracts, encoding="utf-8")
    for name in SAST_FILES:  # byte-for-byte: these are the files the sast.yml run uploaded
        (out / name).write_bytes((sast_dir / name).read_bytes())
    (out / MANIFEST).write_text(json.dumps(
        {"schema": SCHEMA, "version": version, "commit": commit, "build": build_identity,
         "sbom": SBOM, "license_inventory": [INV_JSON, INV_MD], "asset_inventory": [ASSET_JSON, ASSET_MD],
         "sizing_report": [SIZING_JSON, SIZING_MD],
         "certificate_inventory": [CERT_JSON, CERT_MD], "security_results": list(SAST_FILES), "contracts": CONTRACTS,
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
    # v1 and v2 bundles (v0.1.0 to the last release before #31) verify with the scripts of their own release
    # commit (verify always needs a checkout of the release commit), so this code accepts only the current schema.
    # The same applies to every v3 bundle (v0.3.0): v4 adds the certificate inventory (#47).
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise EvidenceError("manifest schema mismatch")
    check_identity(str(manifest.get("version")), str(manifest.get("commit")))
    check_build(manifest.get("build"), manifest["version"], manifest["commit"], allow_local_build)
    if expect_commit is not None and manifest["commit"] != expect_commit:
        raise EvidenceError(f"manifest commit {manifest['commit']} != expected {expect_commit}")
    if manifest.get("security_results") != list(SAST_FILES):
        raise EvidenceError(f"manifest security_results must be {list(SAST_FILES)}")
    if manifest.get("sizing_report") != [SIZING_JSON, SIZING_MD]:
        raise EvidenceError(f"manifest sizing_report must be {[SIZING_JSON, SIZING_MD]}")
    if manifest.get("contracts") != CONTRACTS:
        raise EvidenceError(f"manifest contracts must be {CONTRACTS!r}")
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
    # Declared-state only and deterministic, so (unlike the asset inventory) it is regenerated from the checkout.
    try:
        expected_sizing = render_sizing(repo_root)
        shipped_sizing = ((bundle / SIZING_JSON).read_bytes(), (bundle / SIZING_MD).read_bytes())
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"cannot regenerate the sizing report from the checkout: {exc}") from exc
    for name, shipped_bytes, expected_text in ((SIZING_JSON, shipped_sizing[0], expected_sizing[0]),
                                               (SIZING_MD, shipped_sizing[1], expected_sizing[1])):
        if shipped_bytes != expected_text.encode("utf-8"):
            raise EvidenceError(f"{name} differs from its regeneration from the checkout (stale or altered sizing report; verify from the release commit)")
    try:
        expected_certs = render_certificate_inventory(repo_root)
        shipped_certs = ((bundle / CERT_JSON).read_bytes(), (bundle / CERT_MD).read_bytes())
    except EvidenceError:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"cannot regenerate the certificate inventory from the checkout: {exc}") from exc
    for name, shipped_bytes, expected_text in ((CERT_JSON, shipped_certs[0], expected_certs[0]),
                                               (CERT_MD, shipped_certs[1], expected_certs[1])):
        if shipped_bytes != expected_text.encode("utf-8"):
            raise EvidenceError(f"{name} differs from its regeneration from the checkout (stale or altered certificate inventory; verify from the release commit)")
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
    check_component_set(bom, sbom_mod, versions_md, policy, dependency_root)
    # Deterministic and helm-free, so (unlike the asset inventory) it is regenerated from the checkout.
    tpl_mod = _load("release_third_party_licenses", "scripts/release/third_party_licenses.py")
    try:
        expected_tpl = tpl_mod.render_from_root(repo_root, versions_md, notice, policy)
        shipped_tpl = (bundle / THIRD_PARTY).read_bytes()  # bytes: read_text() would normalise CRLF
    except (OSError, UnicodeError, ValueError, KeyError) as exc:
        raise EvidenceError(f"cannot regenerate {THIRD_PARTY} from the checkout: {exc}") from exc
    if shipped_tpl != expected_tpl.encode("utf-8"):
        raise EvidenceError(f"{THIRD_PARTY} differs from its regeneration from the checkout (verify from the release commit)")
    # #31: the shipped Trivy results still parse, block nothing sast.yml blocks, and name the manifest commit.
    check_security_results(bundle, manifest["commit"])
    check_contract_listing(bundle / CONTRACTS, dependency_root)


def _by_source(components: list[dict], source: str) -> dict[str, dict]:
    return {c["bom-ref"]: c for c in components
            if any(p.get("name") == "beluga:source" and p.get("value") == source for p in c.get("properties", []))}


def check_dependency_bindings(bom: dict, sbom_mod, dependency_root: Path, versions_md: Path) -> None:
    """D-UPS-27: the SBOM's lock-file SHA-256 bindings and VERSIONS.md image pins must equal their recomputation
    from the checkout, so the attested SBOM names exactly the dependency set of the release commit."""
    try:
        expected_locks = {c["bom-ref"]: c for c in sbom_mod.lock_file_components(dependency_root, versions_md)}
        expected_images = {c["bom-ref"]: c for c in sbom_mod.versions_image_components(versions_md)}
    except (OSError, UnicodeError, ValueError) as exc:
        raise EvidenceError(f"cannot recompute the dependency bindings from the checkout: {exc}") from exc
    components = sbom_mod.strip_upstream_images(bom["components"])  # annotations: check_component_set
    for label, shipped, expected in (("dependency lock file", _by_source(components, sbom_mod.LOCK_SOURCE),
                                      expected_locks),
                                     ("VERSIONS.md image pin", _by_source(components, sbom_mod.VERSIONS_PIN_SOURCE),
                                      expected_images)):
        missing = sorted(set(expected) - set(shipped))
        extra = sorted(set(shipped) - set(expected))
        changed = sorted(ref for ref in set(expected) & set(shipped) if expected[ref] != shipped[ref])
        if missing or extra or changed:
            raise EvidenceError(f"SBOM {label} bindings do not match the checkout (verify from the release commit): "
                                f"missing {missing}, unexpected {extra}, differing {changed}")


def check_component_set(bom: dict, sbom_mod, versions_md: Path, policy: Path, dependency_root: Path) -> None:
    """#666: the SBOM's components must equal their regeneration from the checkout, one to one and field by field, so
    no component can be added, dropped or altered whatever `beluga:source` it claims (or lacks).

    One exception: which images the charts render is not recomputed (no helm render here), so the set of `image:<ref>`
    references is taken from the SBOM. Each must still be exactly the component the generator makes for that
    reference, including the upstream annotation when the inventory declares it."""
    try:
        shipped = {c["bom-ref"]: c for c in bom["components"]}
        if len(shipped) != len(bom["components"]):
            raise ValueError("duplicate bom-ref")
        rendered = [sbom_mod.rendered_image_component(ref[len("image:"):])
                    for ref in shipped if ref.startswith("image:")]
        if not rendered:
            raise ValueError("no rendered chart image component")
        expected = {c["bom-ref"]: c for c in sbom_mod.assemble_components(rendered, versions_md, policy,
                                                                          dependency_root)}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError(f"cannot regenerate the SBOM components from the checkout: {exc}") from exc
    missing = sorted(set(expected) - set(shipped))
    extra = sorted(set(shipped) - set(expected))
    changed = sorted(ref for ref in set(expected) & set(shipped) if expected[ref] != shipped[ref])
    if missing or extra or changed:
        raise EvidenceError(f"SBOM components do not match the checkout (verify from the release commit): "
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
WORKFLOW_JOBS = {"gate", "release"}
GH_TOKEN_ENV = {"GH_TOKEN": "${{ github.token }}"}
RELEASE_JOB_ENV = {"RELEASE_VERSION", "RELEASE_COMMIT"}
# Exact token stream of the `Verify provenance attestation` script (quotes removed, comments and blank lines dropped):
# no `|| true`, `set +e`, extra command or narrower loop can pass.
VERIFY_TOKENS = ["set", "-euo", "pipefail", "\n", "for", "f", "in", BUNDLE_GLOB, ";", "do", "\n",
                 "gh", "attestation", "verify", "$f", "--repo", "$GITHUB_REPOSITORY",
                 "--signer-workflow", "${GITHUB_REPOSITORY}/.github/workflows/release.yml",
                 "--source-ref", "refs/tags/${RELEASE_VERSION}", "\n", "done"]
OFFLINE_TOKENS = ["make", "release-evidence-verify"]
BUILD_TOKENS = ["make", "release-evidence"]
# #31: the release job takes the Trivy reports only from the gate job's hand-off artifact of this same run.
DOWNLOAD_ACTION = "actions/download-artifact@"
SAST_DOWNLOAD_WITH = {"name": "release-sast-evidence", "path": "sast-evidence"}
SAME_RUN_WORDS = ["python3", "scripts/release/evidence_bundle.py", "same-run", "$d", "dist/evidence"]
# gh release create flags (cli.github.com/manual/gh_release_create); anything else, e.g. --repo, fails closed.
CREATE_BOOL_FLAGS = {"--verify-tag", "--generate-notes", "--draft", "-d", "--prerelease", "-p", "--latest",
                     "--fail-on-no-commits"}
CREATE_VALUE_FLAGS = {"--title", "-t", "--notes", "-n", "--notes-file", "-F", "--target", "--notes-start-tag",
                      "--notes-from-tag", "--discussion-category"}
SHELL_SEPARATORS = {"\n", ";", "&&", "||", "|", "&", "|&", ";;", "(", ")", "`"}
SHELL_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "time"}
SHELL_WRAPPERS = {"sudo", "env", "command", "exec", "builtin", "nohup", "xargs"}
SHELL_ENV_HOOKS = {"BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "PROMPT_COMMAND"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
MENTIONS_DIST = re.compile(r"(?:^|[^A-Za-z0-9_])dist(?:[/=]|$)")
# Text backstop over every run script: release asset writes other than the one `gh release create`.
RELEASE_WRITE_TEXT = re.compile(r"\brelease\s+(?:upload|edit|delete|delete-asset)\b|uploads\.github\.com|/releases\b")
RELEASE_CREATE_TEXT = re.compile(r"\brelease\s+create\b")


def _shell_tokens(script: str) -> list[str]:
    """Shell words of a run script (shlex, POSIX quoting), separators kept as tokens, comments and blank lines dropped.

    `$(` and backticks split into separator tokens, and a quoted word holding a substitution is re-read, so commands
    inside a substitution are seen. Not a full shell parser: heredocs, aliases and eval'd strings are not followed."""
    import shlex
    lex = shlex.shlex(script.replace("\\\n", " "), posix=True, punctuation_chars=True)
    lex.whitespace = " \t\r"
    lex.commenters = ""
    lex.wordchars += "$@%:,+[]{}!^#"
    out: list[str] = []
    comment = False
    try:
        tokens = list(lex)
    except ValueError as exc:  # unclosed quote or escape
        raise EvidenceError(f"cannot read a release workflow run script as shell words: {exc}") from exc
    for token in tokens:
        if comment and token != "\n":
            continue
        comment = False
        if token.startswith("#") and (not out or out[-1] in SHELL_SEPARATORS):
            comment = True
            continue
        if token == "\n" and (not out or out[-1] == "\n"):
            continue
        out.append(token)
        for marker in ("$(", "`"):
            if marker in token and token != marker:
                out += ["\n", *_shell_tokens(token.split(marker, 1)[1].replace("`", " ")), "\n"]
    while out and out[-1] == "\n":
        out.pop()
    return out


def _shell_commands(script: str) -> list[list[str]]:
    """Simple commands of a run script: words between separators, minus leading keywords, assignments and wrappers."""
    commands, words = [], []
    for token in _shell_tokens(script) + ["\n"]:
        if token not in SHELL_SEPARATORS:
            words.append(token)
            continue
        while words and (words[0] in SHELL_KEYWORDS or words[0] in SHELL_WRAPPERS or ASSIGNMENT.match(words[0])):
            wrapper = words.pop(0) in SHELL_WRAPPERS
            while wrapper and words and words[0].startswith("-"):
                words.pop(0)
        if words:
            commands.append(words)
        words = []
    return commands


def _create_positionals(words: list[str], path: Path) -> list[str]:
    positional, i = [], 3
    while i < len(words):
        word = words[i]
        flag = word.split("=", 1)[0]
        if word.startswith("-") and flag in CREATE_BOOL_FLAGS:
            i += 1
        elif word.startswith("-") and flag in CREATE_VALUE_FLAGS:
            i += 1 if "=" in word else 2
        elif word.startswith("-"):
            raise EvidenceError(f"{path}: `gh release create` flag {word!r} is not allowed (D-UPS-27)")
        else:
            positional.append(word)
            i += 1
    return positional


def check_release_workflow(path: Path = REPO_ROOT / RELEASE_WORKFLOW) -> None:
    """D-UPS-27: the release publishes exactly the attested, verified bundle and nothing else.

    Structural rules on `.github/workflows/release.yml` (YAML, run scripts read as shell words):
      * jobs are exactly `gate` and `release`; no `defaults`, no shell start-up hook (`BASH_ENV`, ...) in any `env`,
        and no release-job run script touches `GITHUB_ENV`/`GITHUB_PATH` (a later step's shell or `gh` could change);
      * in the release job, the offline verify (`make release-evidence-verify`), the attest step, the attestation
        verify step and the publish step are consecutive in that order and the publish step is last, so no step can
        rewrite `dist/evidence` between the offline verify and the publish;
      * none of those four steps has `if`, `continue-on-error`, `working-directory`, `shell` or other keys;
      * (#31) exactly one release-job step downloads an artifact: `actions/download-artifact` with `with` exactly
        `name: release-sast-evidence`, `path: sast-evidence` (no `run-id`/`github-token`: only this run's gate
        hand-off, no extra token), and no `if`/`continue-on-error`; it runs before the one evidence build step
        (`make release-evidence`, run only before the offline verify), so the bundled Trivy reports are in place;
      * the attest step's `with` is exactly `subject-path: dist/evidence/*` (no `push-to-registry`, no second subject);
      * the verify step's script is exactly `set -euo pipefail` and the `gh attestation verify "$f"` loop over
        `dist/evidence/*` (no `|| true`, `set +e` or extra command), with only `GH_TOKEN` in its `env`;
      * the publish script runs `gh release create` once, with positional arguments exactly `"$RELEASE_VERSION"`
        and `dist/evidence/*` and only known flags (no `--repo`); no other word in it names `dist` except the
        `evidence_bundle.py same-run` comparison, and it does not change directory;
      * no run script anywhere in the workflow uploads, edits or deletes release assets (`gh release upload|edit|
        delete|delete-asset`, `gh api` on releases, `uploads.github.com`), runs a second `gh release create`, or uses
        a release or github-script action;
      * every job and step key is lower-case (GitHub reads keys case-insensitively, this check compares them
        exactly, so `Container:` or `Uses:` could otherwise slip past), and `uses:` values are stripped of
        surrounding whitespace before they are compared;
      * the release job has no job-level `container:` or `services:` (its steps, or containers beside them, would run
        an image this check does not read), no step with a `shell:` other than `bash` (only bash scripts are read as
        shell words), no local action (`uses: ./...`) and no Docker action (`uses: docker://...`), whose code this
        check does not read.
    Limits: static reading only. Deliberately obfuscated commands are not resolved: a command held in a
    variable combined with a quoted fragment (`G=gh; $G release "up"load`), `eval`, base64 or a script file. Local
    actions and non-bash steps in the gate job are not inspected. The run-time `same-run` comparison runs only when
    the release already exists; if the assets differ it fails the job but removes nothing. The owner accepted these
    limits on 2026-12-28 (#666). The check is deliberately strict: a new release-job `env` key, a step after the publish step or `timeout-minutes` on one of the four guarded steps fails it, so a legitimate change to
    those parts of release.yml updates this checker in the same PR."""
    try:
        import yaml
    except ImportError as exc:
        raise EvidenceError("PyYAML is required to check the release workflow") from exc
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = doc["jobs"]
        job = jobs["release"]
        steps = job["steps"]
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise EvidenceError(f"cannot read the release job steps from {path}: {exc!r}") from exc
    if not isinstance(jobs, dict) or set(jobs) != WORKFLOW_JOBS:
        raise EvidenceError(f"{path}: jobs must be exactly {sorted(WORKFLOW_JOBS)} (got {sorted(map(str, jobs))}); "
                            f"another job could publish release assets (D-UPS-27)")
    all_steps = []
    for name, body in jobs.items():
        if not isinstance(body, dict) or not isinstance(body.get("steps"), list) \
                or not all(isinstance(step, dict) for step in body["steps"]):
            raise EvidenceError(f"{path}: job {name!r} steps malformed")
        all_steps += [(name, step) for step in body["steps"]]
    if not isinstance(job, dict) or not isinstance(steps, list):
        raise EvidenceError(f"{path}: release job steps malformed")

    def runs(step: dict) -> str:
        return step.get("run") if isinstance(step.get("run"), str) else ""

    def uses_of(step: dict) -> str:
        return str(step.get("uses", "")).strip()

    for name, body in jobs.items():
        for where, what in [(body, f"job {name!r}"), *((step, f"a step of job {name!r}") for step in body["steps"])]:
            mixed = sorted(key for key in map(str, where) if key != key.lower())
            if mixed:
                raise EvidenceError(f"{path}: {what} has non-lower-case key(s) {mixed}; GitHub reads keys "
                                    f"case-insensitively but this check compares them exactly (D-UPS-27)")

    for where in (doc, job):
        if "defaults" in where:
            raise EvidenceError(f"{path}: `defaults` would change every run step's shell or directory (D-UPS-27)")
    envs = [doc.get("env"), *(body.get("env") for body in jobs.values()), *(step.get("env") for _, step in all_steps)]
    for env in envs:
        if env is not None and not isinstance(env, dict):
            raise EvidenceError(f"{path}: an `env` map is malformed")
        hooks = SHELL_ENV_HOOKS & set(map(str, env or {}))
        if hooks:
            raise EvidenceError(f"{path}: `env` sets shell start-up hook {sorted(hooks)} (D-UPS-27)")
    for key in ("container", "services"):
        if key in job:
            raise EvidenceError(f"{path}: the release job must not set a job-level `{key}:`; it would run an image "
                                f"this check does not read (D-UPS-27)")
    for step in steps:
        if "shell" in step and step.get("shell") != "bash":
            raise EvidenceError(f"{path}: release step {step.get('name')!r} uses `shell: {step.get('shell')}`; only "
                                f"bash run scripts are read as shell words (D-UPS-27)")
        if uses_of(step).startswith("./"):
            raise EvidenceError(f"{path}: release step {step.get('name')!r} uses local action {step.get('uses')!r}, "
                                f"whose code this check does not read (D-UPS-27)")
        if uses_of(step).lower().startswith("docker://"):
            raise EvidenceError(f"{path}: release step {step.get('name')!r} uses Docker action {step.get('uses')!r}, "
                                f"whose image this check does not read (D-UPS-27)")
    if not set(map(str, job.get("env") or {})) <= RELEASE_JOB_ENV:
        raise EvidenceError(f"{path}: release job `env` may only set {sorted(RELEASE_JOB_ENV)} (D-UPS-27)")
    for step in steps:
        if re.search(r"GITHUB_(?:ENV|PATH)\b", runs(step)):
            raise EvidenceError(f"{path}: release step {step.get('name')!r} writes GITHUB_ENV/GITHUB_PATH, which could "
                                f"change a later step's shell or `gh` (D-UPS-27)")

    # Workflow-wide: the one `gh release create` is the only release write.
    creates = []
    for job_name, step in all_steps:
        uses = uses_of(step).lower()
        if "release" in uses.split("@")[0] or uses.startswith("actions/github-script@"):
            raise EvidenceError(f"{path}: action {step.get('uses')!r} could publish release assets (D-UPS-27)")
        script = runs(step)
        if RELEASE_WRITE_TEXT.search(script):
            raise EvidenceError(f"{path}: step {step.get('name')!r} writes release assets outside the publish "
                                f"of {BUNDLE_GLOB} (D-UPS-27)")
        creates += [(job_name, step)] * len(RELEASE_CREATE_TEXT.findall(script))
        for words in _shell_commands(script):
            if words[0] != "gh" or len(words) < 2:
                continue
            if words[1] == "release" and (len(words) < 3 or words[2] not in {"view", "download", "create"}):
                raise EvidenceError(f"{path}: step {step.get('name')!r} runs `{' '.join(words[:3])}`; only "
                                    f"`gh release create` of {BUNDLE_GLOB} may write the release (D-UPS-27)")
            if words[1] == "api" and any(re.search(r"releases|uploads|^-X$|^--method|^-[fF]$|^--(?:raw-)?field|"
                                                   r"^--input", word) for word in words[2:]):
                raise EvidenceError(f"{path}: step {step.get('name')!r} runs a writing or release `gh api` call "
                                    f"(D-UPS-27)")

    # Release job: offline verify -> attest -> attestation verify -> publish, consecutive, publish last.
    attest = [i for i, step in enumerate(steps) if uses_of(step).startswith(ATTEST_ACTION)]
    if len(attest) != 1:
        raise EvidenceError(f"{path}: release job needs exactly one {ATTEST_ACTION} step, found {len(attest)}")
    a = attest[0]
    offline = [i for i, step in enumerate(steps) if "release-evidence-verify" in runs(step)]
    if len(offline) != 1 or offline[0] > a:
        raise EvidenceError(f"{path}: the offline evidence verify must run once, before the attestation (D-UPS-27)")
    if offline[0] != a - 1:
        raise EvidenceError(f"{path}: no step may run between the offline evidence verify and the attestation; it "
                            f"could rewrite {BUNDLE_GLOB} after it was checked (D-UPS-27)")
    if len(steps) != a + 3:
        raise EvidenceError(f"{path}: the attestation must be followed by exactly the attestation verify step and the "
                            f"publish step, and the publish step must be last (D-UPS-27)")
    off_step, attest_step, verify_step, publish_step = steps[a - 1:a + 3]

    # #31: download of the gate's Trivy hand-off -> evidence build -> offline verify.
    builds = [i for i, step in enumerate(steps) if _shell_tokens(runs(step)) == BUILD_TOKENS]
    if len(builds) != 1 or builds[0] > offline[0]:
        raise EvidenceError(f"{path}: the release job must run `make release-evidence` exactly once, before the "
                            f"offline evidence verify (#31)")
    downloads = [i for i, step in enumerate(steps) if uses_of(step).lower().startswith(DOWNLOAD_ACTION)]
    if len(downloads) != 1 or downloads[0] > builds[0]:
        raise EvidenceError(f"{path}: the release job must download the gate's Trivy reports ({DOWNLOAD_ACTION}) "
                            f"exactly once, before `make release-evidence` (#31)")
    download_step = steps[downloads[0]]
    extra_keys = set(map(str, download_step)) - {"name", "id", "uses", "with"}
    if extra_keys or download_step.get("with") != SAST_DOWNLOAD_WITH:
        raise EvidenceError(f"{path}: the Trivy report download must set only `with: {SAST_DOWNLOAD_WITH}` (no "
                            f"run-id, token, `if` or `continue-on-error`) (#31)")

    def keys(step: dict, allowed: set[str], what: str) -> None:
        extra = set(map(str, step)) - allowed
        if extra:
            raise EvidenceError(f"{path}: the {what} step must not set {sorted(extra)} (`if`/`continue-on-error` "
                                f"could skip or ignore it) (D-UPS-27)")
    keys(off_step, {"name", "id", "run"}, "offline evidence verify")
    keys(attest_step, {"name", "id", "uses", "with"}, "attestation")
    keys(verify_step, {"name", "id", "env", "run"}, "attestation verify")
    keys(publish_step, {"name", "id", "env", "run"}, "publish")
    if _shell_tokens(runs(off_step)) != OFFLINE_TOKENS:
        raise EvidenceError(f"{path}: the offline verify step must run only `make release-evidence-verify` (D-UPS-27)")
    with_ = attest_step.get("with")
    if with_ != {"subject-path": BUNDLE_GLOB}:
        raise EvidenceError(f"{path}: the attestation `with` must be exactly `subject-path: {BUNDLE_GLOB}` so "
                            f"SHA256SUMS and every published file are its subjects (got {with_!r}) (D-UPS-27)")
    if verify_step.get("env") != GH_TOKEN_ENV or _shell_tokens(runs(verify_step)) != VERIFY_TOKENS:
        raise EvidenceError(f"{path}: after the attestation a step must run exactly `set -euo pipefail` and "
                            f"`gh attestation verify \"$f\"` for every `{BUNDLE_GLOB}` file, with no error suppression "
                            f"(D-UPS-27)")
    if publish_step.get("env") != GH_TOKEN_ENV:
        raise EvidenceError(f"{path}: the publish step `env` must be exactly GH_TOKEN (D-UPS-27)")
    if len(creates) != 1 or creates[0][1] is not publish_step:
        raise EvidenceError(f"{path}: the workflow must run `gh release create` exactly once, in the last release "
                            f"step (found {len(creates)}) (D-UPS-27)")
    commands = _shell_commands(runs(publish_step))
    create = [words for words in commands if words[:3] == ["gh", "release", "create"]]
    if len(create) != 1 or _create_positionals(create[0], path) != ["$RELEASE_VERSION", BUNDLE_GLOB]:
        raise EvidenceError(f"{path}: the release must publish exactly `\"$RELEASE_VERSION\" {BUNDLE_GLOB}` with "
                            f"`gh release create` (D-UPS-27)")
    for words in commands:
        if words[0] in {"cd", "pushd", "popd"}:
            raise EvidenceError(f"{path}: the publish step must not change directory (D-UPS-27)")
        if words is not create[0] and words != SAME_RUN_WORDS and any(MENTIONS_DIST.search(w) for w in words):
            raise EvidenceError(f"{path}: publish step command `{' '.join(words)}` names `dist`; only the publish of "
                                f"{BUNDLE_GLOB} and the same-run comparison may (D-UPS-27)")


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
    b.add_argument("--sast-dir", required=True, type=Path,
                   help=f"#31: directory holding exactly {', '.join(SAST_FILES)} of the verified sast.yml run")
    c = sub.add_parser("check-sast", help="#31: check the Trivy reports + identity of the verified sast.yml run")
    c.add_argument("sast_dir", type=Path)
    c.add_argument("--commit", required=True)
    v = sub.add_parser("verify")
    v.add_argument("bundle", type=Path)
    v.add_argument("--expect-commit")
    v.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="checkout of the release commit (default: this repo)")
    v.add_argument("--allow-local-build", action="store_true", help="accept a dry-run bundle (builder: local)")
    v.add_argument("--dependency-root", type=Path,
                   help="tree whose dependency lock files the SBOM must bind (D-UPS-27) and whose contracts/ "
                        "contracts.json must list (#78); default: --repo-root")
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
                  args.rendered.read_text(encoding="utf-8") if args.rendered else None, build_identity=identity,
                  sast_dir=args.sast_dir)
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
        elif args.cmd == "check-sast":
            if not COMMIT_RE.fullmatch(args.commit):
                raise EvidenceError(f"commit {args.commit!r} is not a 40-hex sha")
            check_sast_dir(args.sast_dir, args.commit)
            print(f"security results PASS ({args.sast_dir})")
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
