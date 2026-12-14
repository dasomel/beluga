#!/usr/bin/env python3
"""Offline ODCS v3.2.0 profile, DDL drift, registry equality, link and base-compatibility gate (stdlib only)."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = Path("contracts/lake.events_enriched.json")
DDL = Path("gitops/charts/beluga-data/files/flink-sql/events_sessionization.sql")
TABLE = "lakekeeper.lake.events_enriched"
REGISTRY = Path("policies/data-standards.yaml")
CONTRACTS_DIR = Path("contracts")
API_LINK_ROOT = "contracts/apis/"
DEFAULT_BASE_REF = "origin/main"
BASE_ENV = "CONTRACT_BASE_REF"
TYPE_MAP = {"STRING": "string", "BIGINT": "integer", "TIMESTAMP(3)": "timestamp"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text_fields(value, keys, location):
    require(isinstance(value, dict), f"{location}: expected object")
    for key in keys:
        require(isinstance(value.get(key), str) and value[key].strip(),
                f"{location}.{key}: required non-empty string")


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_contract(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


# D1: JSON avoids another YAML dependency; cost: no YAML input. Extend the
# reader only after dependency review, keeping this offline stdlib gate.
# D2: deliberately parse this product's explicit Flink DDL subset, failing
# closed on new syntax/types. Cost: not a general SQL parser; extend with
# negative fixtures when the canonical DDL changes rather than skipping it.
def ddl_columns(sql):
    sql = re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.S)
    matches = list(re.finditer(
        rf"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{re.escape(TABLE)}\s*\(",
        sql, re.I))
    require(len(matches) == 1, f"DDL: expected exactly one CREATE TABLE {TABLE}")
    start = matches[0].end()
    depth, current, parts = 1, [], []
    for char in sql[start:]:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if depth == 0:
            parts.append("".join(current).strip())
            break
        if char == "," and depth == 1:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    require(depth == 0, "DDL: unterminated table definition")
    columns = {}
    for part in parts:
        if re.fullmatch(r"PRIMARY\s+KEY\s*\([a-z_,\s]+\)\s+NOT\s+ENFORCED", part, re.I):
            continue
        match = re.fullmatch(r"([a-z_][a-z0-9_]*)\s+([a-z]+(?:\s*\(\s*\d+\s*\))?)", part, re.I)
        require(match is not None, f"DDL: unsupported column/constraint: {part}")
        name, physical = match.groups()
        physical = re.sub(r"\s+", "", physical).upper()
        require(physical in TYPE_MAP, f"DDL: unsupported type {physical}")
        require(name not in columns, f"DDL: duplicate column {name}")
        columns[name] = physical
    require(columns, "DDL: no columns")
    return columns


def validate(contract, sql):
    text_fields(contract, ("apiVersion", "kind", "id", "version", "status", "name", "domain"), "contract")
    require(contract["apiVersion"] == "v3.2.0", "contract.apiVersion: expected v3.2.0")
    require(contract["kind"] == "DataContract", "contract.kind: expected DataContract")
    require(re.fullmatch(r"\d+\.\d+\.\d+", contract["version"]), "contract.version: expected major.minor.patch")
    require(contract["status"] in {"proposed", "draft", "active", "deprecated", "retired"}, "contract.status: unsupported lifecycle status")
    text_fields(contract.get("description"), ("purpose", "usage", "limitations"), "description")
    team = contract.get("team")
    require(isinstance(team, dict) and isinstance(team.get("members"), list) and team["members"], "team.members: required non-empty array")
    for member in team["members"]:
        text_fields(member, ("username", "role"), "team member")
    require(any(m["role"] == "owner" for m in team["members"]), "team.members: owner required")
    schema = contract.get("schema")
    require(isinstance(schema, list) and len(schema) == 1, "schema: expected one product object")
    obj = schema[0]
    text_fields(obj, ("name", "physicalName", "logicalType", "description"), "schema object")
    require(obj["name"] == "events_enriched" and obj["physicalName"] == "lake.events_enriched" and obj["logicalType"] == "object", "schema: unexpected product identity")
    properties = obj.get("properties")
    require(isinstance(properties, list) and properties, "schema.properties: required non-empty array")
    actual = {}
    for prop in properties:
        text_fields(prop, ("name", "physicalType", "logicalType", "description", "classification"), "property")
        name, physical = prop["name"], prop["physicalType"]
        require(name not in actual, f"schema: duplicate column {name}")
        require(physical in TYPE_MAP and prop["logicalType"] == TYPE_MAP[physical], f"schema: inconsistent types for {name}")
        actual[name] = physical
    expected = ddl_columns(sql)
    require(actual == expected, f"schema drift: DDL={expected}; contract={actual}")


# --- (b) contract vs registry equality (proposal 4.2, "CI: equal") ---------
# D3: the registry is YAML and this gate stays stdlib only, so only the fixed
# shape of one table entry is read (`- id:`, `metadata:` scalars, flow-style
# column maps) and anything else fails closed as "registry entry not found".
def registry_entry(text, table_id):
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if re.fullmatch(rf"  - id:\s*{re.escape(table_id)}\s*", line)]
    require(len(starts) == 1, f"registry: no unique entry for {table_id} in {REGISTRY}")
    block = []
    for line in lines[starts[0] + 1:]:
        if re.match(r"  - id:", line) or re.match(r"\S", line):
            break
        block.append(line)
    entry = {"columns": {}}
    section = None
    for line in block:
        head = re.fullmatch(r"    (metadata|columns):\s*", line)
        if head:
            section = head.group(1)
            continue
        if re.match(r"    \S", line):
            section = None
        if section == "metadata":
            match = re.fullmatch(r"      (owner|classification|retention):\s*(\S+)\s*", line)
            if match:
                entry[match.group(1)] = match.group(2)
        elif section == "columns":
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = re.fullmatch(r"      ([a-z_][a-z0-9_]*):\s*\{[^#'\"]*classification:\s*([a-z]+)\s*\}", line)
            require(match is not None,
                    f"registry: unsupported column line in {table_id} (only flow-style `name: {{..., classification: <word>}}` "
                    f"without quotes or trailing comments is read; failing closed): {line.strip()}")
            require(match.group(1) not in entry["columns"], f"registry: duplicate column {match.group(1)} in {table_id}")
            entry["columns"][match.group(1)] = match.group(2)
    return entry


def contract_registry_id(contract):
    for prop in contract.get("customProperties") or []:
        if isinstance(prop, dict) and prop.get("property") == "beluga.registry":
            value = prop.get("value")
            prefix = f"{REGISTRY.as_posix()}#"
            if isinstance(value, str) and value.startswith(prefix) and len(value) > len(prefix):
                return value[len(prefix):]
    return None


def check_registry(contract, registry_text, label):
    table_id = contract_registry_id(contract)
    require(table_id is not None,
            f"{label}: registry link missing: customProperties beluga.registry must be '{REGISTRY.as_posix()}#<table id>'")
    entry = registry_entry(registry_text, table_id)
    members = (contract.get("team") or {}).get("members") or []
    owners = sorted({m["username"] for m in members if isinstance(m, dict) and m.get("role") == "owner"})
    require(entry.get("owner") is not None and owners == [entry["owner"]],
            f"{label}: owner mismatch: contract={owners}; registry={entry.get('owner')}")
    props = [p for obj in contract.get("schema") or [] for p in obj.get("properties") or []]
    classes = {p["name"]: p["classification"] for p in props}
    require(set(classes) == set(entry["columns"]),
            f"{label}: registry column set mismatch: missing in registry={sorted(set(classes) - set(entry['columns']))}; "
            f"missing in contract={sorted(set(entry['columns']) - set(classes))}")
    for name, registry_class in entry["columns"].items():
        require(classes.get(name) == registry_class,
                f"{label}: classification mismatch for column {name}: contract={classes.get(name)}; registry={registry_class}")
    table_class = "pii" if "pii" in classes.values() else "internal"
    require(entry.get("classification") == table_class,
            f"{label}: classification mismatch: contract={table_class}; registry={entry.get('classification')}")
    registry_retention = entry.get("retention")
    match = re.fullmatch(r"P(\d+)D", registry_retention or "")
    require(match is not None,
            f"{label}: retention: registry value {registry_retention} has no defined conversion (only P<n>D, proposal 4.2 D8)")
    sla = [p for p in contract.get("slaProperties") or [] if isinstance(p, dict) and p.get("property") == "retention"]
    require(len(sla) == 1, f"{label}: retention mismatch: slaProperties needs exactly one retention entry")
    value = sla[0].get("value")
    require(sla[0].get("unit") == "d" and type(value) is int and value == int(match.group(1)),
            f"{label}: retention mismatch: contract={sla[0].get('value')} {sla[0].get('unit')}; registry={registry_retention}")


# --- (c) authoritativeDefinitions links ------------------------------------
# D4: only repo-relative links under contracts/apis/ are accepted and resolved
# offline; external URLs are rejected rather than trusted unchecked. The ODCS
# `type` vocabulary was not read, so it is only required to be non-empty text.
def check_links(contract, root, label):
    holders = [contract] + [o for o in contract.get("schema") or [] if isinstance(o, dict)]
    for holder in holders:
        links = holder.get("authoritativeDefinitions")
        if links is None:
            continue
        require(isinstance(links, list), f"{label}: authoritativeDefinitions: expected array")
        for link in links:
            text_fields(link, ("type", "url"), f"{label}: authoritativeDefinitions entry")
            url = link["url"]
            require("#" not in url, f"{label}: authoritativeDefinitions url {url}: fragments are not supported")
            require(url.startswith(API_LINK_ROOT) and ".." not in Path(url).parts,
                    f"{label}: authoritativeDefinitions url {url}: only repository paths under {API_LINK_ROOT} are supported")
            require((root / url).is_file(), f"{label}: dangling authoritativeDefinitions link: {url} does not exist")
            allowed = (root / API_LINK_ROOT).resolve()
            require(allowed in (root / url).resolve().parents,
                    f"{label}: authoritativeDefinitions url {url}: resolves outside {API_LINK_ROOT} (symlink)")


# --- (a) compatibility against a git base (proposal 4.3) -------------------
# Implemented rule (conservative reading; the standard states no semver rule):
#   additive (new column only)                       -> minor or major bump
#   breaking (column removed/renamed, type changed)  -> major bump
#   any version lower than base                      -> rejected
# Policy-breaking changes (classification lowered, retention shortened) and
# nullable/required/key changes are not modelled by this profile (open items).
def columns_of(contract):
    cols = {}
    for obj in contract.get("schema") or []:
        for prop in obj.get("properties") or []:
            cols[prop["name"]] = (prop["physicalType"], prop["logicalType"])
    return cols


def version_tuple(contract):
    return tuple(int(part) for part in contract["version"].split("."))


def check_compat(base, new, label):
    old_cols, new_cols = columns_of(base), columns_of(new)
    removed = sorted(set(old_cols) - set(new_cols))
    added = sorted(set(new_cols) - set(old_cols))
    retyped = sorted(n for n in set(old_cols) & set(new_cols) if old_cols[n] != new_cols[n])
    old_v, new_v = version_tuple(base), version_tuple(new)
    require(new_v >= old_v, f"{label}: version decreased: base={base['version']}; contract={new['version']}")
    breaking = removed or retyped
    detail = f"removed={removed}; type changed={retyped}; added={added}; base version={base['version']}; contract version={new['version']}"
    if breaking:
        require(new_v[0] > old_v[0], f"{label}: breaking schema change requires a major version bump: {detail}")
    elif added:
        require(new_v[:2] > old_v[:2], f"{label}: additive schema change requires a minor or major version bump: {detail}")
    return "breaking" if breaking else "additive" if added else "unchanged"


def is_ci():
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_contracts(root, ref):
    """Return {repo path: text} of contracts/*.json at ref, or None if the base is unavailable."""
    try:
        if git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
            return None
        listing = git(root, "ls-tree", "--name-only", ref, f"{CONTRACTS_DIR.as_posix()}/")
    except OSError:
        return None
    if listing.returncode:
        return None
    result = {}
    for path in listing.stdout.split():
        if re.fullmatch(rf"{CONTRACTS_DIR.as_posix()}/[^/]+\.json", path):
            shown = git(root, "show", f"{ref}:{path}")
            require(shown.returncode == 0, f"base {ref}: cannot read {path}")
            result[path] = shown.stdout
    return result


def check_repository(root, ref):
    """Registry equality, links and base compatibility for every contracts/*.json. Returns notes."""
    notes = []
    registry_text = (root / REGISTRY).read_text(encoding="utf-8")
    current = {}
    for path in sorted((root / CONTRACTS_DIR).glob("*.json")):
        rel = path.relative_to(root).as_posix()
        contract = load_contract(path)
        check_registry(contract, registry_text, rel)
        check_links(contract, root, rel)
        current[rel] = contract
    base = base_contracts(root, ref)
    if base is None:
        require(not is_ci(), f"base {ref} unavailable in CI mode: cannot verify contract compatibility (fetch full history or set {BASE_ENV})")
        notes.append(f"SKIPPED compatibility: base {ref} unavailable (local run; fails in CI)")
        return notes
    for rel, contract in current.items():
        if rel not in base:
            notes.append(f"{rel}: new contract (absent on {ref})")
            continue
        old = json.loads(base[rel], object_pairs_hook=unique_pairs)
        notes.append(f"{rel}: {check_compat(old, contract, rel)} vs {ref}")
    return notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, default=REPO_ROOT / CONTRACT)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--base-ref", default=os.environ.get(BASE_ENV) or DEFAULT_BASE_REF,
                        help=f"git ref holding the previous contracts (default ${BASE_ENV} or {DEFAULT_BASE_REF})")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        result = subprocess.run([sys.executable, str(REPO_ROOT / "tests/test_data_contracts.py")], check=False)
        if result.returncode:
            return result.returncode
    try:
        validate(load_contract(args.contract), (args.root / DDL).read_text(encoding="utf-8"))
        notes = check_repository(args.root, args.base_ref)
    except (OSError, UnicodeError, ValueError, KeyError) as exc:
        print(f"FAIL data contracts: {exc}", file=sys.stderr)
        return 1
    for note in notes:
        print(note)
    print("PASS data contracts: ODCS v3.2.0 profile; lake.events_enriched columns/types match DDL; registry equality and links checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
