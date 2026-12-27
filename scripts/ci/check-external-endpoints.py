#!/usr/bin/env python3
"""Issue #36 static slice: inventory + ratchet of external network dependencies (stdlib + PyYAML).

Derives, ONLY from this repository, the external hosts that install/deploy/run-time code reaches
and diffs the (host, phase) set against scripts/ci/external-endpoints-baseline.yaml.
Inclusion in the baseline is an inventory FACT, never an approval, and this gate defines no
restricted-profile allowlist or per-data-class residency (those are open policy decisions).

Sources (a phase is derived from the file path):
  host-install     Vagrantfile, Makefile, configs/cluster.env (BOX_URL: the Vagrant box catalog, D-UPS-13),
                   scripts/**/*.sh except scripts/gitops/
  deploy-bootstrap scripts/gitops/**/*.sh
  gitops-sync      gitops/apps/** (ArgoCD Application repoURL / chart repos)
  pod-runtime      gitops/charts/** non-image URLs and pip installs run inside pods
  image-registry   registry host of every `image` in `helm template` of both charts (the
                   check-image-tag-immutability.py render combos) and Airflow DAG image=
  demo-build       demo/**/Dockerfile* (FROM registry, pip)
Excluded: .github/workflows (CI-only, not a platform dependency), scripts/*.py / scripts/ci /
scripts/release / research (developer and CI tooling), docs and tests.

D1 (extraction is deliberately conservative and line based): a line is skipped when it is a
comment, an echo/printf/log_*/print message, or the URL host is internal (no dot, localhost, an
IP, *.svc, *.cluster.local, *.beluga.internal) or templated ($, {, <, trailing dot). Implicit
endpoints without a literal URL are mapped by fixed rules: a Python package install -> pypi.org +
files.pythonhosted.org, an apt package install/update -> apt-os-mirrors (reserved non-hostname placeholder, D2),
config.vm.box -> app.vagrantup.com unless the Vagrantfile also sets config.vm.box_url (then the box comes
from that catalog, inventoried from configs/cluster.env), a bare image name -> docker.io.
Known limits (cost of D1): a URL inside a heredoc or string that merely documents a host can still
match; a host assembled from variables is invisible; hosts that upstream manifests, charts or the
installer scripts themselves contact (get-helm-3, k3s, Strimzi/cert-manager/Argo CD images, ...)
are NOT derivable from this repo. Escape hatch for a false positive: fix the line so it is a
comment/echo, or add the baseline entry with a reason (the diff is reviewed).

Ratchet: a (host, phase) found but not in the baseline FAILS; a baseline entry no longer found
FAILS too (stale; delete it so the list only shrinks, like image-digest-baseline.yaml); a baseline
host missing from either docs/external-dependencies*.md FAILS. `--report` prints the evidence.

Non-URL network dependencies (#45 follow-up, D-NET-1): the baseline's `network_endpoints` list records
endpoints that have no URL, with host, protocol, port, environment, scope and reason. The only rule today
is time synchronization: every `server`/`pool` directive approved for a managed environment in
configs/time-sync/policy.yaml (the single source, validated by check-time-sync.py's own policy check) is
an NTP endpoint udp/123 in phase node-runtime. The list must equal that derived set exactly: a missing
entry, a wrong protocol or port, and an entry the policy does not approve all FAIL, as does a scope that
differs from the address (169.254.0.0/16 and fe80::/10 are `link-local`, i.e. not external egress; anything
else is `external`). Hosts compare as exact strings, so a non-canonical spelling (trailing dot, uncompressed
IPv6; uppercase in the baseline, the policy's names are case-folded) FAILS with the reason. Each doc must hold exactly one
network-endpoint table, found by its header (Host | Protocol/port | Environment | Scope, in Korean in the -ko
doc), whose rows equal the baseline cell for cell (`host`, protocol/port, `environment`, scope): a missing,
duplicate, extra or malformed row FAILS. Rows inside code fences or HTML comments, and prose, do not count.
Cost: a non-URL dependency other than NTP needs a new derivation rule here before it can be listed.
Limit: time sources that the OS image itself configures (box sources.d files, Ubuntu NTS pools) are not
derivable from this repository and are documented, not machine-checked (docs/external-dependencies.md).
"""
from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: install requirements-ci.txt with --require-hashes for PyYAML", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = Path(__file__).resolve().parent / "external-endpoints-baseline.yaml"
DOCS = ("docs/external-dependencies.md", "docs/external-dependencies-ko.md")
PHASES = ("host-install", "deploy-bootstrap", "gitops-sync", "pod-runtime", "image-registry", "demo-build")

# optional userinfo is skipped so `https://user@evil.example.net/` yields the real host, not `user`;
# greedy up to the LAST `@` of the authority (RFC 3986 / curl), and an empty userinfo (`https://@host`) still matches
URL = re.compile(r"(?:https?|ftp|ssh)://(?:[^/\s?#]*@)?([A-Za-z0-9][A-Za-z0-9.-]*)")
GIT_SSH = re.compile(r"\bgit@([A-Za-z0-9][A-Za-z0-9.-]*):")
HOST_OK = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
# D2: reserved NON-hostname placeholders for implicit endpoints whose real host is not derivable from
# the repo (apt mirrors come from the OS sources). Only these may appear in the baseline without a dot.
IMPLICIT_PSEUDO_HOSTS = frozenset({"apt-os-mirrors"})
SOURCE_ROOTS = (("scripts", "scripts/**/*.sh"), ("gitops/apps", "gitops/apps/**/*"),
                ("gitops/charts", "gitops/charts/**/*"), ("demo", "demo/**/Dockerfile*"))
IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
INTERNAL_SUFFIXES = (".svc", ".cluster.local", ".beluga.internal")
MESSAGE_LINE = re.compile(r"^\s*@?(?:echo|printf|log_\w+|print)\b")
TRAILING_COMMENT = re.compile(r"\s#.*$")
MESSAGE_ARG = re.compile(r"\b(?:echo|printf|log_\w+)\s+(?:\"[^\"]*\"|'[^']*')")
IMPLICIT_RULES = (
    (re.compile(r"\b(?:pip3?|uv\s+pip)\s+install\b"), ("pypi.org", "files.pythonhosted.org")),
    (re.compile(r"\bapt(?:-get)?\s+(?:-\S+\s+)*(?:install|update)\b"), ("apt-os-mirrors",)),
)
# D-NP-ORCH-2 (#125): a Python package install whose own command (up to the next shell separator on the
# line) carries --no-index and no find-links source contacts no index, so it is no PyPI endpoint. Same rule
# as the D5 egress preflight in check-k8s-security-baseline.py. Cost: one more rule; escape hatch: none needed
# (dropping --no-index makes the line count again).
SHELL_COMMAND_END = re.compile(r"&&|\|\||[;|]")


def offline_install(match: re.Match) -> bool:
    if "pip" not in match.group(0):  # the apt rule has no offline form here
        return False
    tokens = SHELL_COMMAND_END.split(match.string[match.end():], maxsplit=1)[0].split()
    return "--no-index" in tokens and not any(t.startswith(("--find-links", "-f")) for t in tokens)


VAGRANT_BOX = re.compile(r"^\s*config\.vm\.box\s*=")
VAGRANT_BOX_URL = re.compile(r"^\s*config\.vm\.box_url\s*=", re.M)
DOCKER_FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)

TIME_POLICY = "configs/time-sync/policy.yaml"
NETWORK_FIELDS = ("host", "protocol", "port", "environment", "scope", "reason")
NETWORK_PROTOCOLS = ("udp", "tcp")
NETWORK_SCOPES = ("external", "link-local")
NTP = ("udp", 123)
# The network-endpoint table in each doc, found by its header (the first four columns; more may follow).
NETWORK_TABLE_HEADERS = {
    "docs/external-dependencies.md": ("Host", "Protocol/port", "Environment", "Scope"),
    "docs/external-dependencies-ko.md": ("호스트", "프로토콜/포트", "환경", "범위"),
}


def _load_time_sync():
    spec = importlib.util.spec_from_file_location(
        "check_time_sync", Path(__file__).resolve().parent / "check-time-sync.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_immutability():
    spec = importlib.util.spec_from_file_location(
        "check_image_tag_immutability", Path(__file__).resolve().parent / "check-image-tag-immutability.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _read_baseline(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{path}: invalid YAML: {error}") from error
    if (not isinstance(data, dict) or set(data) != {"endpoints", "network_endpoints"}
            or not isinstance(data["endpoints"], list) or not isinstance(data["network_endpoints"], list)):
        raise ValueError(f"{path}: must be a mapping with exactly the keys 'endpoints' and 'network_endpoints', "
                         "each holding a list")
    return data


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def address_scope(host: str) -> str:
    """`link-local` for an IPv4/IPv6 link-local literal (169.254.0.0/16, fe80::/10; not external egress), else `external`."""
    try:
        return "link-local" if ipaddress.ip_address(host).is_link_local else "external"
    except ValueError:
        return "external"


def canonical_host_error(host: str) -> str | None:
    """Why `host` is not in the one spelling the inventory compares exactly, or None if it is.

    Canonical: a lowercase dotted hostname without a trailing dot, or an IP literal as Python prints it
    (compressed lowercase IPv6). Comparison is exact string equality, so any other spelling could never match.
    """
    if is_ip_literal(host):
        canonical = str(ipaddress.ip_address(host))
        return None if host == canonical else f"non-canonical IP literal (write `{canonical}`)"
    if host.endswith("."):
        return "trailing dot (write it without the dot)"
    if host != host.lower():
        return f"uppercase letters (write `{host.lower()}`)"
    if not HOST_OK.fullmatch(host):
        return "not a dotted hostname or IP literal"
    return None


NetworkKey = tuple[str, str, int, str]  # (host, protocol, port, environment)


def load_network_baseline(path: Path) -> dict[NetworkKey, dict]:
    """Strictly validate `network_endpoints`; raises ValueError (fail closed) on any defect."""
    entries: dict[NetworkKey, dict] = {}
    for index, item in enumerate(_read_baseline(path)["network_endpoints"], 1):
        where = f"{path}: network endpoint #{index}"
        if not isinstance(item, dict) or set(item) != set(NETWORK_FIELDS):
            raise ValueError(f"{where} must be a mapping with exactly {', '.join(NETWORK_FIELDS)}")
        host, protocol, port, env, scope, reason = (item[k] for k in NETWORK_FIELDS)
        if not all(isinstance(v, str) for v in (host, protocol, env, scope, reason)):
            raise ValueError(f"{where}: host, protocol, environment, scope and reason must be strings")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"{where} ({host}): port must be an integer 1-65535")
        problem = canonical_host_error(host)
        if problem:
            raise ValueError(f"{where}: host `{host}` is not canonical: {problem}")
        if protocol not in NETWORK_PROTOCOLS:
            raise ValueError(f"{where} ({host}): unknown protocol {protocol!r}; expected one of {', '.join(NETWORK_PROTOCOLS)}")
        if scope not in NETWORK_SCOPES:
            raise ValueError(f"{where} ({host}): unknown scope {scope!r}; expected one of {', '.join(NETWORK_SCOPES)}")
        if scope != address_scope(host):
            raise ValueError(f"{where} ({host}): scope {scope!r} does not match the address (expected {address_scope(host)!r})")
        if not env.strip() or not reason.strip():
            raise ValueError(f"{where} ({host}): empty environment or reason")
        key = (host, protocol, port, env)
        if key in entries:
            raise ValueError(f"{path}: duplicate network endpoint {host} {protocol}/{port} in environment {env}")
        entries[key] = item
    return entries


def ntp_endpoints(root: Path) -> dict[NetworkKey, str]:
    """NTP endpoints derived from configs/time-sync/policy.yaml; raises ValueError (fail closed) on any defect."""
    path = root / TIME_POLICY
    if not path.is_file():
        raise ValueError(f"{TIME_POLICY}: missing (the NTP endpoints derive from it)")
    try:
        policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{TIME_POLICY}: invalid YAML: {error}") from error
    policy_errors: list[str] = []
    managed = _load_time_sync().check_policy(policy, policy_errors)
    if policy_errors or not managed:
        raise ValueError(f"{TIME_POLICY}: not a valid time-source policy: {'; '.join(policy_errors) or 'no managed environment'}")
    found: dict[NetworkKey, str] = {}
    for env, spec in managed.items():
        for directive in spec["approved"]:
            host = str(directive).split()[1].lower()  # DNS names are case-insensitive; fold only the case
            problem = canonical_host_error(host)
            if problem:
                raise ValueError(f"{TIME_POLICY} environments.{env}.approved: policy host `{host}` is not canonical: "
                                 f"{problem}; the inventory compares hosts exactly, so it could never match")
            found[(host, *NTP, env)] = f"{TIME_POLICY} environments.{env}.approved: {' '.join(str(directive).split())}"
    return found


def compare_network(found: dict[NetworkKey, str], baseline: dict[NetworkKey, dict]) -> list[str]:
    errors = []
    sources = {(host, env) for host, _, _, env in found}
    for key in sorted(set(found) - set(baseline)):
        errors.append(f"MISSING network endpoint {key[0]} {key[1]}/{key[2]} (environment {key[3]}, NTP) in "
                      f"{BASELINE_PATH.name} network_endpoints: {found[key]}. Add an entry with a reason (inventory fact, not approval).")
    for key in sorted(set(baseline) - set(found)):
        host, protocol, port, env = key
        if (host, env) in sources:
            errors.append(f"WRONG protocol/port for NTP endpoint {host} (environment {env}): {protocol}/{port}; "
                          f"NTP is {NTP[0]}/{NTP[1]}.")
        else:
            errors.append(f"UNDERIVED network endpoint {host} {protocol}/{port} (environment {env}) is not an approved "
                          f"source in {TIME_POLICY}; delete it (or approve the source in the policy first).")
    return errors


FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
TABLE_DELIMITER_CELL = re.compile(r":?-+:?")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
NETWORK_ROW = (re.compile(r"`([^`\s]+)`"), re.compile(r"(udp|tcp)/([0-9]+)"), re.compile(r"`([^`\s]+)`"),
               re.compile(r"[a-z-]+"))


def markdown_lines(text: str) -> list[str]:
    """Lines outside fenced code blocks, with HTML comments removed (inline or spanning lines).

    A fenced line becomes empty, so a table cannot continue across a fence or a comment.
    """
    out: list[str] = []
    fence = None  # (char, length) of the open fence
    in_comment = False
    for line in text.splitlines():
        if fence is None and not in_comment:
            opened = FENCE_OPEN.match(line)
            if opened:
                fence = (opened.group(1)[0], len(opened.group(1)))
                out.append("")
                continue
        elif fence is not None:
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(fence[1]) + r",}\s*", line):
                fence = None
            out.append("")
            continue
        kept = []
        rest = line
        while rest:
            if in_comment:
                end = rest.find("-->")
                if end < 0:
                    rest = ""
                else:
                    in_comment, rest = False, rest[end + 3:]
            else:
                start = rest.find("<!--")
                if start < 0:
                    kept.append(rest)
                    rest = ""
                else:
                    kept.append(rest[:start])
                    in_comment, rest = True, rest[start + 4:]
        out.append("".join(kept) if not in_comment or kept else "")
    return out


def table_cells(line: str) -> list[str] | None:
    """Cells of a Markdown table row (`|`-delimited, `\\|` is a literal pipe), or None if not a row."""
    stripped = line.strip()
    if not stripped.startswith("|") or len(line) - len(line.lstrip(" ")) > 3:
        return None
    body = stripped[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [cell.strip().replace("\\|", "|") for cell in UNESCAPED_PIPE.split(body)]


def markdown_tables(text: str) -> list[tuple[list[str], list[tuple[int, list[str]]]]]:
    """(header cells, [(line number, row cells)]) for every pipe table outside code fences and comments."""
    lines = markdown_lines(text)
    tables = []
    index = 0
    while index < len(lines):
        header = table_cells(lines[index])
        delimiter = table_cells(lines[index + 1]) if index + 1 < len(lines) else None
        if (header is not None and delimiter is not None and len(delimiter) == len(header)
                and all(TABLE_DELIMITER_CELL.fullmatch(c) for c in delimiter)):
            rows = []
            index += 2
            while index < len(lines) and (cells := table_cells(lines[index])) is not None:
                rows.append((index + 1, cells))
                index += 1
            tables.append((header, rows))
        else:
            index += 1
    return tables


def check_network_docs(root: Path, baseline: dict[NetworkKey, dict]) -> list[str]:
    """Each doc must hold exactly one network-endpoint table (found by its header) whose rows equal the baseline.

    Cells are compared exactly: `host`, protocol/port, `environment` and scope. A missing, duplicate, extra
    or malformed row fails. Rows in code fences or HTML comments do not count; prose does not count.
    """
    errors = []
    expected = {key: item["scope"] for key, item in baseline.items()}
    for doc in DOCS:
        path = root / doc
        if not path.is_file():
            continue  # check_docs reports the missing file
        header = NETWORK_TABLE_HEADERS[doc]
        tables = [rows for cells, rows in markdown_tables(path.read_text(encoding="utf-8"))
                  if tuple(cells[:len(header)]) == header]
        if len(tables) != 1:
            errors.append(f"{doc}: expected exactly one network endpoint table with the header "
                          f"| {' | '.join(header)} |, found {len(tables)}")
            continue
        seen: dict[NetworkKey, int] = {}
        for lineno, cells in tables[0]:
            matches = [rx.fullmatch(cell) for rx, cell in zip(NETWORK_ROW, cells)]
            if len(cells) < len(NETWORK_ROW) or not all(matches):
                errors.append(f"{doc}:{lineno}: malformed network endpoint row (expected | `host` | udp/123 | "
                              f"`environment` | scope | ...): | {' | '.join(cells)} |")
                continue
            host_m, proto_m, env_m, scope_m = matches
            key = (host_m.group(1), proto_m.group(1), int(proto_m.group(2)), env_m.group(1))
            where = f"{doc}:{lineno}: network endpoint row `{key[0]}` {key[1]}/{key[2]} for `{key[3]}`"
            if key in seen:
                errors.append(f"{where} duplicates line {seen[key]}")
                continue
            seen[key] = lineno
            if key not in expected:
                errors.append(f"{where} is not in {BASELINE_PATH.name} network_endpoints; delete it")
            elif scope_m.group(0) != expected[key]:
                errors.append(f"{where} has scope {scope_m.group(0)}; the baseline says {expected[key]}")
        for host, protocol, port, env in sorted(set(expected) - set(seen)):
            errors.append(f"{doc}: network endpoint `{host}` {protocol}/{port} for `{env}` has no row in the "
                          f"network endpoint table (| `host` | protocol/port | `environment` | scope |)")
    return errors


def load_baseline(path: Path) -> dict[tuple[str, str], str]:
    """Parse and strictly validate the URL baseline; raises ValueError (fail closed) on any defect."""
    data = _read_baseline(path)
    entries: dict[tuple[str, str], str] = {}
    for index, item in enumerate(data["endpoints"], 1):
        if not isinstance(item, dict) or set(item) != {"host", "phase", "reason"}:
            raise ValueError(f"{path}: endpoint #{index} must be a mapping with exactly host, phase, reason")
        host, phase, reason = item["host"], item["phase"], item["reason"]
        if not all(isinstance(v, str) for v in (host, phase, reason)):
            raise ValueError(f"{path}: endpoint #{index} fields must be strings")
        if host not in IMPLICIT_PSEUDO_HOSTS and not HOST_OK.fullmatch(host):
            raise ValueError(f"{path}: endpoint #{index} invalid host {host!r} "
                             f"(lowercase dotted hostname or a reserved implicit placeholder: {', '.join(sorted(IMPLICIT_PSEUDO_HOSTS))})")
        if phase not in PHASES:
            raise ValueError(f"{path}: endpoint #{index} unknown phase {phase!r}; expected one of {', '.join(PHASES)}")
        if not reason.strip():
            raise ValueError(f"{path}: endpoint #{index} ({host}) has an empty reason")
        if (host, phase) in entries:
            raise ValueError(f"{path}: duplicate entry for {host} in phase {phase}")
        entries[(host, phase)] = reason
    if not entries:
        raise ValueError(f"{path}: empty endpoint list")
    return entries


def is_internal(host: str) -> bool:
    return (host == "localhost" or "." not in host or bool(IPV4.fullmatch(host))
            or host.endswith(INTERNAL_SUFFIXES))


def registry_of(ref: str) -> str:
    """Registry host of an image reference; a bare/namespaced name is Docker Hub."""
    first = ref.split("/", 1)[0] if "/" in ref else ""
    if first and ("." in first or ":" in first or first == "localhost"):
        return first.split(":", 1)[0].lower()
    return "docker.io"


def phase_for(rel: str) -> str:
    if rel.startswith("scripts/gitops/"):
        return "deploy-bootstrap"
    if rel.startswith("gitops/apps/"):
        return "gitops-sync"
    if rel.startswith("gitops/"):
        return "pod-runtime"
    if rel.startswith("demo/"):
        return "demo-build"
    return "host-install"


def code_lines(text: str):
    """Yield (lineno, line) with comments, trailing comments and quoted echo/printf/log_* messages removed."""
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.lstrip().startswith("#") or MESSAGE_LINE.match(raw):
            continue
        yield number, MESSAGE_ARG.sub(" ", TRAILING_COMMENT.sub("", raw))


def scan_text(rel: str, text: str) -> list[tuple[str, str, str]]:
    """Return (host, phase, 'rel:line') hits for one file's text."""
    phase, hits = phase_for(rel), []
    stages: set[str] = set()
    for number, line in code_lines(text):
        # D-ALERT-13: this exact rule annotation is a human navigation link, not
        # a pod fetch. Cost: bounded path/URL exception; escape: structural YAML
        # endpoint extraction. Other URLs, even in the same file, remain scanned.
        if (rel.startswith("gitops/charts/beluga-platform/files/observability/rules/")
                and rel.endswith(".yml") and re.fullmatch(
                    r"\s+runbook_url: https://github\.com/dasomel/beluga/blob/main/docs/"
                    # D-ALERT-33: BackupCopySyncStalled links the HA/DR objectives (section 2.5).
                    # D-ALERT-35: certificate alerts link the certificate lifecycle (section 3.1).
                    # D-ALERT-36: ArgoCD Application alerts link one section of the GitOps-state runbook.
                    # D-ALERT-37: CNPG alerts link the CNPG failure runbook.
                    # D-ALERT-38: service and broker alerts link the service-down runbook.
                    r"(?:(?:runbooks/(?:cdc-slot-wal-retention|cnpg-failure|flink-ha-broken-checkpoint|service-down|central-log-store)|monitoring-alerting-coverage"
                    r"|ha-dr-objectives|certificate-lifecycle)\.md"
                    r"|runbooks/gitops-state-recovery\.md#symptoms-and-alerts)\s*", line)):
            continue
        where = f"{rel}:{number}"
        for match in URL.finditer(line):
            host = match.group(1).lower()
            following = line[match.end():match.end() + 1]
            if host.endswith(".") or ".." in host or following in ("$", "{", "<") or is_internal(host):
                continue
            hits.append((host, phase, where))
        for match in GIT_SSH.finditer(line):
            host = match.group(1).lower()
            if not (host.endswith(".") or ".." in host or is_internal(host)):
                hits.append((host, phase, where))
        for pattern, hosts in IMPLICIT_RULES:
            if any(not offline_install(match) for match in pattern.finditer(line)):
                hits += [(host, phase, where) for host in hosts]
        if rel == "Vagrantfile" and VAGRANT_BOX.match(line) and not VAGRANT_BOX_URL.search(text):
            hits.append(("app.vagrantup.com", phase, where))
        if Path(rel).name.startswith("Dockerfile"):
            match = DOCKER_FROM.match(line)
            if match and match.group(1).lower() != "scratch" and match.group(1) not in stages:
                hits.append((registry_of(match.group(1)), phase, where))
            if match and match.group(2):
                stages.add(match.group(2))
    return hits


def source_files(root: Path) -> list[Path]:
    files: list[Path] = [p for p in (root / "Vagrantfile", root / "Makefile", root / "configs/cluster.env")
                         if p.is_file()]
    for name, pattern in SOURCE_ROOTS:
        found = [p for p in sorted(root.glob(pattern)) if p.is_file() and not p.is_symlink()]
        if not found:
            raise ValueError(f"source root {name}/ is missing or yields zero files "
                             f"(pattern {pattern}); coverage would silently vanish")
        files += found
    return files


def scan_repo(root: Path) -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for path in source_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for host, phase, where in scan_text(path.relative_to(root).as_posix(), text):
            found.setdefault((host, phase), []).append(where)
    return found


def locate(root: Path, ref: str) -> str:
    """Best-effort 'path:line' of an image ref in chart/DAG sources (the render has no line numbers)."""
    repo = ref.rsplit(":", 1)[0] if ":" in ref.rsplit("/", 1)[-1] else ref
    for needle in (ref, repo):
        for path in sorted((root / "gitops").glob("**/*")):
            if path.is_file() and not path.is_symlink():
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except UnicodeDecodeError:
                    continue
                for number, line in enumerate(lines, 1):
                    if needle in line and not line.lstrip().startswith("#"):
                        return f"{path.relative_to(root).as_posix()}:{number}"
    return "rendered chart"


def image_hits(root: Path, refs: list[str]) -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for ref in sorted(set(refs)):
        found.setdefault((registry_of(ref), "image-registry"), []).append(f"{locate(root, ref)} ({ref})")
    return found


def rendered_image_refs() -> list[str]:
    imm = _load_immutability()
    refs: list[str] = []
    for label, chart, overrides in imm.RENDER_COMBOS:
        found = imm.extract_images_from_yaml(imm.render(chart, overrides))
        if not found:
            raise RuntimeError(f"{label}: render produced no images (coverage silently vanished)")
        refs += found
    dags = imm.dag_paths()
    if not dags:
        raise RuntimeError("no Airflow DAG files found under gitops/**/dags/ (coverage silently vanished)")
    for path in dags:
        refs += [f.value for f in imm.scan_dag_images(path) if f.kind == "ref"]
    return [ref for ref in refs if not is_internal(registry_of(ref))]


def compare(found: dict[tuple[str, str], list[str]], baseline: dict[tuple[str, str], str]) -> list[str]:
    errors = []
    for key in sorted(set(found) - set(baseline)):
        errors.append(f"NEW external endpoint {key[0]} (phase {key[1]}) not in {BASELINE_PATH.name}: "
                      f"{', '.join(found[key][:3])}. Review, then add an entry with a reason (inventory fact, not approval).")
    for key in sorted(set(baseline) - set(found)):
        errors.append(f"STALE baseline entry {key[0]} (phase {key[1]}) is no longer referenced; delete it.")
    return errors


def check_docs(root: Path, baseline: dict[tuple[str, str], str]) -> list[str]:
    errors = []
    for doc in DOCS:
        path = root / doc
        if not path.is_file():
            errors.append(f"{doc}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        errors += [f"{doc}: host `{host}` from the baseline is not documented"
                   for host in sorted({h for h, _ in baseline}) if f"`{host}`" not in text]
    return errors


def collect(root: Path, refs: list[str]) -> dict[tuple[str, str], list[str]]:
    found = scan_repo(root)
    for key, where in image_hits(root, refs).items():
        found.setdefault(key, []).extend(where)
    return found


def evaluate(root: Path, baseline_path: Path, refs: list[str]) -> tuple[list[str], dict]:
    baseline = load_baseline(baseline_path)
    network = load_network_baseline(baseline_path)
    found = collect(root, refs)
    errors = compare(found, baseline) + check_docs(root, baseline)
    errors += compare_network(ntp_endpoints(root), network) + check_network_docs(root, network)
    return errors, found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", action="store_true", help="print phase, host and evidence as tab-separated rows")
    args = parser.parse_args()
    try:
        refs = rendered_image_refs()
        if args.report:
            found = collect(REPO_ROOT, refs)
            ntp = ntp_endpoints(REPO_ROOT)
            errors: list[str] = []
        else:
            errors, found = evaluate(REPO_ROOT, BASELINE_PATH, refs)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"External endpoints FAIL: {error}", file=sys.stderr)
        return 1
    if args.report:
        for (host, phase), where in sorted(found.items(), key=lambda kv: (PHASES.index(kv[0][1]), kv[0][0])):
            print(f"{phase}\t{host}\t{'; '.join(sorted(set(where)))}")
        for (host, protocol, port, env), where in sorted(ntp.items()):
            print(f"node-runtime\t{host} {protocol}/{port} [{env}, {address_scope(host)}]\t{where}")
        return 0
    if errors:
        print("External endpoints FAIL:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    hosts = {h for h, _ in found}
    network = load_network_baseline(BASELINE_PATH)
    print(f"External endpoints OK: {len(hosts)} hosts / {len(found)} (host, phase) pairs match the baseline; "
          f"{len(network)} non-URL network endpoints (NTP) match {TIME_POLICY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
