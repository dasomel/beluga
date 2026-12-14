#!/usr/bin/env python3
"""D-UPS-26 (#103): fail while a pinned input matches the reviewed dependency quarantine list.

policies/quarantine.yaml lists exact dependency versions or digests that must not be pinned
(yanked, compromised, withdrawn). This gate:

1. validates the list: only known top-level and entry keys, a known ecosystem, the identity
   fields that ecosystem needs (exact forms only: no ranges, wildcards or prefixes), a
   `sha256:<64 hex>` digest, non-empty reason/source/issue, a YYYY-MM-DD date, no duplicates
   and no duplicate YAML keys;
2. fails when an entry EXACTLY matches a pinned input of the repository:
   - upstream-artifact: the URL or SHA-256 of a configs/upstream-artifacts.sha256 line, or the
     URL / hash anywhere in a scanned file (Dockerfile verified downloads, Vagrant box lock);
   - oci-image: the digest anywhere in a scanned file (VERSIONS.md records, Dockerfile FROM,
     chart values and templates, bootstrap and test images), or `<name>:<tag>` as an image
     reference (Docker Hub `docker.io/` and `library/` prefixes are the same name);
   - pypi: `name==version` in requirements / constraints / pylock files (PEP 503 name
     normalisation; extras and markers ignored) or inline in any scanned file, `[[packages]]`
     in a PEP 751 `pylock*.toml`, or a digest in a `--hash` line;
   - npm: a `packages` entry of a package-lock.json / npm-shrinkwrap.json with that name
     (path-derived or the alias target `name`) and version;
   - github-action: `uses: <name>@<sha>` in .github/workflows and any action.yml;
3. runs a built-in negative self-test against the real repository: for each ecosystem one real
   pin is turned into a quarantine entry and must make the gate fail, and the same entry with a
   different version/digest must not (criterion 8 of #103: a yanked version fails CI).

Scanned files: everything Git tracks or does not ignore (a directory walk without Git), except
prose Markdown (`*.md` other than VERSIONS.md), `docs/` and the quarantine list itself.
The gate does not discover compromises; it enforces the entries a reviewer adds. Transitive
dependencies are covered only as far as the scanned lock files list them.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: PyYAML is required; install the pinned CI requirements (see requirements-ci.txt)", file=sys.stderr)
    sys.exit(2)

try:
    import tomllib
except ImportError:  # Python < 3.11: a pylock*.toml then fails closed (see scan_pylock_toml)
    tomllib = None

REPO_ROOT = Path(__file__).resolve().parents[2]
QUARANTINE = Path("policies") / "quarantine.yaml"
UPSTREAM_LOCK = Path("configs") / "upstream-artifacts.sha256"

ECOSYSTEMS = ("upstream-artifact", "oci-image", "pypi", "npm", "github-action")
TOP_KEYS = {"entries"}
ENTRY_KEYS = {"ecosystem", "name", "version", "digest", "reason", "source", "date", "issue"}
REQUIRED = ("ecosystem", "name", "reason", "source", "date", "issue")
# Which identity fields each ecosystem takes: "required", "optional" or absent (= not allowed).
IDENTITY = {
    "upstream-artifact": {"digest": "optional"},
    "oci-image": {"version": "optional", "digest": "optional"},
    "pypi": {"version": "required", "digest": "optional"},
    "npm": {"version": "required"},
    "github-action": {"version": "required"},
}
NAME_FORMS = {
    "upstream-artifact": re.compile(r"https://[^\s\"'`<>]+"),
    "oci-image": re.compile(r"[a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)*"),
    "pypi": re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"),
    "npm": re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]*"),
    "github-action": re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*"),
}
VERSION_FORMS = {
    "oci-image": re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"),
    "pypi": re.compile(r"[A-Za-z0-9][A-Za-z0-9.+!_-]*"),
    "npm": re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"),
    "github-action": re.compile(r"[0-9a-f]{40}"),
}
DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ISSUE = re.compile(r"#\d+|https://\S+")
SKIP_PARTS = {".git", "node_modules", ".terraform", ".claude"}
MAX_BYTES = 16 * 1024 * 1024
LOCK_LINE = re.compile(r"([0-9a-f]{64})\s+(https://\S+)")
REQ_LINE = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*===?\s*([^\s;\\,#]+)")
USES = re.compile(r"^\s*-?\s*uses:\s*[\"']?([^@\s\"'#]+)@([^\s\"'#]+)", re.MULTILINE)
DOCKER_HUB = ("docker.io/", "index.docker.io/", "registry-1.docker.io/")
URL_END = r"(?![A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-])"


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    keys = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in keys:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        keys.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def other_registry(name: str) -> bool:
    first = name.split("/", 1)[0]
    return "/" in name and ("." in first or ":" in first or first == "localhost") and \
        not any(name.startswith(p) for p in DOCKER_HUB)


def hub_name(name: str) -> str:
    """Docker Hub canonical repository: drop docker.io/ (and aliases) and library/; other registries as written."""
    if other_registry(name):
        return name
    for prefix in DOCKER_HUB:
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return name[len("library/"):] if name.startswith("library/") else name


# ---------------------------------------------------------------- list validation


def describe(entry: dict) -> str:
    eco = entry.get("ecosystem")
    name = entry.get("name")
    ident = f"{name}"
    if entry.get("version") is not None:
        ident += {"pypi": "==", "npm": "@", "github-action": "@"}.get(eco, ":") + str(entry["version"])
    if entry.get("digest"):
        ident += f" {entry['digest']}"
    return f"{eco} {ident}"


def validate_list(doc: object, rel: str) -> tuple[list[dict], list[str]]:
    errors: list[str] = []
    if not isinstance(doc, dict):
        return [], [f"{rel}: top level must be a mapping with an `entries` list"]
    for key in sorted(set(doc) - TOP_KEYS, key=str):
        errors.append(f"{rel}: unknown top-level key {key!r} (allowed: entries)")
    entries = doc.get("entries")
    if not isinstance(entries, list):
        return [], errors + [f"{rel}: `entries` must be a list (use `entries: []` for an empty list)"]
    valid: list[dict] = []
    seen: dict[tuple, int] = {}
    for i, entry in enumerate(entries):
        where = f"{rel}: entries[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        bad = False
        for key in sorted(set(entry) - ENTRY_KEYS, key=str):
            errors.append(f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(ENTRY_KEYS))})")
            bad = True
        for key in REQUIRED:
            value = entry.get(key)
            if key == "date" and isinstance(value, dt.date):
                continue
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{where}: `{key}` is required and must be a non-empty string")
                bad = True
        eco = entry.get("ecosystem")
        if isinstance(eco, str) and eco not in ECOSYSTEMS:
            errors.append(f"{where}: unknown ecosystem {eco!r} (allowed: {', '.join(ECOSYSTEMS)})")
            bad = True
        date = entry.get("date")
        if isinstance(date, dt.datetime):
            errors.append(f"{where}: `date` must be YYYY-MM-DD, not a timestamp")
            bad = True
        elif isinstance(date, str) and date.strip():
            try:
                if not DATE.fullmatch(date):
                    raise ValueError
                dt.date.fromisoformat(date)
            except ValueError:
                errors.append(f"{where}: `date` {date!r} is not a valid YYYY-MM-DD date")
                bad = True
        issue = entry.get("issue")
        if isinstance(issue, str) and issue.strip() and not ISSUE.fullmatch(issue.strip()):
            errors.append(f"{where}: `issue` {issue!r} must be \"#<number>\" or an https URL")
            bad = True
        if eco not in ECOSYSTEMS:
            continue
        rules = IDENTITY[eco]
        name = entry.get("name")
        if isinstance(name, str) and name.strip() and not NAME_FORMS[eco].fullmatch(name):
            errors.append(f"{where}: `name` {name!r} is not an exact {eco} name (no ranges, wildcards or prefixes)")
            bad = True
        for key in ("version", "digest"):
            if key in entry and key not in rules:
                errors.append(f"{where}: `{key}` is not allowed for ecosystem {eco}")
                bad = True
            elif rules.get(key) == "required" and key not in entry:
                errors.append(f"{where}: `{key}` is required for ecosystem {eco}")
                bad = True
        version = entry.get("version")
        if "version" in entry and "version" in rules:
            if not isinstance(version, str):
                errors.append(f"{where}: `version` must be a quoted string (YAML read {version!r} as "
                              f"{type(version).__name__})")
                bad = True
            elif not VERSION_FORMS[eco].fullmatch(version):
                errors.append(f"{where}: `version` {version!r} is not an exact {eco} version"
                              + (" (a full 40-hex commit SHA)" if eco == "github-action" else
                                 " (no ranges, wildcards or prefixes)"))
                bad = True
        digest = entry.get("digest")
        if "digest" in entry and "digest" in rules:
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                errors.append(f"{where}: `digest` {digest!r} must be sha256:<64 lowercase hex>")
                bad = True
        if eco == "oci-image" and "version" not in entry and "digest" not in entry:
            errors.append(f"{where}: oci-image needs `version` (tag) or `digest`")
            bad = True
        if bad:
            continue
        key = (eco, pep503(name) if eco == "pypi" else (hub_name(name) if eco == "oci-image" else name.lower()
                                                         if eco == "github-action" else name),
               version, digest)
        if key in seen:
            errors.append(f"{where}: duplicates entries[{seen[key]}] ({describe(entry)})")
            continue
        seen[key] = i
        valid.append(dict(entry, _index=i))
    return valid, errors


def load_list(root: Path, path: Path | None = None) -> tuple[list[dict], list[str]]:
    path = path or root / QUARANTINE
    rel = os.path.relpath(path, root)
    if not path.is_file():
        return [], [f"{rel}: quarantine list missing (fail closed)"]
    try:
        doc = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        return [], [f"{rel}: cannot parse: {exc}".replace("\n", " ")]
    return validate_list(doc, rel)


# ---------------------------------------------------------------- repository scan


def listed_files(root: Path) -> list[Path]:
    root = Path(root)
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=60)
        if top.returncode == 0 and Path(top.stdout.strip()).resolve() == root.resolve():
            out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                                  "--exclude-standard"], capture_output=True, timeout=300)
            if out.returncode == 0:
                names = {n for n in out.stdout.decode("utf-8", "surrogateescape").split("\0") if n}
                return sorted(p for p in (root / n for n in names) if p.is_file())
    except (OSError, subprocess.SubprocessError):
        pass
    if root.resolve() == REPO_ROOT.resolve() and (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
        raise SystemExit("FAIL quarantine: git cannot list the repository files under CI (fail closed)")
    found = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_PARTS)
        found += [Path(directory) / f for f in sorted(files)]
    return found


def is_pypi_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if re.fullmatch(r"requirements[^/]*\.txt|[^/]*requirements[^/]*\.in|[^/]*\.constraints", name):
        return True
    return "/pylock/" in f"/{rel}" and name.endswith((".txt", ".in", ".constraints"))


def is_pylock_toml(rel: str) -> bool:
    return re.fullmatch(r"pylock(?:\.[^/]+)?\.toml", rel.rsplit("/", 1)[-1]) is not None


def is_npm_lock(rel: str) -> bool:
    return rel.rsplit("/", 1)[-1] in ("package-lock.json", "npm-shrinkwrap.json")


def skipped(rel: str, quarantine_rel: str = str(QUARANTINE)) -> bool:
    """Prose and the quarantine list itself are not scanned (module docstring)."""
    return rel == quarantine_rel or rel.startswith("docs/") or (rel.endswith(".md") and rel != "VERSIONS.md")


def lock_kind(rel: str) -> str | None:
    """The dependency lock class this gate scans a file as, or None (one rule for this gate and the release SBOM)."""
    if rel == UPSTREAM_LOCK.as_posix():
        return "upstream-artifact"
    if is_pypi_file(rel):
        return "pypi"
    if is_pylock_toml(rel):
        return "pylock-toml"
    if is_npm_lock(rel):
        return "npm"
    return None


def dependency_lock_files(root: Path) -> list[tuple[str, str]]:
    """D-UPS-27: (repository-relative path, lock kind) of every dependency lock file this gate scans, sorted.

    The release SBOM binds each by SHA-256 and the evidence verifier recomputes the same list from the checkout, so
    the quarantine gate and the release provenance share one definition of "the dependency lock files"."""
    root = Path(root)
    found = []
    for path in listed_files(root):
        rel = path.relative_to(root).as_posix()
        kind = None if skipped(rel) else lock_kind(rel)
        if kind:
            found.append((rel, kind))
    return sorted(found)


@dataclass
class Scan:
    root: Path
    texts: dict[str, str] = field(default_factory=dict)
    lock: list[tuple[int, str, str]] = field(default_factory=list)  # (line, sha, url)
    pypi_pins: list[tuple[str, int, str, str]] = field(default_factory=list)  # (file, line, pep503 name, version)
    npm_pins: list[tuple[str, str, str, str]] = field(default_factory=list)  # (file, key, name, version)
    actions: list[tuple[str, int, str, str]] = field(default_factory=list)  # (file, line, name, ref)
    errors: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def scan_repo(root: Path, quarantine_rel: str = str(QUARANTINE)) -> Scan:
    root = Path(root)
    scan = Scan(root)
    pypi_files = npm_files = workflow_files = pylock_toml = 0
    for path in listed_files(root):
        rel = path.relative_to(root).as_posix()
        if skipped(rel, quarantine_rel):
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                scan.errors.append(f"{rel}: larger than {MAX_BYTES} bytes, not scanned (fail closed)")
                continue
            data = path.read_bytes()
        except OSError as exc:
            scan.errors.append(f"{rel}: unreadable ({exc}) (fail closed)")
            continue
        if b"\0" in data:
            continue  # binary
        text = data.decode("utf-8", "replace")
        scan.texts[rel] = text
        name = rel.rsplit("/", 1)[-1]
        if rel == UPSTREAM_LOCK.as_posix():
            for n, line in enumerate(text.splitlines(), 1):
                m = LOCK_LINE.fullmatch(line.strip())
                if m:
                    scan.lock.append((n, m.group(1), m.group(2)))
        if is_pypi_file(rel):
            pypi_files += 1
            for n, line in enumerate(text.splitlines(), 1):
                m = REQ_LINE.match(line)
                if m and not line.lstrip().startswith(("-", "#")):
                    scan.pypi_pins.append((rel, n, pep503(m.group(1)), m.group(2)))
        if is_pylock_toml(rel):
            pylock_toml += 1
            scan_pylock_toml(scan, rel, text)
        if is_npm_lock(rel):
            npm_files += 1
            scan_npm_lock(scan, rel, text)
        if (rel.startswith(".github/workflows/") and name.endswith((".yml", ".yaml"))) or \
                name in ("action.yml", "action.yaml"):
            workflow_files += 1
            for m in USES.finditer(text):
                scan.actions.append((rel, _line_of(text, m.start()), m.group(1), m.group(2)))
    scan.counts = {"files": len(scan.texts), "upstream lock entries": len(scan.lock), "pypi files": pypi_files,
                   "pypi pins": len(scan.pypi_pins), "pylock.toml": pylock_toml, "npm locks": npm_files,
                   "npm packages": len(scan.npm_pins), "workflow/action files": workflow_files,
                   "action refs": len(scan.actions)}
    return scan


def scan_pylock_toml(scan: Scan, rel: str, text: str) -> None:
    if tomllib is None:
        scan.errors.append(f"{rel}: PEP 751 lock needs Python 3.11+ (tomllib) to scan (fail closed)")
        return
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        scan.errors.append(f"{rel}: cannot parse TOML: {exc} (fail closed)")
        return
    for pkg in doc.get("packages", []) if isinstance(doc, dict) else []:
        if isinstance(pkg, dict) and isinstance(pkg.get("name"), str) and isinstance(pkg.get("version"), str):
            scan.pypi_pins.append((rel, 0, pep503(pkg["name"]), pkg["version"]))


def scan_npm_lock(scan: Scan, rel: str, text: str) -> None:
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        scan.errors.append(f"{rel}: cannot parse JSON: {exc} (fail closed)")
        return
    packages = doc.get("packages") if isinstance(doc, dict) else None
    if not isinstance(packages, dict):
        scan.errors.append(f"{rel}: no `packages` map (lockfileVersion 1 is not supported; regenerate with npm 7+) "
                           "(fail closed)")
        return
    for key, meta in packages.items():
        if not isinstance(meta, dict) or meta.get("link") or not isinstance(meta.get("version"), str):
            continue
        names = set()
        if "node_modules/" in key:
            names.add(key.rsplit("node_modules/", 1)[1])
        if isinstance(meta.get("name"), str):
            names.add(meta["name"])
        for name in names:
            scan.npm_pins.append((rel, key or "(root)", name, meta["version"]))


# ---------------------------------------------------------------- matching


def _hex_hits(scan: Scan, hexval: str) -> list[str]:
    pat = re.compile(rf"(?<![0-9A-Fa-f]){hexval}(?![0-9A-Fa-f])", re.IGNORECASE)
    hits = []
    for rel, text in scan.texts.items():
        for m in pat.finditer(text):
            hits.append(f"{rel}:{_line_of(text, m.start())}")
    return hits


def _regex_hits(scan: Scan, pat: re.Pattern) -> list[str]:
    hits = []
    for rel, text in scan.texts.items():
        for m in pat.finditer(text):
            hits.append(f"{rel}:{_line_of(text, m.start())}")
    return hits


def entry_matches(entry: dict, scan: Scan) -> list[str]:
    eco, name = entry["ecosystem"], entry["name"]
    version, digest = entry.get("version"), entry.get("digest")
    hexval = DIGEST.fullmatch(digest).group(1) if digest else None
    hits: list[str] = []
    if eco == "upstream-artifact":
        lock = UPSTREAM_LOCK.as_posix()
        hits += [f"{lock}:{n} (lock entry)" for n, sha, url in scan.lock if url == name or sha == hexval]
        hits += _regex_hits(scan, re.compile(re.escape(name) + URL_END))
    elif eco == "oci-image":
        if version is not None:
            canon = hub_name(name)
            prefix = ""
            if not other_registry(canon):  # a Docker Hub name: accept the equivalent spellings
                prefix = r"(?:(?:docker\.io|index\.docker\.io|registry-1\.docker\.io)/)?"
                if "/" not in canon:
                    prefix += r"(?:library/)?"
            hits += _regex_hits(scan, re.compile(rf"(?<![A-Za-z0-9._/-]){prefix}{re.escape(canon)}:"
                                                 rf"{re.escape(version)}(?![A-Za-z0-9._-])"))
    elif eco == "pypi":
        norm = pep503(name)
        hits += [f"{f}:{n}" if n else f"{f} ([[packages]])" for f, n, pn, v in scan.pypi_pins
                 if pn == norm and v == version]
        name_re = r"[-_.]+".join(re.escape(part) for part in re.split(r"[-_.]+", name))
        inline = re.compile(rf"(?<![A-Za-z0-9._-]){name_re}(?:\[[^\]\s]*\])?\s*===?\s*{re.escape(version)}"
                            rf"(?![A-Za-z0-9.+!_-])", re.IGNORECASE)
        for rel, text in scan.texts.items():
            if is_pypi_file(rel):
                continue  # already parsed line by line above
            for m in inline.finditer(text):
                hits.append(f"{rel}:{_line_of(text, m.start())}")
    elif eco == "npm":
        hits += [f"{f} packages[{k!r}]" for f, k, n, v in scan.npm_pins if n == name and v == version]
    elif eco == "github-action":
        hits += [f"{f}:{n}" for f, n, a, ref in scan.actions if a.lower() == name.lower() and ref.lower() == version]
    if hexval:
        hits += _hex_hits(scan, hexval)
    return sorted(set(hits))


def check(root: Path, quarantine: Path | None = None, require_sources: bool = False,
          scan: Scan | None = None) -> tuple[list[str], Scan | None, int]:
    """Return (errors, scan, number of valid entries)."""
    root = Path(root)
    entries, errors = load_list(root, quarantine)
    qrel = os.path.relpath(quarantine or root / QUARANTINE, root).replace(os.sep, "/")
    scan = scan or scan_repo(root, qrel)
    errors += scan.errors
    if require_sources:
        for label, key in (("upstream artifact lock entries", "upstream lock entries"),
                           ("pypi lock pins", "pypi pins"), ("npm lock packages", "npm packages"),
                           ("workflow action refs", "action refs")):
            if not scan.counts.get(key):
                errors.append(f"no {label} found: the scanned source moved or is unreadable, so the quarantine "
                              "gate would match nothing (fail closed)")
    for entry in entries:
        hits = entry_matches(entry, scan)
        if hits:
            errors.append(f"{qrel}: entries[{entry['_index']}] ({describe(entry)}; reason: {entry['reason']}; "
                          f"source: {entry['source']}) is quarantined but still pinned at: {', '.join(hits)} — "
                          "replace or bump every pin (RELEASING.md \"Compromised dependency\")")
    return errors, scan, len(entries)


# ---------------------------------------------------------------- built-in negative self-test


def real_pins(scan: Scan) -> dict[str, dict]:
    """One real pin per ecosystem from the scanned repository, as a quarantine entry."""
    base = {"reason": "self-test", "source": "self-test", "date": "2026-12-14", "issue": "#103"}
    pins: dict[str, dict] = {}
    if scan.lock:
        _, sha, url = scan.lock[0]
        pins["upstream-artifact"] = dict(base, ecosystem="upstream-artifact", name=url)
        pins["upstream-artifact-digest"] = dict(base, ecosystem="upstream-artifact",
                                                name="https://example.invalid/" + "self-test-" + sha[:12],
                                                digest=f"sha256:{sha}")
    versions = scan.texts.get("VERSIONS.md", "")
    m = re.search(r"([a-z0-9][a-z0-9./_-]*):([A-Za-z0-9._-]+)@sha256:([0-9a-f]{64})", versions)
    if m:
        pins["oci-image"] = dict(base, ecosystem="oci-image", name=m.group(1), version=m.group(2))
        pins["oci-image-digest"] = dict(base, ecosystem="oci-image", name=m.group(1), digest=f"sha256:{m.group(3)}")
    if scan.pypi_pins:
        f, _, name, version = scan.pypi_pins[0]
        pins["pypi"] = dict(base, ecosystem="pypi", name=name, version=version)
    regs = [p for p in scan.npm_pins if p[1].startswith("node_modules/")]
    if regs:
        f, _, name, version = regs[0]
        pins["npm"] = dict(base, ecosystem="npm", name=name, version=version)
    if scan.actions:
        _, _, name, ref = next((a for a in scan.actions if re.fullmatch(r"[0-9a-f]{40}", a[3])), scan.actions[0])
        pins["github-action"] = dict(base, ecosystem="github-action", name=name, version=ref)
    return pins


def _altered(entry: dict) -> dict:
    out = dict(entry)
    if "digest" in out:
        hexval = out["digest"][7:]
        out["digest"] = "sha256:" + ("0" if hexval[0] != "0" else "1") + hexval[1:]
    if out["ecosystem"] == "upstream-artifact" and "digest" not in out:
        out["name"] = out["name"] + ".quarantine-self-test"
    elif "version" in out:
        v = out["version"]
        out["version"] = ("0" if v[0] != "0" else "1") + v[1:] if out["ecosystem"] == "github-action" else v + "9"
    return out


def self_test(scan: Scan) -> list[str]:
    failures = []
    pins = real_pins(scan)
    for eco in ECOSYSTEMS:
        if eco not in pins:
            failures.append(f"self-test: no real {eco} pin found to quarantine (fail closed)")
    for label, entry in sorted(pins.items()):
        valid, errs = validate_list({"entries": [entry]}, "self-test")
        if errs or not valid:
            failures.append(f"self-test {label}: generated entry is invalid: {errs}")
            continue
        if not entry_matches(valid[0], scan):
            failures.append(f"self-test {label}: quarantining the real pin {describe(entry)} did not fail the gate")
        other, errs = validate_list({"entries": [_altered(entry)]}, "self-test")
        if errs or not other:
            failures.append(f"self-test {label}: altered entry is invalid: {errs}")
        elif entry_matches(other[0], scan):
            failures.append(f"self-test {label}: {describe(other[0])} matched although nothing pins it "
                            "(matching is not exact)")
    return failures


def main(argv: list[str]) -> int:
    root = REPO_ROOT
    errors, scan, n = check(root, require_sources=True)
    failures = self_test(scan) if scan else []
    for message in errors + failures:
        print(f"FAIL quarantine: {message}")
    if errors or failures:
        return 1
    counts = ", ".join(f"{k}={v}" for k, v in scan.counts.items())
    print(f"PASS quarantine: {n} reviewed entries, 0 matching pins ({counts}); "
          f"self-test quarantined {len(real_pins(scan))} real pins across {len(ECOSYSTEMS)} ecosystems and each "
          "failed the gate (D-UPS-26)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
