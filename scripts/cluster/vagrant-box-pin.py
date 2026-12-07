#!/usr/bin/env python3
"""D-UPS-13 (#103): the Vagrant box pin (stdlib only).

Single source: configs/cluster.env BOX_NAME, BOX_VERSION (exact X.Y.Z) and BOX_URL (the kube-ready-box
catalog). The SHA-256 of each provider's .box file for BOX_VERSION is pinned in
configs/upstream-artifacts.sha256, next to every other upstream artifact.

  check                          static gate (`make validate`, no network): the pin is complete and exact,
                                 the Vagrantfile takes box/box_version/box_url from it with no default, and
                                 the lock and VERSIONS.md "Ubuntu Box" row name the same box and version.
  verify-catalog [--provider P]  online preflight (scripts/up.sh, only when the pinned box is not installed):
                                 fetch BOX_URL and fail unless its BOX_VERSION entry for provider P lists
                                 exactly the locked .box URLs and SHA-256s.

Why a preflight: for a catalog URL Vagrant verifies the downloaded .box against the checksum the catalog
publishes and ignores config.vm.box_download_checksum (that applies to a direct .box URL only, and a direct
URL cannot carry a box version: BoxAddDirectVersion). Checking the catalog against the lock first makes the
repository pin the one Vagrant enforces. Residual: Vagrant reads the catalog again after this check; a
catalog swapped between the two reads is not detected. A bare `vagrant up` (not scripts/up.sh) skips the
preflight and relies on the catalog checksum and the exact version alone.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[2]
CLUSTER_ENV = "configs/cluster.env"
UPSTREAM_LOCK = "configs/upstream-artifacts.sha256"
VAGRANTFILE = "Vagrantfile"
VERSIONS_MD = "VERSIONS.md"
VERSIONS_ROW = "Ubuntu Box"
BOX_KEYS = ("BOX_NAME", "BOX_VERSION", "BOX_URL")
SHA = re.compile(r"[0-9a-f]{64}")
EXACT_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
BOX_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*")
ENV_LINE = re.compile(r"(?P<key>[A-Z][A-Z0-9_]*)=(?P<value>.*)")
# One provider's .box asset in a GitHub release of the box's repository; the tag and the file both carry the version.
BOX_FILE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/download/v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)/"
                      r"(?P<short>[a-z0-9][a-z0-9_.-]*?)-(?P<provider>[a-z]+(?:_[a-z]+)?)-(?P<arch>amd64|arm64)-(?P=version)\.box")
# The Vagrantfile's box settings, exactly: values from the pin, nothing else (no checksum override, no
# insecure download, no literal box/version/URL, no per-machine box).
VAGRANT_BOX_ASSIGN = re.compile(r"^\s*\w+\.vm\.box(?:_\w+)?\s*=.*$", re.M)
VAGRANT_EXPECTED = {"config.vm.box = box_name", "config.vm.box_version = box_version", "config.vm.box_url = box_url"}
VAGRANT_REQUIRED = ("box_name, box_version, box_url = %w[BOX_NAME BOX_VERSION BOX_URL].map do |key|",
                    r"box_version.match?(/\A\d+\.\d+\.\d+\z/)")
CATALOG_MAX_BYTES = 1 << 20


class PinError(ValueError):
    pass


class BoxFile(NamedTuple):
    provider: str
    arch: str
    url: str
    sha256: str


class BoxPin(NamedTuple):
    name: str
    version: str
    catalog: str
    default_provider: str
    files: tuple[BoxFile, ...]


def parse_env(text: str) -> dict[str, list[str]]:
    """cluster.env assignments as the Vagrantfile reads them (KEY=value, one surrounding pair of quotes removed)."""
    values: dict[str, list[str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_LINE.fullmatch(line)
        if match:
            value = match.group("value")
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            values.setdefault(match.group("key"), []).append(value)
    return values


def load_lock(path: Path) -> dict[str, str]:
    """`<sha256>  <https url>` lines of the upstream lock. The full grammar (mutable refs, duplicates) is
    enforced by scripts/ci/check-upstream-artifacts.py; this reader stays standalone so the host-side
    preflight runs on the macOS system Python 3.9 that scripts/up.sh uses."""
    entries: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2 or not SHA.fullmatch(parts[0]) or not parts[1].startswith("https://") or parts[1] in entries:
            raise PinError(f"{path}:{number}: expected a unique '<64 hex sha256>  https://<url>' line")
        entries[parts[1]] = parts[0]
    return entries


def load_pin(root: Path = REPO_ROOT) -> BoxPin:
    """Read and cross-check the pin; any gap fails closed (no default box, version or catalog)."""
    env = parse_env((root / CLUSTER_ENV).read_text(encoding="utf-8"))
    pin = {}
    for key in BOX_KEYS + ("VAGRANT_PROVIDER",):
        found = env.get(key, [])
        if len(found) != 1 or not found[0]:
            raise PinError(f"{CLUSTER_ENV}: expected exactly one non-empty {key}=\"...\" (found {len(found)})")
        pin[key] = found[0]
    name, version, catalog = pin["BOX_NAME"], pin["BOX_VERSION"], pin["BOX_URL"]
    if not BOX_NAME.fullmatch(name):
        raise PinError(f"{CLUSTER_ENV}: BOX_NAME {name!r} is not <owner>/<box>")
    if not EXACT_VERSION.fullmatch(version):
        raise PinError(f"{CLUSTER_ENV}: BOX_VERSION {version!r} is not an exact X.Y.Z version (no constraint or range)")
    short = name.split("/", 1)[1]
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+/[^\s\"'$`\\]*/" + re.escape(short) + r"\.json", catalog):
        raise PinError(f"{CLUSTER_ENV}: BOX_URL {catalog!r} is not an https catalog URL ending in /{short}.json")
    lock = load_lock(root / UPSTREAM_LOCK)
    files = []
    for url, digest in sorted(lock.items()):
        if not url.endswith(".box"):
            continue
        match = BOX_FILE.fullmatch(url)
        if not match:
            raise PinError(f"{UPSTREAM_LOCK}: unrecognized Vagrant box URL {url}")
        if match.group("short") != short or match.group("version") != version:
            raise PinError(f"{UPSTREAM_LOCK}: {url} is not {name} {version} (stale or a second box; "
                           f"bump BOX_VERSION and the lock together)")
        files.append(BoxFile(match.group("provider"), match.group("arch"), url, digest))
    if not files:
        raise PinError(f"{UPSTREAM_LOCK}: no SHA-256 pinned .box file for {name} {version}")
    keys = [(f.provider, f.arch) for f in files]
    if len(keys) != len(set(keys)):
        raise PinError(f"{UPSTREAM_LOCK}: more than one .box pinned for the same provider and architecture")
    if pin["VAGRANT_PROVIDER"] not in {f.provider for f in files}:
        raise PinError(f"{UPSTREAM_LOCK}: no .box pinned for the default provider {pin['VAGRANT_PROVIDER']}")
    return BoxPin(name, version, catalog, pin["VAGRANT_PROVIDER"], tuple(files))


def ruby_code(text: str) -> str:
    """Drop whole-line comments and trailing ` # ...` comments (string interpolation `#{` stays)."""
    lines = (re.sub(r"\s+#\s.*$", "", line) for line in text.splitlines() if not line.lstrip().startswith("#"))
    return "\n".join(lines)


def vagrantfile_errors(text: str) -> list[str]:
    errors = []
    text = ruby_code(text)
    assigns = [line.strip() for line in VAGRANT_BOX_ASSIGN.findall(text)]
    if sorted(assigns) != sorted(VAGRANT_EXPECTED):
        errors.append(f"{VAGRANTFILE}: box settings must be exactly {sorted(VAGRANT_EXPECTED)}, found {assigns}")
    errors += [f"{VAGRANTFILE}: missing the fail-closed pin read: {line}" for line in VAGRANT_REQUIRED if line not in text]
    if re.search(r"ENV\[['\"]BOX_|box_download_insecure|box_download_checksum", text):
        errors.append(f"{VAGRANTFILE}: no ENV override of BOX_*, checksum override or insecure box download")
    return errors


def versions_errors(text: str, pin: BoxPin) -> list[str]:
    row = next((line for line in text.splitlines() if line.startswith(f"| {VERSIONS_ROW} |")), None)
    if row is None:
        return [f"{VERSIONS_MD}: missing row '{VERSIONS_ROW}'"]
    cells = [cell.strip() for cell in row.split("|")]
    declared = cells[2].split()[0] if cells[2] else ""
    errors = []
    if declared != pin.version:
        errors.append(f"{VERSIONS_MD}: '{VERSIONS_ROW}' is {declared!r} but {CLUSTER_ENV} pins BOX_VERSION {pin.version}")
    if f"`{pin.name}`" not in cells[3]:
        errors.append(f"{VERSIONS_MD}: '{VERSIONS_ROW}' does not name `{pin.name}`")
    return errors


def static_errors(root: Path = REPO_ROOT) -> list[str]:
    try:
        pin = load_pin(root)
    except (OSError, ValueError) as exc:
        return [str(exc)]
    return (vagrantfile_errors((root / VAGRANTFILE).read_text(encoding="utf-8"))
            + versions_errors((root / VERSIONS_MD).read_text(encoding="utf-8"), pin))


def catalog_errors(pin: BoxPin, provider: str, data: bytes) -> list[str]:
    """The catalog's BOX_VERSION entry for `provider` must list exactly the locked files and hashes."""
    locked = {f.arch: f for f in pin.files if f.provider == provider}
    if not locked:
        return [f"no .box pinned for provider {provider} ({UPSTREAM_LOCK})"]
    try:
        catalog = json.loads(data)
    except (UnicodeError, ValueError) as exc:
        return [f"catalog is not JSON: {exc}"]
    if not isinstance(catalog, dict) or catalog.get("name") != pin.name:
        return [f"catalog does not describe {pin.name}"]
    versions = [v for v in catalog.get("versions") or [] if isinstance(v, dict) and v.get("version") == pin.version]
    if len(versions) != 1:
        return [f"catalog has {len(versions)} entries for version {pin.version} (expected 1)"]
    offered = [p for p in versions[0].get("providers") or [] if isinstance(p, dict) and p.get("name") == provider]
    errors, seen = [], set()
    for entry in offered:
        arch = entry.get("architecture")
        want = locked.get(arch)
        if want is None:
            errors.append(f"catalog offers an unpinned {provider}/{arch} box: {entry.get('url')}")
            continue
        seen.add(arch)
        if entry.get("url") != want.url:
            errors.append(f"catalog {provider}/{arch} url {entry.get('url')!r} != locked {want.url}")
        if str(entry.get("checksum_type", "")).lower() != "sha256":
            errors.append(f"catalog {provider}/{arch} checksum_type {entry.get('checksum_type')!r} is not sha256")
        if str(entry.get("checksum", "")).lower() != want.sha256:
            errors.append(f"catalog {provider}/{arch} checksum {entry.get('checksum')!r} != locked {want.sha256}")
    errors += [f"catalog lists no {provider}/{arch} box for {pin.version}" for arch in sorted(set(locked) - seen)]
    return errors


def fetch_catalog(url: str) -> bytes:
    if not url.startswith("https://"):
        raise PinError(f"catalog URL is not https: {url}")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https enforced above
        if not response.geturl().startswith("https://"):
            raise PinError(f"catalog redirected off https: {response.geturl()}")
        data = response.read(CATALOG_MAX_BYTES + 1)
    if len(data) > CATALOG_MAX_BYTES:
        raise PinError("catalog larger than 1 MiB")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    verify = sub.add_parser("verify-catalog")
    verify.add_argument("--provider")
    args = parser.parse_args(argv)
    if args.command == "check":
        errors = static_errors()
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        pin = load_pin()
        print(f"vagrant box pin OK: {pin.name} {pin.version} ({len(pin.files)} .box file(s) SHA-256 pinned)")
        return 0
    try:
        pin = load_pin()
        provider = args.provider or pin.default_provider
        errors = catalog_errors(pin, provider, fetch_catalog(pin.catalog))
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    if errors:
        print("Vagrant box catalog verification FAIL:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 1
    print(f"Vagrant box catalog matches the lock: {pin.name} {pin.version} ({provider})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
