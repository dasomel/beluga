#!/usr/bin/env python3
"""Generate a CycloneDX 1.5 JSON SBOM for a Beluga release (Issue #100).

Scope covers VERSIONS.md, rendered chart images, and repository-pinned build/runtime
inputs: the upstream artifact lock, the runtime Python locks, the CI Python locks
(requirements-ci.txt, requirements-dbt-ci.txt), the Flink connector jars and the Beluga Manager
npm production dependencies (manager/package-lock.json, same selection as THIRD-PARTY-LICENSES)
and the Vagrant box (configs/cluster.env BOX_NAME/BOX_VERSION/BOX_URL, one component per provider
.box file with the SHA-256 from the upstream lock; D-UPS-13, fails closed when the box is unpinned).
It does not scan image contents (transitive packages) and leaves out npm dev dependencies and
requirements-research.txt (not release inputs). Hashes and artifact versions come from
repository lock/source files; Python and npm purls are deterministically derived from locked
names and versions. Images pinned by digest carry `beluga:image-digest` and that digest as a SHA-256 hash.
D-UPS-27 (#103 criterion 5) links the release to the exact dependency set: every dependency lock file (the set the
quarantine gate scans, plus the image locks bootstrap-upstream-images.yaml and VERSIONS.md) is a `file` component
bound by its SHA-256 (`beluga:source: dependency-lock`), and every VERSIONS.md image pin is a `container` component
(`beluga:source: VERSIONS.md#image-pins`) with its digest as a SHA-256 hash; tag-only images are listed as
`beluga:image-pinning: tag-only` without a hash. evidence_bundle.py verify recomputes both from the checkout.
#666: every image declared by a locked upstream artifact (the reviewed inventory bootstrap-upstream-images.yaml,
entries with `overridden_by` left out) is a `container` component `upstream-image:<ref>`, or an annotation on the
container component with the same reference, naming the artifacts in `beluga:upstream-declared-by`. A declaration is
not evidence of deployment. verify regenerates the whole component list (except which images the charts render) and
requires equality.
Metadata carries the generator (`metadata.tools`), the source commit and the build identity
(`beluga:build-*`: GitHub Actions run id, workflow ref, repository, runner; or `local`).
No timestamp by default (determinism; the attestation carries the signing time) and no supplier
(no repository source, #100 D8). Fail closed on malformed or empty inputs.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[2]
CHARTS = ("gitops/charts/beluga-platform", "gitops/charts/beluga-data")
UPSTREAM_LOCK = "configs/upstream-artifacts.sha256"
PYLOCK_DIR = "gitops/charts/beluga-data/files/pylock"
CI_REQUIREMENTS = "requirements-ci.txt"
DBT_CI_REQUIREMENTS = "requirements-dbt-ci.txt"
MANAGER_LOCK = "manager/package-lock.json"
NPM_REGISTRY = "https://registry.npmjs.org/"
FLINK_DOCKERFILE = "images/flink/Dockerfile"
CLUSTER_ENV = "configs/cluster.env"
IMAGE_RE = re.compile(r"^\s*-?\s*image:\s*[\"']?([^\"'\s#]+)", re.MULTILINE)
SPEC_VERSION = "1.5"


class SbomError(ValueError):
    pass


def _load_license_policy():
    path = REPO_ROOT / "scripts/ci/check-license-policy.py"
    spec = importlib.util.spec_from_file_location("check_license_policy", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_charts(charts=CHARTS, root: Path = REPO_ROOT) -> str:
    out = []
    for chart in charts:
        try:
            proc = subprocess.run(["helm", "template", str(root / chart)], capture_output=True,
                                  text=True, check=False)
        except OSError as exc:
            raise SbomError(f"cannot run helm: {exc}") from exc
        if proc.returncode != 0:
            raise SbomError(f"helm template {chart} failed: {proc.stderr.strip()}")
        out.append(proc.stdout)
    return "\n---\n".join(out)


def split_image(ref: str) -> tuple[str, str]:
    """Return (name, version) where version is the tag or the sha256 digest."""
    if "@" in ref:
        name, version = ref.split("@", 1)
        name = name.rsplit(":", 1)[0] if ":" in name.rsplit("/", 1)[-1] else name
    else:
        last = ref.rsplit("/", 1)[-1]
        if ":" not in last:
            raise SbomError(f"image reference without tag or digest: {ref!r}")
        name, version = ref.rsplit(":", 1)
    if not name or not version or "{{" in ref:
        raise SbomError(f"unresolvable image reference: {ref!r}")
    return name, version


def image_components(rendered: str) -> list[dict]:
    refs = sorted(set(IMAGE_RE.findall(rendered)))
    if not refs:
        raise SbomError("no container images found in rendered charts")
    return [rendered_image_component(ref) for ref in refs]


def rendered_image_component(ref: str) -> dict:
    """The component of one image reference of the rendered charts."""
    name, version = split_image(ref)
    props = [{"name": "beluga:image-reference", "value": ref}]
    digest = image_digest(ref)
    if digest:
        # #10 3.2: the digest the chart pins (index digest for multi-arch images), i.e. what is deployed.
        props.append({"name": "beluga:image-digest", "value": digest})
    props.append({"name": "beluga:source", "value": "helm-template"})
    comp = {"type": "container", "bom-ref": f"image:{ref}", "name": name, "version": version, "properties": props}
    if digest:
        comp["hashes"] = [{"alg": "SHA-256", "content": digest.split(":", 1)[1]}]
    return comp


DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")


def image_digest(ref: str) -> str | None:
    """The pinned `@sha256:` digest of an image reference, or None when pinned by tag only."""
    if "@" not in ref:
        return None
    digest = ref.split("@", 1)[1]
    if not DIGEST_RE.fullmatch(digest):
        raise SbomError(f"image reference with a malformed digest: {ref!r}")
    return digest


def versions_components(versions_md: Path, policy_yaml: Path) -> list[dict]:
    lp = _load_license_policy()
    approved, marker = lp.load_policy(policy_yaml)
    rows = lp.parse_versions_md(versions_md)
    if not rows:
        raise SbomError(f"no component rows parsed from {versions_md}")
    comps = []
    for idx, (name, version, image, license_cell) in enumerate(rows):
        comp = {"type": "application", "bom-ref": f"versions-md:{idx}:{name}", "name": name,
                "properties": [{"name": "beluga:image-or-chart", "value": image},
                               {"name": "beluga:source", "value": "VERSIONS.md"}]}
        if version and version != "-":
            comp["version"] = version
        if not license_cell.startswith(marker):
            # License names are declared prose (not always SPDX ids), so use `name`.
            comp["licenses"] = [{"license": {"name": lp.normalize_license_part(part)}}
                                for part in license_cell.split(" / ")]
        comps.append(comp)
    return comps


def _load_upstream_gate():
    path = REPO_ROOT / "scripts/ci/check-upstream-artifacts.py"
    spec = importlib.util.spec_from_file_location("check_upstream_artifacts", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upstream_components(path: Path) -> list[dict]:
    """Parse the lock with the gate's own load_lock, so the SBOM and the gate share one grammar."""
    try:
        locked = _load_upstream_gate().load_lock(path)
    except (OSError, ValueError) as exc:
        raise SbomError(str(exc)) from exc
    comps = []
    for url, digest in sorted(locked.items()):
        if url.endswith(".box"):
            continue  # Vagrant box files: vagrant_box_components (named and versioned from the box pin)
        from urllib.parse import urlparse
        parts = [part for part in urlparse(url).path.split("/") if part]
        filename = parts[-1]
        tag = None
        for index, part in enumerate(parts[:-1]):
            if part == "download" and index + 1 < len(parts) - 1:
                candidate = parts[index + 1]
                if re.fullmatch(r"(?:v)?\d+\.\d+\.\d+(?:[+.-][A-Za-z0-9.]+)?", candidate):
                    tag = candidate
            if re.fullmatch(r"(?:v)?\d+\.\d+\.\d+(?:[+.-][A-Za-z0-9.]+)?", part):
                tag = part
        clean = re.sub(r"\.(?:tar\.gz|tgz|yaml|yml|sh)$", "", filename)
        version_match = re.search(r"(?:^|-)v?(\d+\.\d+\.\d+(?:\+[A-Za-z0-9.]+)?)", clean)
        version = (tag or (version_match.group(1) if version_match else None))
        if version and version.startswith("v"):
            version = version[1:]
        name = re.sub(r"(?:^|-)v?\d+\.\d+\.\d+(?:\+[A-Za-z0-9.]+)?(?:-[^-]+)*$", "", clean)
        if name.lower() in {"", "install", "manifest", "crds"}:
            owner_repo = None
            if "github.com" in urlparse(url).netloc or "githubusercontent.com" in urlparse(url).netloc:
                try:
                    owner_repo = f"{parts[0]}/{parts[1]}"
                except IndexError:
                    pass
            if not owner_repo:
                raise SbomError(f"cannot derive unambiguous artifact name from locked URL: {url}")
            name = f"{owner_repo}/{filename}"
        if not name or not version:
            raise SbomError(f"cannot derive stated artifact name/version from locked URL: {url}")
        ref = f"upstream:{url}"
        comps.append({"type": "file", "bom-ref": ref, "name": name, "version": version,
                      "scope": "required", "hashes": [{"alg": "SHA-256", "content": digest}],
                      "externalReferences": [{"type": "distribution", "url": url}],
                      "properties": [{"name": "beluga:scope", "value": "release"},
                                     {"name": "beluga:source", "value": UPSTREAM_LOCK}]})
    if not comps:
        raise SbomError(f"empty lock file: {path}")
    return comps


REQ_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)(\[[^]]+\])?==([^\s;\\#]+)(?:\s*;([^\\#]+?))?(?:\s*\\)?$")
HASH_LINE = re.compile(r"^--hash=sha256:([0-9a-f]{64})(?:\s*\\)?$")


def python_lock_components(path: Path, source: str, scope: str) -> list[dict]:
    entries = []
    current = None
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if current and current["continued"] and (not line or line.startswith("#")):
            raise SbomError(f"{path}:{number}: dangling requirement continuation")
        if not line or line.startswith("#"):
            continue
        # pip recognizes an inline comment after whitespace; unspaced # remains invalid.
        line = re.sub(r"\s+#.*$", "", line).rstrip()
        match = REQ_LINE.fullmatch(line)
        if match:
            if current:
                if current["continued"]:
                    raise SbomError(f"{path}:{number}: dangling requirement continuation")
                entries.append(current)
            extras = sorted(match.group(2)[1:-1].split(",")) if match.group(2) else []
            marker = match.group(4).strip() if match.group(4) else None
            current = {"name": match.group(1), "version": match.group(3), "hashes": [], "extras": extras,
                       "marker": marker,
                       "continued": line.endswith("\\")}
            continue
        hash_match = HASH_LINE.fullmatch(line)
        if hash_match and current and current["continued"]:
            current["hashes"].append(hash_match.group(1))
            current["continued"] = line.endswith("\\")
            continue
        raise SbomError(f"{path}:{number}: malformed hashed requirement line: {line!r}")
    if current:
        if current["continued"]:
            raise SbomError(f"{path}: dangling requirement continuation")
        entries.append(current)
    if not entries:
        raise SbomError(f"empty Python lock: {path}")
    comps = []
    seen = set()
    for entry in entries:
        if not entry["hashes"]:
            raise SbomError(f"{path}: missing SHA-256 hash for {entry['name']}=={entry['version']}")
        if len(entry["hashes"]) != len(set(entry["hashes"])):
            raise SbomError(f"{path}: duplicate SHA-256 hash for {entry['name']}=={entry['version']}")
        normalized = re.sub(r"[-_.]+", "-", entry["name"]).lower()
        ref = f"pypi:{normalized}@{entry['version']}:{source}"
        if ref in seen:
            raise SbomError(f"{path}: duplicate requirement {entry['name']}=={entry['version']}")
        seen.add(ref)
        comp = {"type": "library", "bom-ref": ref, "name": entry["name"], "version": entry["version"],
                      "scope": "required", "purl": f"pkg:pypi/{normalized}@{entry['version']}",
                      "hashes": [{"alg": "SHA-256", "content": h} for h in sorted(entry["hashes"])],
                      "properties": [{"name": "beluga:scope", "value": scope},
                                     {"name": "beluga:source", "value": source}]}
        if entry["extras"]:
            comp["properties"].append({"name": "beluga:extras", "value": ",".join(entry["extras"])})
        if entry["marker"]:
            comp["properties"].append({"name": "beluga:marker", "value": entry["marker"]})
        comps.append(comp)
    return comps


def _load_third_party_licenses():
    path = REPO_ROOT / "scripts/release/third_party_licenses.py"
    spec = importlib.util.spec_from_file_location("release_third_party_licenses_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SRI_SHA512 = re.compile(r"sha512-([A-Za-z0-9+/]{86}==)")


def _npm_sha512(key: str, integrity) -> list[dict]:
    """SRI `sha512-<base64>` (one or more, space separated) to CycloneDX SHA-512 hex; anything else fails."""
    if not isinstance(integrity, str) or not integrity.strip():
        raise SbomError(f"npm lock entry {key!r} has no integrity")
    hashes = set()
    for token in integrity.split():
        match = SRI_SHA512.fullmatch(token)
        if not match:
            raise SbomError(f"npm lock entry {key!r} has a non-sha512 integrity: {token!r}")
        raw = base64.b64decode(match.group(1), validate=True)
        if base64.b64encode(raw).decode("ascii") != match.group(1):  # non-zero padding bits
            raise SbomError(f"npm lock entry {key!r} has a non-canonical sha512 integrity: {token!r}")
        hashes.add(raw.hex())
    return [{"alg": "SHA-512", "content": h} for h in sorted(hashes)]


def _npm_purl(name: str, version: str) -> str:
    """purl-spec npm type: the namespace and name are lowercased (the component `name` keeps its case)."""
    name = name.lower()
    if name.startswith("@"):
        scope, _, bare = name[1:].partition("/")
        return f"pkg:npm/%40{quote(scope, safe='.-_~')}/{quote(bare, safe='.-_~')}@{quote(version, safe='.-_~')}"
    return f"pkg:npm/{quote(name, safe='.-_~')}@{quote(version, safe='.-_~')}"


NPM_NAME = re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9._~-]+")


def npm_lock_components(path: Path) -> list[dict]:
    """Beluga Manager npm production dependencies, selected by third_party_licenses' shared rule."""
    try:
        entries = list(_load_third_party_licenses().manager_production_entries(path))
    except ValueError as exc:
        raise SbomError(str(exc)) from exc
    comps = []
    for key, data in entries:
        # npm aliases record the real package in `name`; otherwise the name is the last path segment.
        name = data.get("name", key.rsplit("node_modules/", 1)[-1])
        if not isinstance(name, str) or not NPM_NAME.fullmatch(name):
            raise SbomError(f"npm lock entry {key!r} has an invalid package name: {name!r}")
        version = data.get("version")
        if not isinstance(version, str) or not version.strip():
            raise SbomError(f"npm lock entry {key!r} has no version")
        resolved = data.get("resolved")
        if not isinstance(resolved, str) or not resolved.startswith(NPM_REGISTRY):
            raise SbomError(f"npm lock entry {key!r} is not resolved from {NPM_REGISTRY}: {resolved!r}")
        comps.append({"type": "library", "bom-ref": f"npm:{key}", "name": name, "version": version,
                      # devOptional: a dev dependency that is also an optional dependency of a non-dev
                      # package, so optional outside dev installs (still selected, as in the license gate).
                      "scope": ("optional" if data.get("optional") is True or data.get("devOptional") is True
                                else "required"),
                      "purl": _npm_purl(name, version), "hashes": _npm_sha512(key, data.get("integrity")),
                      "externalReferences": [{"type": "distribution", "url": resolved}],
                      "properties": [{"name": "beluga:scope", "value": "manager-runtime"},
                                     {"name": "beluga:source", "value": MANAGER_LOCK}]})
    if not comps:
        raise SbomError(f"no npm production dependencies in {path}")
    return comps


def _load_verified_downloads():
    path = REPO_ROOT / "scripts/ci/dockerfile_verified_downloads.py"
    spec = importlib.util.spec_from_file_location("dockerfile_verified_downloads_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def flink_jar_components(path: Path) -> list[dict]:
    """Flink connector jars from the image's verified-download RUN (D-UPS-14 shared parser; the host and file
    allowlists are the gate's job, so they are not applied here)."""
    report = _load_verified_downloads().check_dockerfile(path.read_text(encoding="utf-8"), allowed_hosts=None,
                                                       file_allowlist=False)
    codes = {finding.code for finding in report.findings}
    detail = "; ".join(str(finding) for finding in report.findings)
    if "duplicate-hash" in codes:
        raise SbomError(f"{path}: duplicate Flink jar hash ({detail})")
    if report.findings:
        raise SbomError(f"{path}: Flink jar URL/output/hash mismatch ({detail})")
    downloads = [(d.output, d.url) for run in report.runs for d in run.downloads]
    hash_by_name = report.hash_by_output()
    if len(downloads) != 4 or len(hash_by_name) != 4:
        raise SbomError(f"{path}: expected exactly four Flink jar downloads and SHA-256 entries")
    comps = []
    for output_path, url in downloads:
        filename = url.rsplit("/", 1)[-1]
        if output_path != f"/opt/flink/lib/{filename}":
            raise SbomError(f"{path}: Flink jar URL/output/hash mismatch for {filename}")
        pieces = url.split("/")
        name, version = filename[:-4], pieces[-2]
        # Maven filenames repeat the version; trim it to the artifact name where possible.
        suffix = "-" + version
        if name.endswith(suffix):
            name = name[:-len(suffix)]
        comps.append({"type": "library", "bom-ref": f"flink-jar:{url}", "name": name, "version": version,
                      "scope": "required", "hashes": [{"alg": "SHA-256", "content": hash_by_name[output_path]}],
                      "externalReferences": [{"type": "distribution", "url": url}],
                      "properties": [{"name": "beluga:scope", "value": "release"},
                                     {"name": "beluga:source", "value": FLINK_DOCKERFILE}]})
    return comps


def _load_box_pin():
    path = REPO_ROOT / "scripts/cluster/vagrant-box-pin.py"
    spec = importlib.util.spec_from_file_location("vagrant_box_pin_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def vagrant_box_components(root: Path = REPO_ROOT) -> list[dict]:
    """D-UPS-13: the Vagrant box from the same pin the Vagrantfile uses (cluster.env + upstream lock).

    One component per locked provider .box file; the default provider (VAGRANT_PROVIDER) is required,
    other providers are optional. The box's contents (the OS packages inside the image) are not inventoried.
    """
    try:
        pin = _load_box_pin().load_pin(root)
    except (OSError, ValueError) as exc:
        raise SbomError(f"Vagrant box is not pinned: {exc}") from exc
    comps = []
    for box in pin.files:
        comps.append({"type": "file", "bom-ref": f"vagrant-box:{pin.name}@{pin.version}:{box.provider}/{box.arch}",
                      "name": pin.name, "version": pin.version,
                      "scope": "required" if box.provider == pin.default_provider else "optional",
                      "hashes": [{"alg": "SHA-256", "content": box.sha256}],
                      "externalReferences": [{"type": "distribution", "url": box.url}],
                      "properties": [{"name": "beluga:scope", "value": "host-install"},
                                     {"name": "beluga:source", "value": CLUSTER_ENV},
                                     {"name": "beluga:vagrant-provider", "value": box.provider},
                                     {"name": "beluga:architecture", "value": box.arch},
                                     {"name": "beluga:vagrant-box-catalog", "value": pin.catalog}]})
    return comps


def _load_quarantine_gate():
    path = REPO_ROOT / "scripts/ci/check-quarantine.py"
    spec = importlib.util.spec_from_file_location("check_quarantine_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass resolves its module through sys.modules
    spec.loader.exec_module(module)
    return module


def _load_pin_gate():
    path = REPO_ROOT / "scripts/ci/check-pin-enforcement.py"
    spec = importlib.util.spec_from_file_location("check_pin_enforcement_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOCK_SOURCE = "dependency-lock"
VERSIONS_PIN_SOURCE = "VERSIONS.md#image-pins"


def _lock_component(rel: str, kind: str, data: bytes) -> dict:
    return {"type": "file", "bom-ref": f"lock-file:{rel}", "name": rel,
            "hashes": [{"alg": "SHA-256", "content": hashlib.sha256(data).hexdigest()}],
            "properties": [{"name": "beluga:lock-kind", "value": kind},
                           {"name": "beluga:source", "value": LOCK_SOURCE}]}


def lock_file_components(root: Path = REPO_ROOT, versions_md: Path | None = None) -> list[dict]:
    """D-UPS-27: bind the exact dependency set by the SHA-256 of every lock file.

    The dependency locks are the files the quarantine gate scans (check-quarantine.py dependency_lock_files: upstream
    artifact lock, requirements / constraints / pylock files, PEP 751 pylock.toml, npm package-lock /
    npm-shrinkwrap), plus the image locks of check-pin-enforcement.py: the upstream-artifact image inventory
    (bootstrap-upstream-images.yaml) and VERSIONS.md (the image digest record; `versions_md`, default under `root`,
    so it is the same file the VERSIONS.md and image-pin components are read from). Fails closed when any class is
    empty or a file cannot be read."""
    root = Path(root)
    try:
        locks = _load_quarantine_gate().dependency_lock_files(root)
    except (OSError, ValueError) as exc:
        raise SbomError(f"cannot list the dependency lock files: {exc}") from exc
    kinds = {kind for _rel, kind in locks}
    for required in ("upstream-artifact", "pypi", "npm"):
        if required not in kinds:
            raise SbomError(f"no {required} dependency lock file found under {root} (fail closed)")
    pin_gate = _load_pin_gate()
    images_rel = pin_gate.UPSTREAM_IMAGES_PATH.relative_to(REPO_ROOT).as_posix()
    versions_rel = pin_gate.VERSIONS_PATH.relative_to(REPO_ROOT).as_posix()
    sources = [(rel, kind, root / rel) for rel, kind in locks]
    sources.append((images_rel, "image-lock", root / images_rel))
    sources.append((versions_rel, "image-lock", Path(versions_md) if versions_md else root / versions_rel))
    comps = []
    for rel, kind, path in sources:
        if path.is_symlink() or not path.is_file():
            raise SbomError(f"dependency lock file missing or not a regular file: {rel}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise SbomError(f"cannot read dependency lock file {rel}: {exc}") from exc
        comps.append(_lock_component(rel, kind, data))
    refs = [c["bom-ref"] for c in comps]
    if len(refs) != len(set(refs)):
        raise SbomError("a dependency lock file is listed twice")
    return comps


IMAGE_COLUMN_REF = re.compile(r"`([A-Za-z0-9][A-Za-z0-9./_-]*):([A-Za-z0-9._-]+)`")


def versions_image_components(versions_md: Path) -> list[dict]:
    """D-UPS-27: every image VERSIONS.md pins, as a container component, read with check-pin-enforcement's grammar.

    Digest pins (deployed `repo:tag@sha256:` in table rows, `<Dockerfile> FROM <pin>` and `<path> IMAGE <pin>`
    records) carry the digest as a SHA-256 hash. An image-column `repo:tag` with no digest pin anywhere is listed with
    `beluga:image-pinning: tag-only` and no hash: its content is not fixed, so no digest is invented for it."""
    pin_gate = _load_pin_gate()
    text = Path(versions_md).read_text(encoding="utf-8")
    records: dict[tuple[str, str, str], set[str]] = {}
    for line in text.splitlines():
        if line.startswith("|"):
            for repo, tag, digest in pin_gate.VERSIONS_PIN.findall(line):
                records.setdefault((repo, tag, digest), set()).add("deployed")
    for loader, word in ((pin_gate.load_base_pins, "FROM"), (pin_gate.load_image_records, "IMAGE")):
        pins, errors = loader(text)
        if errors:
            raise SbomError("; ".join(errors))
        for file, by_ref in pins.items():
            for (repo, tag), digests in by_ref.items():
                for digest in digests:
                    records.setdefault((repo, tag, digest), set()).add(f"{file} {word}")
    if not records:
        raise SbomError(f"no repo:tag@sha256 image pin in {versions_md} (digest lock coverage vanished)")
    comps = []
    for (repo, tag, digest), where in sorted(records.items()):
        ref = f"{repo}:{tag}@{digest}"
        image_digest(ref)  # validates the digest shape
        comps.append({"type": "container", "bom-ref": f"image-pin:{ref}", "name": repo, "version": tag,
                      "hashes": [{"alg": "SHA-256", "content": digest.split(":", 1)[1]}],
                      "properties": [{"name": "beluga:image-reference", "value": ref},
                                     {"name": "beluga:image-digest", "value": digest},
                                     {"name": "beluga:image-pinning", "value": "digest"},
                                     {"name": "beluga:image-pin-records", "value": ", ".join(sorted(where))},
                                     {"name": "beluga:source", "value": VERSIONS_PIN_SOURCE}]})
    pinned = {(repo, tag) for repo, tag, _digest in records}
    lp = _load_license_policy()
    tag_only = set()
    for _name, _version, image, _license in lp.parse_versions_md(Path(versions_md)):
        for repo, tag in IMAGE_COLUMN_REF.findall(image):
            if (repo, tag) not in pinned:
                tag_only.add((repo, tag))
    for repo, tag in sorted(tag_only):
        ref = f"{repo}:{tag}"
        comps.append({"type": "container", "bom-ref": f"image-pin:{ref}", "name": repo, "version": tag,
                      "properties": [{"name": "beluga:image-reference", "value": ref},
                                     {"name": "beluga:image-pinning", "value": "tag-only"},
                                     {"name": "beluga:source", "value": VERSIONS_PIN_SOURCE}]})
    return comps


UPSTREAM_INVENTORY = "scripts/ci/bootstrap-upstream-images.yaml"
UPSTREAM_BOM_PREFIX = "upstream-image:"
UPSTREAM_PROPERTY_PREFIX = "beluga:upstream-"
UPSTREAM_DECLARATION = "declared by a locked upstream artifact; not evidence that it is deployed"


def upstream_image_declarations(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """#666: image reference -> URLs of the locked upstream artifacts that declare it, from the reviewed inventory.

    Entries with `overridden_by` are left out (the repository overlay replaces their references before they are
    applied); a reference another entry also declares stays. The inventory must pass check-pin-enforcement's own
    rules against the upstream lock (D-UPS-17); a missing, empty or malformed one fails."""
    root = Path(root)
    path = root / UPSTREAM_INVENTORY
    if path.is_symlink() or not path.is_file():
        raise SbomError(f"{UPSTREAM_INVENTORY}: expected a regular file, found none at {path}")
    pin_gate = _load_pin_gate()
    try:
        lock = pin_gate.load_upstream_lock((root / UPSTREAM_LOCK).read_text(encoding="utf-8"))
        # the quarantine gate's loader: a duplicate key (a second `images:`) fails instead of silently winning
        inventory = pin_gate.yaml.load(path.read_text(encoding="utf-8"),
                                       Loader=_load_quarantine_gate()._UniqueKeyLoader)
        errors = pin_gate.evaluate_upstream_images(lock, inventory)
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, pin_gate.yaml.YAMLError) as exc:
        raise SbomError(f"cannot read {UPSTREAM_INVENTORY}: {exc}") from exc
    if errors:
        raise SbomError("; ".join(errors))
    declared: dict[str, set[str]] = {}
    for entry in inventory["artifacts"]:
        if entry.get("overridden_by"):
            continue
        for ref in entry["images"]:
            split_image(ref)  # needs a tag or a digest
            image_digest(ref)  # a digest, when present, must be well formed
            declared.setdefault(ref, set()).add(entry["url"])
    if not declared:
        raise SbomError(f"{UPSTREAM_INVENTORY}: field images: expected at least one image reference, found none")
    return {ref: sorted(urls) for ref, urls in sorted(declared.items())}


def _image_reference(comp: dict) -> str | None:
    return next((p.get("value") for p in comp.get("properties", [])
                 if p.get("name") == "beluga:image-reference"), None)


def merge_upstream_images(components: list[dict], declared: dict[str, list[str]]) -> list[dict]:
    """Add the upstream declarations to `components` (not modified). A reference that already is a container
    component (rendered chart first, then VERSIONS.md pin) is annotated; any other becomes its own component."""
    out = list(components)
    existing: dict[str, int] = {}
    order = sorted(range(len(out)), key=lambda i: (not out[i]["bom-ref"].startswith("image:"), out[i]["bom-ref"]))
    for index in order:
        ref = _image_reference(out[index])
        if out[index].get("type") == "container" and ref is not None:
            existing.setdefault(ref, index)
    for ref, urls in sorted(declared.items()):
        annotation = [{"name": "beluga:upstream-declared-by", "value": url} for url in urls]
        annotation.append({"name": "beluga:upstream-declaration", "value": UPSTREAM_DECLARATION})
        if ref in existing:
            comp = out[existing[ref]]
            out[existing[ref]] = {**comp, "properties": comp["properties"] + annotation}
            continue
        name, version = split_image(ref)
        digest = image_digest(ref)
        props = [{"name": "beluga:image-reference", "value": ref}]
        if digest:
            props.append({"name": "beluga:image-digest", "value": digest})
        props += [{"name": "beluga:image-pinning", "value": "digest" if digest else "tag-only"},
                  {"name": "beluga:source", "value": UPSTREAM_INVENTORY}]
        comp = {"type": "container", "bom-ref": UPSTREAM_BOM_PREFIX + ref, "name": name, "version": version,
                "properties": props + annotation}
        if digest:
            comp["hashes"] = [{"alg": "SHA-256", "content": digest.split(":", 1)[1]}]
        out.append(comp)
    return out


def strip_upstream_images(components: list[dict]) -> list[dict]:
    """Undo merge_upstream_images: drop the standalone components and the annotations on the others."""
    return [{**c, "properties": [p for p in c.get("properties", [])
                                 if not str(p.get("name", "")).startswith(UPSTREAM_PROPERTY_PREFIX)]}
            if "properties" in c else c
            for c in components if not str(c.get("bom-ref", "")).startswith(UPSTREAM_BOM_PREFIX)]


def dependency_components(root: Path = REPO_ROOT) -> list[dict]:
    comps = upstream_components(root / UPSTREAM_LOCK)
    lock_dir = root / PYLOCK_DIR
    locks = sorted(lock_dir.glob("*.txt"))
    if not locks:
        raise SbomError(f"no runtime Python locks in {lock_dir}")
    for path in locks:
        rel = path.relative_to(root).as_posix()
        comps.extend(python_lock_components(path, rel, "runtime"))
    ci_path = root / CI_REQUIREMENTS
    comps.extend(python_lock_components(ci_path, CI_REQUIREMENTS, "ci"))
    comps.extend(python_lock_components(root / DBT_CI_REQUIREMENTS, DBT_CI_REQUIREMENTS, "ci"))
    comps.extend(flink_jar_components(root / FLINK_DOCKERFILE))
    comps.extend(npm_lock_components(root / MANAGER_LOCK))
    comps.extend(vagrant_box_components(root))
    return sorted(comps, key=lambda c: (c["name"].lower(), c.get("version", ""), c["bom-ref"]))


# Build identity keys copied into SBOM metadata properties as `beluga:build-<key>` (#100 3.3:
# build_id/workflow_run "copied from" the manifest). run_attempt stays manifest-only so a re-run of
# the same workflow run yields a byte-identical SBOM.
BUILD_PROPERTY_KEYS = ("builder", "repository", "workflow_ref", "run_id", "runner_os", "runner_arch")
TOOL_NAME = "beluga-release-sbom"


def build_properties(build: dict) -> list[dict]:
    return [{"name": f"beluga:build-{key.replace('_', '-')}", "value": str(build[key])}
            for key in BUILD_PROPERTY_KEYS if key in build]


def assemble_components(rendered_images: list[dict], versions_md: Path, policy_yaml: Path,
                        dependency_root: Path = REPO_ROOT) -> list[dict]:
    """Every component of the SBOM (unsorted). Only `rendered_images` needs helm; the rest is read from the checkout.
    Shared by build and by evidence_bundle.py verify (#666), so the two cannot differ."""
    components = (versions_components(versions_md, policy_yaml) + rendered_images
                  + dependency_components(dependency_root) + versions_image_components(versions_md)
                  + lock_file_components(dependency_root, versions_md))
    return merge_upstream_images(components, upstream_image_declarations(dependency_root))


def build_bom(version: str, commit: str, versions_md: Path, policy_yaml: Path,
              rendered: str, timestamp: str | None = None, dependency_root: Path = REPO_ROOT,
              build: dict | None = None) -> dict:
    components = assemble_components(image_components(rendered), versions_md, policy_yaml, dependency_root)
    components.sort(key=lambda c: (c["name"].lower(), c.get("version", ""), c["bom-ref"]))
    refs = [c["bom-ref"] for c in components]
    if len(refs) != len(set(refs)):
        raise SbomError("duplicate bom-ref in generated components")
    build = build if build is not None else {"builder": "local"}
    metadata = {"component": {"type": "application", "bom-ref": "beluga", "name": "beluga",
                              "version": version},
                # CycloneDX 1.5 metadata.tools as components; the generator ships at the source commit.
                "tools": {"components": [{"type": "application", "bom-ref": f"tool:{TOOL_NAME}",
                                          "name": TOOL_NAME, "version": version,
                                          "properties": [{"name": "beluga:tool-path",
                                                          "value": "scripts/release/generate_sbom.py"},
                                                         {"name": "beluga:source-commit", "value": commit}]}]},
                "properties": [{"name": "beluga:source-commit", "value": commit}] + build_properties(build)}
    if timestamp:
        metadata["timestamp"] = timestamp
    serial = uuid.uuid5(uuid.NAMESPACE_URL, f"beluga:{version}:{commit}:{json.dumps(components, sort_keys=True)}")
    bom = {"bomFormat": "CycloneDX", "specVersion": SPEC_VERSION, "version": 1,
           "serialNumber": f"urn:uuid:{serial}", "metadata": metadata, "components": components}
    validate_bom(bom)
    return bom


def validate_bom(bom) -> None:
    if not isinstance(bom, dict) or bom.get("bomFormat") != "CycloneDX":
        raise SbomError("not a CycloneDX document")
    if not isinstance(bom.get("specVersion"), str) or not isinstance(bom.get("components"), list):
        raise SbomError("missing specVersion/components")
    if not bom["components"]:
        raise SbomError("SBOM has no components")
    refs = set()
    for comp in bom["components"]:
        if not isinstance(comp, dict) or not comp.get("name") or not comp.get("type") or not comp.get("bom-ref"):
            raise SbomError(f"component missing name/type/bom-ref: {comp!r}")
        if comp["bom-ref"] in refs:
            raise SbomError(f"duplicate bom-ref {comp['bom-ref']}")
        refs.add(comp["bom-ref"])
        cprops = {p.get("name"): p.get("value") for p in comp.get("properties", []) if isinstance(p, dict)}
        if comp["type"] == "container":
            ref = cprops.get("beluga:image-reference")
            if not isinstance(ref, str) or cprops.get("beluga:image-digest") != image_digest(ref):
                raise SbomError(f"image component digest does not match its reference: {comp['bom-ref']}")
            # D-UPS-27: a digest-pinned image carries exactly that digest as its hash; a tag-only one carries none.
            digest = image_digest(ref)
            expected = [{"alg": "SHA-256", "content": digest.split(":", 1)[1]}] if digest else None
            if comp.get("hashes") != expected:
                raise SbomError(f"image component hashes do not match its digest: {comp['bom-ref']}")
            if cprops.get("beluga:source") in (VERSIONS_PIN_SOURCE, UPSTREAM_INVENTORY):
                pinning = "digest" if digest else "tag-only"
                if cprops.get("beluga:image-pinning") != pinning:
                    raise SbomError(f"image pin component must be marked {pinning}: {comp['bom-ref']}")
        if cprops.get("beluga:source") == LOCK_SOURCE:
            hashes = comp.get("hashes")
            if (comp["type"] != "file" or comp["bom-ref"] != f"lock-file:{comp['name']}" or not isinstance(hashes, list)
                    or len(hashes) != 1 or hashes[0].get("alg") != "SHA-256"
                    or not re.fullmatch(r"[0-9a-f]{64}", str(hashes[0].get("content", "")))):
                raise SbomError(f"lock file component needs one SHA-256 hash: {comp['bom-ref']}")
    sources = [next((p.get("value") for p in c.get("properties", []) if isinstance(p, dict)
                     and p.get("name") == "beluga:source"), None) for c in bom["components"]]
    if LOCK_SOURCE not in sources:
        raise SbomError("SBOM binds no dependency lock file (D-UPS-27)")
    if VERSIONS_PIN_SOURCE not in sources:
        raise SbomError("SBOM lists no VERSIONS.md image pin (D-UPS-27)")
    props = {p.get("name"): p.get("value") for p in bom.get("metadata", {}).get("properties", [])}
    if not re.fullmatch(r"[0-9a-f]{40}", str(props.get("beluga:source-commit", ""))):
        raise SbomError("metadata lacks a 40-hex beluga:source-commit")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--versions", type=Path, default=REPO_ROOT / "VERSIONS.md")
    parser.add_argument("--policy", type=Path, default=REPO_ROOT / "policies/license-policy.yaml")
    parser.add_argument("--rendered", type=Path, help="pre-rendered manifests (default: helm template)")
    parser.add_argument("--timestamp", help="optional RFC 3339 timestamp (omitted by default for determinism)")
    args = parser.parse_args()
    try:
        rendered = args.rendered.read_text(encoding="utf-8") if args.rendered else render_charts()
        bom = build_bom(args.version, args.commit, args.versions, args.policy, rendered, args.timestamp)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(bom, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                            encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"SBOM generation FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"SBOM generation PASS ({len(bom['components'])} components; output: {args.out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
