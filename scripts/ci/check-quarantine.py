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
     URL / hash anywhere in a scanned file (Dockerfile verified downloads, Vagrant box lock).
     URLs compare after RFC 3986 normalisation (see canon_url): scheme and host case, default
     port, http/https, userinfo, percent-encoding of unreserved characters and hex case,
     trailing slash, fragment; an entry without a query also matches the URL with any query.
     A redirect target (github.com release download vs objects.githubusercontent.com)
     is a different URL: quarantine by `digest`, which matches whatever the spelling;
   - oci-image: the digest anywhere in a scanned file (VERSIONS.md records, Dockerfile FROM,
     chart values and templates, bootstrap and test images), or `<name>:<tag>` as an image
     reference (Docker Hub `docker.io/` and `library/` prefixes are the same name; also after
     `docker://` as in a workflow `uses: docker://img:tag`), also behind
     a mirror prefix that names the source registry as a path segment
     (`mirror.example/docker.io/library/nginx:1.2`); a mirror path without the source registry
     (`harbor.local/hub-proxy/library/nginx:1.2`) is not matched by tag, only by digest;
   - pypi: an `==`/`===` clause of a requirement's specifier list (`name>=1,==1.2.3`,
     `name (==1.2.3)`, `name[a, b]==1.2.3`; PEP 503 name normalisation; extras and markers
     ignored; backslash-continued lines joined exactly as join_lines in pip does, and backslash-newlines
     removed as a shell does for inline pins) in requirements / constraints / pylock files or
     inline in any scanned file, `[[packages]]`
     in a PEP 751 `pylock*.toml`, or a digest in a `--hash` line. Versions compare after PEP 440
     normalisation (see pep440_key): `1.0` == `1.0.0` == `v1.0`, `1.0RC1` == `1.0rc1`,
     `1.0-post1` == `1.0.post1`; local labels as in pypi_version_matches, and a `==1.0.*`
     prefix pin matches every entry version it admits. `name @ url` direct references match by
     digest only;
   - npm: a `packages` entry of a package-lock.json / npm-shrinkwrap.json with that name
     (path-derived or the alias target `name`) and version;
   - github-action: `uses: <name>@<sha>` in .github/workflows and any action.yml (block style,
     flow mapping `- { uses: ... }` or quoted key `"uses":`), where an
     entry `owner/repo[/path]` also matches every path below it (composite sub-actions
     `owner/repo/sub@sha`, reusable workflows `owner/repo/.github/workflows/x.yml@sha`) and
     compares case-insensitively, as GitHub does (`.`, empty and `..` path segments normalised);
3. runs a built-in negative self-test against the real repository: for each ecosystem one real
   pin is turned into a quarantine entry and must make the gate fail, and the same entry with a
   different version/digest must not (criterion 8 of #103: a yanked version fails CI).

Scanned files: everything Git tracks or does not ignore (a directory walk without Git), except
prose Markdown (`*.md` other than VERSIONS.md), `docs/` and the quarantine list itself. Files up
to MAX_BYTES are scanned as text even when they contain NUL bytes; above it a file with a NUL byte
is skipped as binary, and an oversized text file or recognised manifest (lock file, workflow or
action file, Dockerfile, VERSIONS.md) fails closed.

Not covered (quarantine by digest where the advisory gives one): files under `docs/` and prose
Markdown; oversized binaries; URL dot segments, IDNA host forms, reserved escapes (`%2F`) and
redirects to another host; YAML folded or literal `uses: >-` values; image proxy paths that do not name the source registry and tags split
across YAML keys; PyPI range clauses (`>=`, `~=`, `!=`) and `name @ url` references; references
built at run time. The gate does not discover compromises; it enforces the entries a reviewer
adds. Transitive dependencies are covered only as far as the scanned lock files list them.
"""
from __future__ import annotations

import bisect
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.parse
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
REQ_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*")
SPEC_OP = r"(?:===|==|!=|~=|<=|>=|<|>)"
SPEC_VER = r"[A-Za-z0-9.+!_*-]+"
SPEC_CLAUSE = re.compile(rf"\s*({SPEC_OP})\s*({SPEC_VER})")
SPEC_LIST = rf"{SPEC_OP}\s*{SPEC_VER}(?:\s*,\s*{SPEC_OP}\s*{SPEC_VER})*"
# A `uses:` key in block style (`- uses:`, `uses:`), in a flow mapping (`- { name: x, uses: ... }`) or quoted.
USES = re.compile(r"(?:^[ \t]*(?:-[ \t]*)?|[{,][ \t]*)[\"']?uses[\"']?[ \t]*:[ \t]*[\"']?([^@\s\"'#,{}]+)@([^\s\"'#,{}]+)",
                  re.MULTILINE)
DOCKER_HUB = ("docker.io/", "index.docker.io/", "registry-1.docker.io/")
URL_END = r"(?![A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-])"
URL_TOKEN = re.compile(r"(?<![A-Za-z0-9+.-])https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", re.IGNORECASE)
URL_TRAIL = ".,;:!?'\")]}*"
# PEP 440 appendix B pattern (the canonical public/local version grammar), matched case-insensitively.
PEP440 = re.compile(r"""
    v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?P<post>(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?
    (?P<dev>[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?
""", re.VERBOSE | re.IGNORECASE)
PEP440_PREFIX = re.compile(r"v?(?:([0-9]+)!)?([0-9]+(?:\.[0-9]+)*)\.\*", re.IGNORECASE)
PRE_LETTER = {"alpha": "a", "a": "a", "beta": "b", "b": "b", "c": "rc", "rc": "rc", "pre": "rc", "preview": "rc"}
MANIFEST_NAMES = ("action.yml", "action.yaml")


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


def pep440_key(version: str) -> tuple | None:
    """PEP 440 normal form as a comparable key, or None when `version` is not a PEP 440 version.

    Covers what `packaging.version.Version` equality covers (packaging is not a CI dependency):
    a leading `v`, the epoch, trailing-zero release equivalence (`1.0` == `1.0.0.0`), pre/post/dev
    spelling and case (`alpha`/`a`, `c`/`pre`/`preview`/`rc`, `rev`/`r`/`post`, the implicit
    `1.0-1` post release, `-`/`_`/`.` separators, a missing number meaning 0) and the local label
    (lower case, separators as `.`, numeric segments as integers). Not covered: legacy
    (non-PEP 440) versions, which then compare as lower-cased exact strings."""
    m = PEP440.fullmatch(version.strip())
    if not m:
        return None
    release = [int(x) for x in m.group("release").split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    pre = (PRE_LETTER[m.group("pre_l").lower()], int(m.group("pre_n") or 0)) if m.group("pre") else None
    post = None
    if m.group("post"):
        post = int(m.group("post_n1") or m.group("post_n2") or 0)
    dev = int(m.group("dev_n") or 0) if m.group("dev") else None
    local = None
    if m.group("local"):
        local = tuple(int(p) if p.isdigit() else p.lower() for p in re.split(r"[-_.]", m.group("local")))
    return (int(m.group("epoch") or 0), tuple(release), pre, post, dev, local)


def pypi_version_matches(entry_version: str, pinned: str) -> bool:
    """True when a pinned `==`/`===` version admits the quarantined entry version (PEP 440 semantics).

    Equal normal forms match. A pin without a local label admits every local build of that version
    (PEP 440: the specifier `==1.0` matches the candidate `1.0+cpu`), so an entry `1.0+cpu` matches the
    pin `==1.0`. An entry without a local label also matches a pin with one (`1.0` vs `==1.0+cpu`): a
    deliberate, conservative over-match, since a local build of a quarantined release is treated as
    quarantined. Two local labels must be equal. A `==X.Y.*` prefix pin matches every entry version
    whose zero-padded release starts with X.Y (pre/post/dev releases included). Non-PEP 440 strings
    compare case-insensitively and exactly."""
    pinned = pinned.strip()
    entry = pep440_key(entry_version)
    prefix = PEP440_PREFIX.fullmatch(pinned)
    if prefix:
        if entry is None:
            return False
        want = [int(x) for x in prefix.group(2).split(".")]
        have = list(entry[1]) + [0] * max(0, len(want) - len(entry[1]))
        return entry[0] == int(prefix.group(1) or 0) and have[:len(want)] == want
    pin = pep440_key(pinned)
    if entry is None or pin is None:
        return entry_version.strip().lower() == pinned.lower()
    if entry[5] is None or pin[5] is None:
        return entry[:5] == pin[:5]
    return entry == pin


def exact_versions(spec: str) -> list[str]:
    """The versions of every `==`/`===` clause in a PEP 508 specifier list (`>=1.0,==1.2.3`, `(==1.2.3)`)."""
    spec = spec.strip()
    if spec.startswith("("):
        spec = spec[1:].split(")", 1)[0]
    out = []
    for clause in spec.split(","):
        m = SPEC_CLAUSE.match(clause)
        if m and m.group(1) in ("==", "==="):
            out.append(m.group(2).rstrip("."))
    return out


PIP_COMMENT = re.compile(r"(^|\s+)#.*$")  # pip._internal.req.req_file.COMMENT_RE


def logical_lines(text: str):
    """(first line number, joined text) of a requirements file, built like the installer builds them.

    Mirrors join_lines and ignore_comments of pip (pip._internal.req.req_file): a line ending in
    `\\` continues onto the next unless it is a comment line; continued lines are joined with no
    separator (so `x=\\` + `=1.0` is `x==1.0`); a comment line ends the logical line; comments are
    then removed.
    """
    start, buf = None, []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.endswith("\\") or PIP_COMMENT.match(line):
            if PIP_COMMENT.match(line):
                line = " " + line
            if buf:
                buf.append(line)
                yield start, PIP_COMMENT.sub("", "".join(buf)).strip()
                buf = []
            else:
                yield n, PIP_COMMENT.sub("", line).strip()
        else:
            if not buf:
                start = n
            buf.append(line.strip("\\"))
    if buf:
        yield start, PIP_COMMENT.sub("", "".join(buf)).strip()


def shell_joined(text: str) -> tuple[str, list[int]]:
    """`text` with every backslash-newline removed, as a shell joins continued lines, and the positions
    (in the joined text) where one was removed, for mapping a match back to its original line."""
    out, cuts, last = [], [], 0
    for m in re.finditer(r"\\\r?\n", text):
        out.append(text[last:m.start()])
        cuts.append(sum(len(part) for part in out))
        last = m.end()
    out.append(text[last:])
    return "".join(out), cuts


def requirement_pins(line: str) -> tuple[str, list[str]] | None:
    """(PEP 503 name, exact versions) of one logical requirements line, or None (option, comment, URL).

    Option tokens (`--hash=...`, `--config-settings=...`) are dropped wherever they stand, so a version
    clause after them still counts (fail closed: the installer itself would ignore it)."""
    line = line.split(";", 1)[0].strip()
    if not line or line.startswith("-"):
        return None
    line = " ".join(token for token in line.split() if not token.startswith("-"))
    m = REQ_NAME.match(line)
    if not m or line[m.end():].lstrip().startswith("@"):  # `name @ url` direct reference: digest only
        return None
    return pep503(m.group(1)), exact_versions(line[m.end():])


def canon_url(url: str) -> str | None:
    """RFC 3986 normal form used to compare upstream URLs, or None when `url` does not parse.

    Lower-cases the scheme and host, treats http as https, drops userinfo (credentials, not part of
    the resource), default ports (80, 443), the fragment and trailing slashes of the path, decodes percent-encoded unreserved
    characters (`%7E` -> `~`) and upper-cases the hex of the remaining escapes. Reserved escapes
    such as `%2F` stay distinct from `/` (RFC 3986 section 6.2.2.2). Not covered: dot segments
    (`/a/../b`), IDNA host forms and redirects to another host."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port not in (80, 443):
        host += f":{port}"

    def pct(text: str) -> str:
        def fix(m: re.Match) -> str:
            ch = chr(int(m.group(1), 16))
            return ch if re.fullmatch(r"[A-Za-z0-9._~-]", ch) else "%" + m.group(1).upper()
        return re.sub(r"%([0-9A-Fa-f]{2})", fix, text)

    path = pct(parts.path).rstrip("/")
    query = pct(parts.query)
    return f"https://{host}{path}" + (f"?{query}" if query else "")


def url_forms(url: str) -> set[str]:
    """Canonical forms a pinned URL matches: its normal form and, when it has a query, the form without it.

    So an entry without a query matches the same path with any query (a conservative over-match); an
    entry with a query matches only that query."""
    forms = set()
    for candidate in (url, url.rstrip(URL_TRAIL)):
        canon = canon_url(candidate)
        if canon:
            forms |= {canon, canon.split("?", 1)[0]}
    return forms


def action_repo_path(name: str) -> tuple[str, str]:
    """(owner/repo lower-cased, normalised sub-path) of a `uses:` name or a github-action entry name.

    Empty and `.` path segments are dropped and `..` is resolved, so `owner/repo/./x` and
    `owner/repo//x` are `owner/repo/x`."""
    segments = name.strip().split("/")
    path: list[str] = []
    for seg in segments[2:]:
        if seg in ("", "."):
            continue
        if seg == "..":
            if path:
                path.pop()
            continue
        path.append(seg)
    return "/".join(segments[:2]).lower(), "/".join(path)


def action_matches(entry_name: str, used: str) -> bool:
    """An entry `owner/repo[/path]` matches `uses:` of that path or any path below it (case-insensitive)."""
    repo, path = action_repo_path(entry_name)
    used_repo, used_path = action_repo_path(used)
    if repo != used_repo:
        return False
    path, used_path = path.lower().strip("/"), used_path.lower().strip("/")
    return not path or used_path == path or used_path.startswith(path + "/")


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
        ident = {"pypi": lambda: pep503(name), "oci-image": lambda: hub_name(name),
                 "github-action": lambda: name.lower().rstrip("/"),
                 "upstream-artifact": lambda: canon_url(name) or name}.get(eco, lambda: name)()
        vkey = (pep440_key(version) or version.lower()) if eco == "pypi" and isinstance(version, str) else version
        key = (eco, ident, vkey, digest)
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


def is_workflow_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return (rel.startswith(".github/workflows/") and name.endswith((".yml", ".yaml"))) or name in MANIFEST_NAMES


def is_dockerfile(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return name in ("dockerfile", "containerfile") or name.startswith(("dockerfile.", "containerfile.")) or \
        name.endswith((".dockerfile", ".containerfile"))


def is_manifest(rel: str) -> bool:
    """A file that pins dependencies: it must be scanned, so an oversized one fails closed."""
    return lock_kind(rel) is not None or is_workflow_file(rel) or is_dockerfile(rel) or rel == "VERSIONS.md"


def _has_nul(path: Path, chunk: int = 1024 * 1024) -> bool:
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                return False
            if b"\0" in block:
                return True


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
    _urls: list[tuple[str, int, set[str]]] | None = None
    _joined: dict[str, tuple[str, list[int]]] = field(default_factory=dict)

    def joined(self, rel: str) -> tuple[str, list[int]]:
        """shell_joined(text of `rel`), computed once per file."""
        if rel not in self._joined:
            self._joined[rel] = shell_joined(self.texts[rel])
        return self._joined[rel]

    def urls(self) -> list[tuple[str, int, set[str]]]:
        """(file, line, canonical forms) of every http(s) URL in the scanned texts, computed once."""
        if self._urls is None:
            self._urls = []
            for rel, text in self.texts.items():
                for m in URL_TOKEN.finditer(text):
                    forms = url_forms(m.group(0))
                    if forms:
                        self._urls.append((rel, _line_of(text, m.start()), forms))
        return self._urls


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
                # An oversized binary (NUL byte) is skipped; an oversized text file or manifest could hide a pin.
                if not is_manifest(rel) and _has_nul(path):
                    continue
                scan.errors.append(f"{rel}: larger than {MAX_BYTES} bytes, not scanned (fail closed)")
                continue
            data = path.read_bytes()
        except OSError as exc:
            scan.errors.append(f"{rel}: unreadable ({exc}) (fail closed)")
            continue
        # Files up to MAX_BYTES are scanned as text even with NUL bytes, so one NUL cannot hide a pin.
        text = data.decode("utf-8", "replace")
        scan.texts[rel] = text
        if rel == UPSTREAM_LOCK.as_posix():
            for n, line in enumerate(text.splitlines(), 1):
                m = LOCK_LINE.fullmatch(line.strip())
                if m:
                    scan.lock.append((n, m.group(1), m.group(2)))
        if is_pypi_file(rel):
            pypi_files += 1
            for n, line in logical_lines(text):
                parsed = requirement_pins(line)
                for version in parsed[1] if parsed else []:
                    scan.pypi_pins.append((rel, n, parsed[0], version))
        if is_pylock_toml(rel):
            pylock_toml += 1
            scan_pylock_toml(scan, rel, text)
        if is_npm_lock(rel):
            npm_files += 1
            scan_npm_lock(scan, rel, text)
        if is_workflow_file(rel):
            workflow_files += 1
            for m in USES.finditer(text):
                scan.actions.append((rel, _line_of(text, m.start(1)), m.group(1), m.group(2)))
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
        want = canon_url(name)
        hits += [f"{lock}:{n} (lock entry)" for n, sha, url in scan.lock
                 if url == name or sha == hexval or (want is not None and want in url_forms(url))]
        hits += _regex_hits(scan, re.compile(re.escape(name) + URL_END))
        if want is not None:
            hits += [f"{rel}:{n}" for rel, n, forms in scan.urls() if want in forms]
    elif eco == "oci-image":
        if version is not None:
            canon = hub_name(name)
            # A mirror prefix (registry host and optional path) is accepted only in front of the explicit
            # source registry, so `mirror/docker.io/library/nginx` matches `nginx` but `quay.io/x/nginx` does not.
            mirror = r"[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]+)?/(?:[a-z0-9][a-z0-9._-]*/)*"
            if other_registry(canon):
                ref = rf"(?:{mirror})?{re.escape(canon)}"
            else:  # a Docker Hub name: accept the equivalent spellings
                hub = r"(?:docker\.io|index\.docker\.io|registry-1\.docker\.io)/"
                lib = r"(?:library/)?" if "/" not in canon else ""
                ref = rf"(?:(?:{mirror})?{hub})?{lib}{re.escape(canon)}"
            start = r"(?:(?<=docker://)|(?<![A-Za-z0-9._/-]))"  # `uses: docker://img:tag` is an image reference
            hits += _regex_hits(scan, re.compile(rf"{start}{ref}:{re.escape(version)}(?![A-Za-z0-9._-])"))
    elif eco == "pypi":
        norm = pep503(name)
        hits += [f"{f}:{n}" if n else f"{f} ([[packages]])" for f, n, pn, v in scan.pypi_pins
                 if pn == norm and pypi_version_matches(version, v)]
        name_re = r"[-_.]+".join(re.escape(part) for part in re.split(r"[-_.]+", name))
        inline = re.compile(rf"(?<![A-Za-z0-9._-]){name_re}(?:\s*\[[^\]\n]*\])?\s*(\(?\s*{SPEC_LIST})",
                            re.IGNORECASE)
        for rel, text in scan.texts.items():
            if is_pypi_file(rel):
                continue  # already parsed line by line above
            joined, cuts = scan.joined(rel)  # an install argument `x=\<newline>=1.0` reads as x==1.0
            for m in inline.finditer(joined):
                if any(pypi_version_matches(version, v) for v in exact_versions(m.group(1))):
                    orig = m.start() + 2 * bisect.bisect_right(cuts, m.start())
                    hits.append(f"{rel}:{_line_of(text, orig)}")
    elif eco == "npm":
        hits += [f"{f} packages[{k!r}]" for f, k, n, v in scan.npm_pins if n == name and v == version]
    elif eco == "github-action":
        hits += [f"{f}:{n}" for f, n, a, ref in scan.actions if action_matches(name, a) and ref.lower() == version]
    if hexval:
        hits += _hex_hits(scan, hexval)
    return sorted(set(hits))


def containment_warnings(entries: list[dict]) -> list[str]:
    """github-action entries with the same SHA where one path contains the other (the narrower one is redundant)."""
    out = []
    actions = [e for e in entries if e["ecosystem"] == "github-action"]
    for a in actions:
        for b in actions:
            if a is not b and a["version"].lower() == b["version"].lower() and action_matches(a["name"], b["name"]) \
                    and not action_matches(b["name"], a["name"]):
                out.append(f"entries[{b['_index']}] ({describe(b)}) is already covered by entries[{a['_index']}] "
                           f"({describe(a)})")
    return out


def check(root: Path, quarantine: Path | None = None, require_sources: bool = False,
          scan: Scan | None = None, warnings: list[str] | None = None) -> tuple[list[str], Scan | None, int]:
    """Return (errors, scan, number of valid entries); non-fatal notes go to `warnings` when given."""
    root = Path(root)
    entries, errors = load_list(root, quarantine)
    if warnings is not None:
        warnings += containment_warnings(entries)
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


def _respelled(entry: dict) -> dict | None:
    """An equivalent spelling of a real-pin entry that must match too (normalisation self-test), or None."""
    eco, out = entry["ecosystem"], dict(entry)
    if eco == "github-action":
        out["name"] = entry["name"].upper()
    elif eco == "pypi" and PEP440.fullmatch(entry["version"]):
        v, m = entry["version"], PEP440.fullmatch(entry["version"])
        out["version"] = "v" + (v[:m.end("release")] + ".0" + v[m.end("release"):]).upper()  # 1.2rc1 -> v1.2.0RC1
    elif eco == "oci-image" and "version" in entry and not other_registry(hub_name(entry["name"])):
        canon = hub_name(entry["name"])
        out["name"] = "docker.io/" + ("library/" if "/" not in canon else "") + canon
    elif eco == "upstream-artifact" and "digest" not in entry:
        parts = urllib.parse.urlsplit(entry["name"])
        out["name"] = urllib.parse.urlunsplit((parts.scheme, parts.netloc.upper(), parts.path + "/", parts.query, ""))
    else:
        return None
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
        variant = _respelled(entry)
        if variant is not None and not entry_matches(dict(variant, _index=0), scan):
            failures.append(f"self-test {label}: the equivalent spelling {describe(variant)} did not fail the gate")
        other, errs = validate_list({"entries": [_altered(entry)]}, "self-test")
        if errs or not other:
            failures.append(f"self-test {label}: altered entry is invalid: {errs}")
        elif entry_matches(other[0], scan):
            failures.append(f"self-test {label}: {describe(other[0])} matched although nothing pins it "
                            "(matching is not exact)")
    return failures


def main(argv: list[str]) -> int:
    root = REPO_ROOT
    warnings: list[str] = []
    errors, scan, n = check(root, require_sources=True, warnings=warnings)
    for message in warnings:
        print(f"WARN quarantine: {message}")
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
