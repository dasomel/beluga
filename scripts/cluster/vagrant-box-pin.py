#!/usr/bin/env python3
"""D-UPS-13 (#103): the Vagrant box pin (stdlib only).

Single source: configs/cluster.env BOX_NAME, BOX_VERSION (exact X.Y.Z) and BOX_URL (the kube-ready-box
catalog). The SHA-256 of each provider's .box file for BOX_VERSION is pinned in
configs/upstream-artifacts.sha256, next to every other upstream artifact.

  check                          static gate (`make validate`, no network): the pin is complete and exact,
                                 the Vagrantfile takes box/box_version/box_url from it with no default, and
                                 the lock and VERSIONS.md "Ubuntu Box" row name the same box and version.
  preflight [--provider P]       scripts/up.sh, `vagrant box list` output on stdin: pass when the pinned box is
                                 installed for provider P AND this host's architecture, else verify-catalog.
  verify-catalog [--provider P] [--arch A]
                                 online check: fetch BOX_URL and fail unless its BOX_VERSION entry for provider
                                 P and architecture A (default: this host's, derived as Vagrant does) is exactly
                                 one entry with the locked .box URL and SHA-256. Entries for other architectures
                                 are ignored and logged. When the host architecture cannot be determined, every
                                 pinned architecture of P is checked and an unpinned one fails (fail closed).

Why a preflight: for a catalog URL Vagrant verifies the downloaded .box against the checksum the catalog
publishes and ignores config.vm.box_download_checksum (that applies to a direct .box URL only, and a direct
URL cannot carry a box version: BoxAddDirectVersion). Checking the catalog against the lock first makes the
repository pin the one Vagrant enforces. Residual: Vagrant reads the catalog again after this check; a
catalog swapped between the two reads is not detected. A bare `vagrant up` (not scripts/up.sh) skips the
preflight and relies on the catalog checksum and the exact version alone. The host architecture is derived
in this Python process the way Vagrant 2.4 derives it (VAGRANT_HOST_ARCHITECTURE, else the CPU name); a
Python under Rosetta is treated as undetermined. On Apple Silicon a Vagrant under Rosetta beside a native
Python would pick amd64, so an amd64 entry the catalog offers must be pinned and match too. Version entries that
Vagrant (Gem::Version) treats as equal to BOX_VERSION but are spelled differently fail the check.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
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
# Vagrant 2.4 Util::Platform.architecture: RbConfig target_cpu mapped like this, unknown CPUs passed through
# (here: undetermined, so the preflight fails closed); config.vm.box_architecture defaults to :auto = this value.
VAGRANT_ARCH = {"amd64": "amd64", "x86_64": "amd64", "x64": "amd64", "386": "i386", "i386": "i386", "x86": "i386",
                "arm64": "arm64", "aarch64": "arm64"}
# `vagrant box list` line: name padded to the longest installed name, then (provider, version[, (arch, ...)]).
BOX_LIST_LINE = re.compile(r"(?P<name>\S+)\s+\((?P<provider>[^,()\s]+), (?P<version>[^,()\s]+)"
                           r"(?:, \((?P<archs>[^()]*)\))?\)")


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


def rosetta_translated() -> bool:
    """True when this process runs under Rosetta (its CPU name is not the host's) or that cannot be ruled out."""
    if sys.platform != "darwin":
        return False
    try:
        result = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True,
                                timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    return result.stdout.strip() == "1"  # the key is absent (empty output) on Intel Macs


def apple_silicon() -> bool:
    """True on an Apple Silicon Mac (or when that cannot be ruled out on macOS): any process there, Vagrant
    included, may run as x86_64 under Rosetta and then picks amd64 boxes regardless of this Python's view."""
    if sys.platform != "darwin":
        return False
    try:
        result = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True,
                                timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    return result.stdout.strip() == "1"  # absent (empty output) on Intel Macs


def alternate_archs(arch: str | None, env: dict[str, str] | None = None, silicon: bool | None = None) -> list[str]:
    """Architectures Vagrant could use besides `arch` on this host: amd64 on Apple Silicon (a Vagrant under
    Rosetta next to a native Python), unless VAGRANT_HOST_ARCHITECTURE fixes Vagrant's choice."""
    env = os.environ if env is None else env
    if arch != "arm64" or env.get("VAGRANT_HOST_ARCHITECTURE", ""):
        return []
    return ["amd64"] if (apple_silicon() if silicon is None else silicon) else []


def version_key(version: str) -> tuple:
    """Gem::Version-style comparison key: numeric segments compare as numbers, trailing zero segments are
    insignificant ("0.3.6", "0.3.6.0", " 0.03.6 " are the same version to Vagrant)."""
    parts = [int(seg) if seg.isdigit() else seg.lower() for seg in str(version).strip().split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def host_arch(env: dict[str, str] | None = None, machine: str | None = None,
              translated: bool | None = None) -> str | None:
    """The architecture Vagrant uses for box_architecture :auto, or None when it cannot be determined."""
    env = os.environ if env is None else env
    override = env.get("VAGRANT_HOST_ARCHITECTURE", "")
    if override:
        return override
    arch = VAGRANT_ARCH.get((platform.machine() if machine is None else machine).lower())
    if arch is None or (rosetta_translated() if translated is None else translated):
        return None
    return arch


def box_installed(box_list: str, pin: BoxPin, provider: str, arch: str) -> bool:
    """`vagrant box list` shows pin.name at pin.version for this provider AND architecture (no architecture
    shown, an unparsable line or another architecture all count as not installed)."""
    for line in box_list.splitlines():
        match = BOX_LIST_LINE.fullmatch(line.strip())
        if (match and match.group("name") == pin.name and match.group("provider") == provider
                and match.group("version") == pin.version and match.group("archs")
                and arch in [a.strip() for a in match.group("archs").split(",")]):
            return True
    return False


def check_catalog(pin: BoxPin, provider: str, data: bytes, arch: str | None,
                  also: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(errors, ignored). With `arch`, the catalog's BOX_VERSION entry for (provider, arch) must be exactly one
    entry with the locked URL and SHA-256 (Vagrant 2.4 takes the exact architecture match, so other entries
    are not what this host downloads; they are only reported). With arch None (undetermined host), every
    pinned architecture of the provider must match and any unpinned architecture fails. `also` lists other
    architectures Vagrant could pick on this host (amd64 on Apple Silicon): each one the catalog offers must be
    pinned and match the lock; one the catalog does not offer is fine. A version entry that Vagrant treats as
    equal to BOX_VERSION (Gem::Version: "0.3.6.0", " 0.3.6 ") but is spelled differently fails, because Vagrant
    could pick it instead of the checked entry."""
    also = [a for a in (also or []) if a != arch]
    locked = {f.arch: f for f in pin.files if f.provider == provider}
    if not locked:
        return [f"no .box pinned for provider {provider} ({UPSTREAM_LOCK})"], []
    if arch is not None and arch not in locked:
        return [f"no .box pinned for {provider}/{arch} (this host's architecture) in {UPSTREAM_LOCK}; "
                f"pinned: {', '.join(sorted(locked))}"], []
    try:
        catalog = json.loads(data)
    except (UnicodeError, ValueError) as exc:
        return [f"catalog is not JSON: {exc}"], []
    if not isinstance(catalog, dict) or catalog.get("name") != pin.name:
        return [f"catalog does not describe {pin.name}"], []
    equivalent = [v for v in catalog.get("versions") or [] if isinstance(v, dict)
                  and version_key(v.get("version", "")) == version_key(pin.version)]
    versions = [v for v in equivalent if v.get("version") == pin.version]
    if len(versions) != 1 or len(equivalent) != 1:
        spelled = sorted(repr(v.get("version")) for v in equivalent)
        return [f"catalog has {len(equivalent)} entries Vagrant treats as version {pin.version} "
                f"({', '.join(spelled) or 'none'}); expected exactly one spelled {pin.version!r}"], []
    offered = [p for p in versions[0].get("providers") or [] if isinstance(p, dict) and p.get("name") == provider]
    checked = [arch] if arch is not None else sorted(locked)
    errors, ignored = [], []
    for extra in also:
        present = [e for e in offered if e.get("architecture") == extra]
        if not present:
            continue
        if extra not in locked:
            errors.append(f"catalog offers an unpinned {provider}/{extra} box that Vagrant could pick on this host "
                          f"(e.g. under Rosetta): {present[0].get('url')}")
        else:
            checked.append(extra)
    for entry in offered:
        other = entry.get("architecture")
        if other in checked or other in also:
            continue
        if arch is None:
            errors.append(f"catalog offers an unpinned {provider}/{other} box: {entry.get('url')}")
        else:
            ignored.append(f"{provider}/{other} {entry.get('url')} (not this host's architecture {arch})")
    for want_arch in checked:
        want = locked[want_arch]
        entries = [e for e in offered if e.get("architecture") == want_arch]
        if len(entries) != 1:
            errors.append(f"catalog lists {len(entries)} {provider}/{want_arch} boxes for {pin.version} (expected 1)")
            continue
        entry = entries[0]
        if entry.get("url") != want.url:
            errors.append(f"catalog {provider}/{want_arch} url {entry.get('url')!r} != locked {want.url}")
        if str(entry.get("checksum_type", "")).lower() != "sha256":
            errors.append(f"catalog {provider}/{want_arch} checksum_type {entry.get('checksum_type')!r} is not sha256")
        if str(entry.get("checksum", "")).lower() != want.sha256:
            errors.append(f"catalog {provider}/{want_arch} checksum {entry.get('checksum')!r} != locked {want.sha256}")
    return errors, ignored


def catalog_errors(pin: BoxPin, provider: str, data: bytes, arch: str | None = None) -> list[str]:
    return check_catalog(pin, provider, data, arch)[0]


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


def verify_catalog(pin: BoxPin, provider: str, arch: str | None, also: list[str] | None = None) -> int:
    scope = f"{provider}/{arch}" if arch else f"{provider}, every pinned architecture (host architecture undetermined)"
    if arch and also:
        scope += f" + {', '.join(also)} if offered (Vagrant could pick it on this host)"
    try:
        errors, ignored = check_catalog(pin, provider, fetch_catalog(pin.catalog), arch, also)
    except (OSError, ValueError) as exc:
        errors, ignored = [str(exc)], []
    for note in ignored:
        print(f"Vagrant box catalog: ignoring {note}")
    if errors:
        print(f"Vagrant box catalog verification FAIL ({scope}):\n  " + "\n  ".join(errors), file=sys.stderr)
        return 1
    print(f"Vagrant box catalog matches the lock: {pin.name} {pin.version} ({scope})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    preflight = sub.add_parser("preflight")
    preflight.add_argument("--provider")
    verify = sub.add_parser("verify-catalog")
    verify.add_argument("--provider")
    verify.add_argument("--arch")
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
    except (OSError, ValueError) as exc:
        print(f"Vagrant box pin FAIL: {exc}", file=sys.stderr)
        return 1
    provider = args.provider or pin.default_provider
    if args.command == "verify-catalog":
        arch = args.arch or host_arch()
        return verify_catalog(pin, provider, arch, [] if args.arch else alternate_archs(arch))
    arch = host_arch()
    if arch is not None and box_installed(sys.stdin.read(), pin, provider, arch):
        print(f"Vagrant box {pin.name} {pin.version} ({provider}, {arch}) already installed")
        return 0
    return verify_catalog(pin, provider, arch, alternate_archs(arch))


if __name__ == "__main__":
    sys.exit(main())
