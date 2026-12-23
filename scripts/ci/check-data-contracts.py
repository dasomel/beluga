#!/usr/bin/env python3
"""Offline ODCS v3.2.0 profile, schema-source drift (Flink DDL or dbt model contract), registry
equality, link, base-compatibility and policy-change approval gate with a JSON compatibility report
(stdlib only)."""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = Path("policies/data-standards.yaml")
CONTRACTS_DIR = Path("contracts")
API_LINK_ROOT = "contracts/apis/"
# JSON under contracts/ that is not a data product contract, each read by its own gate
# (check-api-contract-drift.py, intake_reconcile.py).
OTHER_GATE_PATHS = (API_LINK_ROOT, "contracts/intake/run-record.schema.json")
DEFAULT_BASE_REF = "origin/main"
BASE_ENV = "CONTRACT_BASE_REF"
REPORT = Path("target/contract-compat.json")
REPORT_SCHEMA = "beluga-contract-compat/v1"
# D10: owner decision 2026-12-23 (#91). Kept outside contracts/ so it is not a contract to the other
# gates (release contracts.json lists contracts only).
APPROVALS = Path("policies/contract-approvals.json")
APPROVALS_SCHEMA = "beluga-contract-approvals/v1"
APPROVAL_KEYS = {"contract", "contractId", "field", "from", "to", "approver", "reason", "date"}
GITHUB_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")
# A reason needs this many letters or digits; punctuation, spaces and invisible characters do not count
# (the Hangul fillers are letters to Unicode but render as nothing).
MIN_REASON = 10
HANGUL_FILLERS = "\u115f\u1160\u3164\uffa0"
EARLIEST_APPROVAL = datetime.date(2026, 1, 1)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
# D5: a schema source is `<repo path>#<object>` and must equal the registry entry's
# `source#ddl_object`; the path prefix selects the reader. Unknown prefixes fail closed.
FLINK_SQL_ROOT = "gitops/charts/beluga-data/files/flink-sql/"
DBT_SCHEMA = "dbt/models/schema.yml"
DBT_MODELS = Path("dbt/models")
FLINK_TYPES = {"STRING", "BIGINT", "TIMESTAMP(3)"}
LOGICAL = {"STRING": "string", "BIGINT": "integer", "INTEGER": "integer", "DATE": "date",
           "TIMESTAMP(3)": "timestamp"}
DECIMAL = re.compile(r"DECIMAL\((\d+),(\d+)\)")
INTEGER_RANK = {"INTEGER": 1, "BIGINT": 2}


def logical_type(physical):
    """ODCS logicalType for a supported physical type, or None (fails closed upstream)."""
    match = DECIMAL.fullmatch(physical)
    if match:
        precision, scale = int(match.group(1)), int(match.group(2))
        return "number" if 1 <= precision <= 38 and scale <= precision else None
    return LOGICAL.get(physical)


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


# Arrays and objects open at once. The files read here need about 5; an explicit limit gives every Python
# version the same answer (the parser's own recursion limit differs between versions).
MAX_JSON_DEPTH = 32
JSON_STRING = re.compile(r'''"(?:\\.|[^"\\])*"?''', re.S)


def parse_json(text):
    """Strict JSON: duplicate keys and nesting beyond MAX_JSON_DEPTH are ValueErrors."""
    too_deep = f"JSON nested too deeply (at most {MAX_JSON_DEPTH} levels)"
    depth = 0
    for char in JSON_STRING.sub("", text):  # brackets inside strings are not nesting
        depth += (char in "[{") - (char in "]}")
        require(depth <= MAX_JSON_DEPTH, too_deep)
    try:
        return json.loads(text, object_pairs_hook=unique_pairs)
    except RecursionError:
        raise ValueError(too_deep) from None


def load_contract(path):
    try:
        return parse_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


# D1: JSON avoids another YAML dependency; cost: no YAML input. Extend the
# reader only after dependency review, keeping this offline stdlib gate.
# D2: deliberately parse this product's explicit Flink DDL subset, failing
# closed on new syntax/types. Cost: not a general SQL parser; extend with
# negative fixtures when the canonical DDL changes rather than skipping it.
def ddl_columns(sql, table):
    sql = re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.S)
    matches = list(re.finditer(
        rf"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{re.escape(table)}\s*\(",
        sql, re.I))
    require(len(matches) == 1, f"DDL: expected exactly one CREATE TABLE {table}")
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
        require(physical in FLINK_TYPES, f"DDL: unsupported type {physical}")
        require(name not in columns, f"DDL: duplicate column {name}")
        columns[name] = physical
    require(columns, "DDL: no columns")
    return columns


# D6: stdlib reader for one model in dbt/models/schema.yml, limited to the fixed
# shape used there (2-space indents, `- name:` items, one-line scalars, flow lists,
# folded descriptions). Any other key or shape fails closed rather than guessing.
# The model must declare `config: contract: enforced: true` and a `data_type` for every
# column, so dbt itself rejects SQL that drifts from the declared columns at build time.
DBT_TYPE = re.compile(r"(date|bigint|integer|decimal\(\s*\d+\s*,\s*\d+\s*\))")
MODEL_KEYS = {"description", "config", "columns"}
COLUMN_KEYS = {"data_type", "description", "data_tests"}


def dbt_model_columns(text, model):
    lines = text.splitlines()
    require(not any("\t" in line for line in lines), "schema.yml: tabs are not supported")
    tops = [(i, line) for i, line in enumerate(lines) if re.match(r"[^\s#]", line)]
    models = [i for i, line in tops if line == "models:"]
    require(len(models) == 1, "schema.yml: expected one top-level `models:` key")
    end = next((i for i, _ in tops if i > models[0]), len(lines))
    starts = [i for i in range(models[0] + 1, end) if lines[i] == f"  - name: {model}"]
    require(len(starts) == 1, f"schema.yml: no unique model `{model}` under models:")
    block = []
    for line in lines[starts[0] + 1:end]:
        if line.startswith("  - "):
            break
        block.append(line)
    sections, current = {}, None
    for line in block:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        head = re.fullmatch(r"    ([a-z_]+):(.*)", line)
        if head:
            current = head.group(1)
            require(current in MODEL_KEYS, f"schema.yml: {model}: unsupported model key `{current}`")
            require(current not in sections, f"schema.yml: {model}: duplicate key `{current}`")
            sections[current] = [head.group(2).strip()]
            continue
        require(current is not None and line.startswith("      "),
                f"schema.yml: {model}: unsupported line: {line.strip()}")
        sections[current].append(line)
    config = sections.get("config")
    require(config == ["", "      contract:", "        enforced: true"],
            f"schema.yml: {model}: requires exactly `config: contract: enforced: true`")
    columns, current = {}, None
    rows = sections.get("columns") or []
    require(rows[:1] == [""] and len(rows) > 1, f"schema.yml: {model}: columns required")
    for line in rows[1:]:
        item = re.fullmatch(r"      - name: ([a-z_][a-z0-9_]*)", line)
        if item:
            current = item.group(1)
            require(current not in columns, f"schema.yml: {model}: duplicate column {current}")
            columns[current] = None
            continue
        key = re.fullmatch(r"        ([a-z_]+):(.*)", line)
        if key:
            require(current is not None and key.group(1) in COLUMN_KEYS,
                    f"schema.yml: {model}: unsupported column key: {line.strip()}")
            if key.group(1) == "data_type":
                kind = DBT_TYPE.fullmatch(key.group(2).strip())
                require(kind is not None and columns[current] is None,
                        f"schema.yml: {model}.{current}: unsupported or repeated data_type: {key.group(2).strip()}")
                columns[current] = re.sub(r"\s+", "", kind.group(1)).upper()
            continue
        require(current is not None and line.startswith("          "),
                f"schema.yml: {model}: unsupported column line: {line.strip()}")
    missing = sorted(name for name, kind in columns.items() if kind is None)
    require(not missing, f"schema.yml: {model}: data_type required for columns {missing}")
    return columns


def dbt_model_sql_has_no_override(root, model):
    """A model SQL `config(...)` overrides schema.yml, so it must not mention a contract."""
    paths = sorted((root / DBT_MODELS).rglob(f"{model}.sql"))
    require(len(paths) == 1, f"dbt: expected exactly one model SQL {model}.sql under {DBT_MODELS}")
    sql = paths[0].read_text(encoding="utf-8")
    for call in re.findall(r"\{\{-?\s*config\s*\((.*?)\)\s*-?\}\}", sql, re.S):
        require("contract" not in call, f"dbt: {model}.sql config() must not override the contract")


def custom_property(contract, name):
    values = [p.get("value") for p in contract.get("customProperties") or []
              if isinstance(p, dict) and p.get("property") == name]
    return values[0] if len(values) == 1 and isinstance(values[0], str) else None


def source_columns(contract, root, source_text=None):
    """Columns declared by the contract's `beluga.schemaSource` (`<path>#<object>`)."""
    source = custom_property(contract, "beluga.schemaSource")
    require(source is not None and source.count("#") == 1,
            "schemaSource: customProperties beluga.schemaSource must be one '<path>#<object>'")
    path, obj = source.split("#")
    require(path and obj and ".." not in Path(path).parts and not path.startswith("/"),
            f"schemaSource: unsupported value {source}")
    flink = path.startswith(FLINK_SQL_ROOT) and path.endswith(".sql")
    require(flink or path == DBT_SCHEMA,
            f"schemaSource: no reader for {path} (Flink SQL under {FLINK_SQL_ROOT} or {DBT_SCHEMA})")
    if source_text is None:
        source_text = (root / path).read_text(encoding="utf-8")
    if flink:
        return ddl_columns(source_text, obj)
    dbt_model_sql_has_no_override(root, obj)
    return dbt_model_columns(source_text, obj)


def validate(contract, source_text=None, root=REPO_ROOT):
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
    require(obj["physicalName"] == contract["name"] and obj["logicalType"] == "object"
            and obj["name"] == contract["name"].rsplit(".", 1)[-1],
            "schema: unexpected product identity (physicalName must equal name, schema name its last part)")
    properties = obj.get("properties")
    require(isinstance(properties, list) and properties, "schema.properties: required non-empty array")
    actual = {}
    for prop in properties:
        text_fields(prop, ("name", "physicalType", "logicalType", "description", "classification"), "property")
        name, physical = prop["name"], prop["physicalType"]
        require(name not in actual, f"schema: duplicate column {name}")
        require(logical_type(physical) is not None and prop["logicalType"] == logical_type(physical),
                f"schema: inconsistent types for {name}")
        actual[name] = physical
    expected = source_columns(contract, root, source_text)
    require(actual == expected, f"schema drift: source={expected}; contract={actual}")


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
        top = re.fullmatch(r"    (source|ddl_object):\s*(\S+)\s*", line)
        if top:
            entry[top.group(1)] = top.group(2)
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
    physical = ((contract.get("schema") or [{}])[0] or {}).get("physicalName")
    require(table_id == f"iceberg.{physical}",
            f"{label}: registry id {table_id} does not name the product iceberg.{physical}")
    source = custom_property(contract, "beluga.schemaSource")
    require(source is not None and source == f"{entry.get('source')}#{entry.get('ddl_object')}",
            f"{label}: schemaSource mismatch: contract={source}; registry={entry.get('source')}#{entry.get('ddl_object')}")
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
#   additive (new column only)                                  -> minor or major bump
#   breaking (column removed/renamed, type changed or narrowed) -> major bump
#   any version lower than base                                 -> rejected
# D7: `narrowed` names the type changes that lose range (BIGINT->INTEGER; a DECIMAL
# with fewer total, fractional or integer digits); every other type change, widening
# included, is `retyped`. Both are breaking: Iceberg type promotion is not assumed safe
# for consumers until an owner rule says so. Policy-breaking changes are checked apart
# (policy_breaking); nullable/required/key changes and SLA weakening are not modelled.
def columns_of(contract):
    cols = {}
    for obj in contract.get("schema") or []:
        for prop in obj.get("properties") or []:
            cols[prop["name"]] = (prop["physicalType"], prop["logicalType"])
    return cols


# --- policy-breaking changes against the base (proposal 4.3) ---------------
# D9: the standard rejects these without a recorded owner approval; no version bump
# permits them. Only `internal` -> `pii` and a numerically longer day retention are
# accepted as changes on their own; `pii` -> `internal` and a shortened day retention
# need an approval record (D10); everything else, unknown classes and retention forms
# that cannot be compared included, fails closed and cannot be approved.
def property_classes(contract):
    return {prop["name"]: prop.get("classification")
            for obj in contract.get("schema") or [] for prop in obj.get("properties") or []}


def retention_entries(contract):
    return [p for p in contract.get("slaProperties") or []
            if isinstance(p, dict) and p.get("property") == "retention"]


def policy_breaking(base, new):
    """Reasons why the change from base to new weakens classification or retention."""
    return [reason for reason, _ in policy_findings(base, new)]


def policy_findings(base, new):
    """(reason, approvable change) pairs; the change is (field, column, from, to) or None."""
    old, cur, reasons = property_classes(base), property_classes(new), []
    added = sorted(set(cur) - set(old))
    for name, before in sorted(old.items()):
        if before is None:
            continue
        if name in cur:
            after = cur[name]
            if after is None:
                reasons.append((f"column {name} classification removed (was {before})", None))
            elif after != before and (before, after) != ("internal", "pii"):
                change = ("column-classification", name, before, after)
                reasons.append((f"column {name} classification lowered {before} -> {after}",
                                change if (before, after) == ("pii", "internal") else None))
        elif before != "internal":
            # A rename cannot be told from a removal plus an addition: fail closed.
            lower = [n for n in added if cur[n] != before]
            if lower:
                # Splitting only helps while another column above internal remains.
                advice = ("; if this is a genuine removal and not a rename, do the removal and the "
                          "addition in separate PRs") if set(cur.values()) - {None, "internal"} else ""
                reasons.append((f"column {name} ({before}) removed while {lower} added with a lower "
                                f"classification (possible rename{advice})", None))
    # The product classification is derived: anything above internal in any column.
    if set(old.values()) - {None, "internal"} and not set(cur.values()) - {None, "internal"}:
        known = set(old.values()) - {None, "internal"} == {"pii"} and set(cur.values()) == {"internal"}
        reasons.append(("product classification lowered: no column above internal remains",
                        ("table-classification", None, "pii", "internal") if known else None))
    before_sla, after_sla = retention_entries(base), retention_entries(new)
    if before_sla and before_sla != after_sla:
        if not after_sla:
            reasons.append(("retention removed", None))
        else:
            entries = before_sla + after_sla
            days = all(type(e.get("value")) is int and e.get("unit") == "d" for e in entries)
            others = [{k: v for k, v in e.items() if k != "value"} for e in entries]
            why = None
            if not (len(before_sla) == len(after_sla) == 1):
                why = "exactly one retention entry on each side is needed"
            elif not days:
                why = "only integer day values compare"
            elif json.dumps(others[0], sort_keys=True) != json.dumps(others[1], sort_keys=True):
                differ = sorted(k for k in set(others[0]) | set(others[1])
                                if json.dumps(others[0].get(k), sort_keys=True)
                                != json.dumps(others[1].get(k), sort_keys=True)
                                or (k in others[0]) != (k in others[1]))
                why = f"both are day values but other properties differ: {differ}; they must be identical"
            if why:
                reasons.append((f"retention not comparable ({why}): base={before_sla}; contract={after_sla}", None))
            elif after_sla[0]["value"] < before_sla[0]["value"]:
                days_from, days_to = before_sla[0]["value"], after_sla[0]["value"]
                reasons.append((f"retention shortened {days_from}d -> {days_to}d",
                                ("retention", None, days_from, days_to)))
    return reasons


def policy_violations(rel, contract, ref, bases, approvals=None, approved=None):
    """Compare with every base contract sharing id or registry target (the product), so a new id,
    a swapped id or a re-created file cannot launder a downgrade. An approval (binding -> (index,
    record)) applies only against the base contract with the same id and registry target; each one
    applied is appended to `approved`."""
    errors = []
    for base_rel, old in bases:
        target, new_target = contract_registry_id(old), contract_registry_id(contract)
        if old["id"] != contract["id"] and (target is None or target != new_target):
            continue
        same_product = old["id"] == contract["id"] and target is not None and target == new_target
        reasons = []
        for reason, change in policy_findings(old, contract):
            binding = (rel, contract["id"], *change) if same_product and change else None
            if approvals and binding in approvals:
                index, record = approvals[binding]
                approved.append({"reason": reason, "approval": f"{APPROVALS.as_posix()}#/approvals/{index}",
                                 "approver": record["approver"], "date": record["date"], "binding": binding})
            else:
                reasons.append(reason)
        if reasons:
            errors.append(
                f"{rel}: policy-breaking change vs {ref}:{base_rel}: {'; '.join(reasons)}. Rejected: "
                "docs/data-contract-standard.md 4.3 requires a recorded owner approval (a version bump does "
                f"not permit it); only a pii -> internal downgrade or a shortened day retention of the same "
                f"contract can be approved, by a record added in this change to {APPROVALS.as_posix()}")
    return errors


# --- approval records (D10) ------------------------------------------------
def approval_binding(record):
    return (record["contract"], record["contractId"], record["field"], record.get("column"),
            record["from"], record["to"])


def check_approval(record, where):
    require(isinstance(record, dict), f"{where}: expected object")
    field = record.get("field")
    require(field in ("column-classification", "table-classification", "retention"),
            f"{where}.field: expected column-classification, table-classification or retention, got {field!r}")
    keys = APPROVAL_KEYS | ({"column"} if field == "column-classification" else set())
    require(set(record) == keys,
            f"{where}: missing keys {sorted(keys - set(record))}; unknown keys {sorted(set(record) - keys)}")
    text_fields(record, sorted(keys - {"from", "to"}), where)
    for key in keys - {"from", "to"}:
        require(not EMAIL.search(record[key]), f"{where}.{key}: email addresses must not be recorded")
    require(re.fullmatch(r"contracts/[^/\\]+\.json", record["contract"]),
            f"{where}.contract: expected contracts/<name>.json, got {record['contract']!r}")
    visible = sum(unicodedata.category(c)[0] in "LN" and c not in HANGUL_FILLERS for c in record["reason"])
    require(visible >= MIN_REASON, f"{where}.reason: needs at least {MIN_REASON} letters or digits, got {visible}")
    require(re.fullmatch(r"\S+", record["contractId"]), f"{where}.contractId: whitespace is not allowed")
    if field == "column-classification":
        require(re.fullmatch(r"[a-z_][a-z0-9_]*", record["column"]),
                f"{where}.column: malformed column name {record['column']!r}")
    before, after = record["from"], record["to"]
    if field == "retention":
        require(type(before) is int and type(after) is int and 0 <= after < before,
                f"{where}: retention needs integer days with to shorter than from, got {before!r} -> {after!r}")
    else:
        require((before, after) == ("pii", "internal"),
                f"{where}: only pii -> internal is approvable, got {before!r} -> {after!r}")
    require(GITHUB_LOGIN.fullmatch(record["approver"]),
            f"{where}.approver: expected a GitHub login, got {record['approver']!r}")
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", record["date"]),
            f"{where}.date: expected YYYY-MM-DD, got {record['date']!r}")
    try:
        day = datetime.date.fromisoformat(record["date"])
    except ValueError as exc:
        raise ValueError(f"{where}.date: {record['date']!r} is not a date: {exc}") from exc
    today = datetime.datetime.now(datetime.timezone.utc).date()
    require(day <= today, f"{where}.date: {record['date']} is in the future (today is {today} UTC)")
    require(day >= EARLIEST_APPROVAL, f"{where}.date: {record['date']} is before {EARLIEST_APPROVAL}")


def load_approvals(text, label):
    """The records of one version of the approvals file; anything unexpected fails."""
    name = f"{label}: {APPROVALS.as_posix()}"
    try:
        document = parse_json(text.decode("utf-8") if isinstance(text, bytes) else text)
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from exc
    require(isinstance(document, dict) and set(document) == {"schema", "approvals"}
            and document["schema"] == APPROVALS_SCHEMA and isinstance(document["approvals"], list),
            f"{name}: expected exactly {{\"schema\": \"{APPROVALS_SCHEMA}\", \"approvals\": [...]}}")
    records = document["approvals"]
    for index, record in enumerate(records):
        check_approval(record, f"{name}#/approvals/{index}")
        require(record not in records[:index], f"{name}#/approvals/{index}: duplicate record")
    return records


def head_approvals(root):
    path = root / APPROVALS
    require(not path.is_symlink(), f"{APPROVALS.as_posix()}: symlink not allowed")
    return load_approvals(path.read_bytes(), "head") if path.exists() else []


def base_approvals(root, ref):
    listing = subprocess.run(["git", "-C", str(root), "ls-tree", "-z", "--name-only", ref, "--",
                              APPROVALS.as_posix()], capture_output=True, check=False)
    require(listing.returncode == 0, f"base {ref}: cannot list {APPROVALS.as_posix()}: "
            f"{listing.stderr.decode('utf-8', 'replace').strip()}")
    if not listing.stdout:
        return []
    shown = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{APPROVALS.as_posix()}"],
                           capture_output=True, check=False)
    require(shown.returncode == 0, f"base {ref}: cannot read {APPROVALS.as_posix()}")
    return load_approvals(shown.stdout, f"base {ref}")


def new_approvals(old, records, ref):
    """Records added since ref, by binding. Older records are history: unchanged, authorising nothing."""
    require(records[:len(old)] == old,
            f"{APPROVALS.as_posix()}: append-only: the {len(old)} record(s) on {ref} must stay unchanged and "
            "in order at the start of the list. A branch behind the base: merge or rebase it. Reverting an "
            "approved change: keep the record. An older release tag cannot pass against a newer base: release "
            "a newer commit instead (RELEASING.md)")
    added = {}
    for index, record in enumerate(records[len(old):], len(old)):
        binding = approval_binding(record)
        require(binding not in added,
                f"{APPROVALS.as_posix()}#/approvals/{index}: more than one new record for the same change")
        added[binding] = (index, record)
    return added


def version_tuple(contract):
    return tuple(int(part) for part in contract["version"].split("."))


def is_narrowing(old, new):
    if old in INTEGER_RANK and new in INTEGER_RANK:
        return INTEGER_RANK[new] < INTEGER_RANK[old]
    old_d, new_d = DECIMAL.fullmatch(old), DECIMAL.fullmatch(new)
    if old_d and new_d:
        (p1, s1), (p2, s2) = (map(int, old_d.groups()), map(int, new_d.groups()))
        return p2 < p1 or s2 < s1 or p2 - s2 < p1 - s1
    return False


def compat_report(base, new):
    """Classify the change from base to new without enforcing the version rule."""
    old_cols, new_cols = columns_of(base), columns_of(new)
    changed = sorted(n for n in set(old_cols) & set(new_cols) if old_cols[n] != new_cols[n])
    pairs = [{"column": n, "from": old_cols[n][0], "to": new_cols[n][0]} for n in changed]
    narrowed = [p for p in pairs if is_narrowing(p["from"], p["to"])]
    report = {
        "removed": sorted(set(old_cols) - set(new_cols)),
        "added": sorted(set(new_cols) - set(old_cols)),
        "retyped": [p for p in pairs if p not in narrowed],
        "narrowed": narrowed,
        "baseVersion": base["version"],
        "version": new["version"],
    }
    breaking = report["removed"] or report["retyped"] or report["narrowed"]
    report["class"] = "breaking" if breaking else "additive" if report["added"] else "unchanged"
    return report


def check_compat(base, new, label, report=None):
    report = report or compat_report(base, new)
    old_v, new_v = version_tuple(base), version_tuple(new)
    require(new_v >= old_v, f"{label}: version decreased: base={base['version']}; contract={new['version']}")
    names = {k: [p["column"] for p in report[k]] for k in ("retyped", "narrowed")}
    detail = (f"removed={report['removed']}; retyped={names['retyped']}; narrowed={names['narrowed']}; "
              f"added={report['added']}; base version={base['version']}; contract version={new['version']}")
    if report["class"] == "breaking":
        require(new_v[0] > old_v[0], f"{label}: breaking schema change requires a major version bump: {detail}")
    elif report["class"] == "additive":
        require(new_v[:2] > old_v[:2], f"{label}: additive schema change requires a minor or major version bump: {detail}")
    return report["class"]


def is_ci():
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def is_contract_json(path):
    """Whether a repo path under contracts/ is JSON that this gate has to account for."""
    other = any(path == p or (p.endswith("/") and path.startswith(p)) for p in OTHER_GATE_PATHS)
    return path.lower().endswith(".json") and not other


def head_contracts(root):
    """Top-level contracts/*.json files; any other JSON this gate would not read fails."""
    paths = []
    for path in sorted((root / CONTRACTS_DIR).rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir() or not is_contract_json(rel):
            continue
        require(path.parent == root / CONTRACTS_DIR and path.name.endswith(".json"),
                f"{rel!r}: JSON file not read by this gate; data contracts are {CONTRACTS_DIR}/<name>.json")
        paths.append(path)
    return paths


def base_contracts(root, ref):
    """Return {repo path: text} of all contract JSON at ref (subdirectories included), or None
    if the base is unavailable. Names are read NUL-separated, so git never quotes or splits them."""
    try:
        if git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
            return None
        listing = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", ref, "--",
                                  f"{CONTRACTS_DIR.as_posix()}/"], capture_output=True, check=False)
    except OSError:
        return None
    require(listing.returncode == 0,
            f"base {ref}: cannot list {CONTRACTS_DIR}: {listing.stderr.decode('utf-8', 'replace').strip()}")
    result = {}
    for raw in listing.stdout.split(b"\0"):
        if not is_contract_json(raw.decode("utf-8", "replace")):
            continue
        try:
            path = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"base {ref}: file name {raw!r} is not valid UTF-8; cannot compare it") from exc
        shown = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{path}"],
                               capture_output=True, check=False)
        require(shown.returncode == 0, f"base {ref}: cannot read {path}")
        try:
            result[path] = shown.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"base {ref}: {path} is not valid UTF-8: {exc}") from exc
    return result


def write_report(path, ref, base_available, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"schema": REPORT_SCHEMA, "baseRef": ref, "baseAvailable": base_available,
                "contracts": entries}
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def require_unique(contracts, key, what):
    """contracts: {label: contract}; fail on two contracts sharing key(contract)."""
    seen = {}
    for label, contract in contracts.items():
        value = key(contract)
        require(value not in seen, f"duplicate {what} {value!r}: {seen.get(value)} and {label}")
        seen[value] = label


# D8: base contracts are matched by ODCS `id` (the profile's identity), not by file
# path, so a `git mv` cannot turn a breaking change into a "new" contract. A base
# contract whose id is gone fails: the profile has no deletion mechanism, so a product
# is retired by keeping its file with `status: retired` (a reviewed, versioned change).
def check_repository(root, ref, report_path=None):
    """Profile, schema source, registry, links and base compatibility for every
    contracts/*.json, and the approval records; writes the compatibility report. Returns notes."""
    notes = []
    report_path = report_path or root / REPORT
    report_path.unlink(missing_ok=True)  # no stale report survives an early failure
    registry_text = (root / REGISTRY).read_text(encoding="utf-8")
    records = head_approvals(root)
    current = {}
    paths = head_contracts(root)
    require(paths, f"no contracts under {CONTRACTS_DIR}")
    for path in paths:
        rel = path.relative_to(root).as_posix()
        contract = load_contract(path)
        try:
            validate(contract, root=root)
        except ValueError as exc:
            raise ValueError(f"{rel}: {exc}") from exc
        check_registry(contract, registry_text, rel)
        check_links(contract, root, rel)
        current[rel] = contract
    require_unique(current, lambda c: c["id"], "contract id")
    require_unique(current, lambda c: c["name"], "contract name")
    require_unique(current, contract_registry_id, "registry target")
    base = base_contracts(root, ref)
    if base is None:
        write_report(report_path, ref, False, [
            {"path": rel, "id": c["id"], "name": c["name"], "class": "skipped", "version": c["version"]}
            for rel, c in current.items()])
        require(not is_ci(), f"base {ref} unavailable in CI mode: cannot verify contract compatibility (fetch full history or set {BASE_ENV})")
        notes.append(f"SKIPPED compatibility: base {ref} unavailable (local run; fails in CI)")
        return notes
    old_by_id = {}
    for rel, text in base.items():
        try:
            old = parse_json(text)
        except ValueError as exc:
            raise ValueError(f"base {ref}: {rel} is not valid contract JSON: {exc}") from exc
        require(isinstance(old, dict) and isinstance(old.get("id"), str) and old["id"],
                f"base {ref}: {rel} has no contract id")
        require(old["id"] not in old_by_id, f"base {ref}: duplicate contract id {old['id']!r}")
        old_by_id[old["id"]] = (rel, old)
    entries, errors = [], []
    approvals = new_approvals(base_approvals(root, ref), records, ref)
    applied = set()
    bases = list(old_by_id.values())
    for rel, contract in current.items():
        approved = []
        policy = policy_violations(rel, contract, ref, bases, approvals, approved)
        errors.extend(policy)
        for item in approved:
            applied.add(item.pop("binding"))
            notes.append(f"{rel}: approved policy change: {item['reason']} ({item['approval']}, "
                         f"approver {item['approver']}, {item['date']})")
        if contract["id"] not in old_by_id:
            entries.append({"path": rel, "id": contract["id"], "name": contract["name"], "class": "new",
                            "basePath": None, "baseVersion": None,
                            "version": contract["version"], "added": sorted(columns_of(contract)),
                            "removed": [], "retyped": [], "narrowed": [], "policyBreaking": policy,
                            "result": "fail" if policy else "pass"})
            notes.append(f"{rel}: new contract (id absent on {ref})")
            continue
        base_rel, old = old_by_id.pop(contract["id"])
        entry = {"path": rel, "id": contract["id"], "name": contract["name"], "basePath": base_rel,
                 **compat_report(old, contract), "policyBreaking": policy, "approvedPolicyChanges": approved}
        moved = f" (moved from {base_rel})" if base_rel != rel else ""
        try:
            check_compat(old, contract, rel + moved, entry)
            entry["result"] = "fail" if policy else "pass"
            notes.append(f"{rel}: {entry['class']} vs {ref}{moved}")
        except ValueError as exc:
            entry["result"], entry["error"] = "fail", str(exc)
            errors.append(str(exc))
        entries.append(entry)
    for contract_id, (base_rel, old) in sorted(old_by_id.items()):
        message = (f"{base_rel}: contract id {contract_id} exists on {ref} but no contract carries it; "
                   "deletion is not supported: keep the file with status retired instead")
        entries.append({"path": None, "id": contract_id, "name": old.get("name"), "class": "deleted",
                        "basePath": base_rel, "baseVersion": old.get("version"), "version": None,
                        "result": "fail", "error": message})
        errors.append(message)
    for binding, (index, _) in approvals.items():
        if binding not in applied:
            errors.append(f"{APPROVALS.as_posix()}#/approvals/{index}: new record matches no policy-breaking "
                          f"change against {ref} (contract, contractId, field, column, from and to must all match)")
    write_report(report_path, ref, True, entries)
    notes.append(f"compatibility report: {report_path}")
    require(not errors, "; ".join(errors))
    return notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path,
                        help="also validate this contract file (profile and schema source) against --root")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--base-ref", default=os.environ.get(BASE_ENV) or DEFAULT_BASE_REF,
                        help=f"git ref holding the previous contracts (default ${BASE_ENV} or {DEFAULT_BASE_REF})")
    parser.add_argument("--report", type=Path, help=f"compatibility report path (default <root>/{REPORT})")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        result = subprocess.run([sys.executable, str(REPO_ROOT / "tests/test_data_contracts.py")], check=False)
        if result.returncode:
            return result.returncode
    try:
        if args.contract is not None:
            validate(load_contract(args.contract), root=args.root)
        notes = check_repository(args.root, args.base_ref, args.report)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        print(f"FAIL data contracts: {exc}", file=sys.stderr)
        return 1
    for note in notes:
        print(note)
    print("PASS data contracts: ODCS v3.2.0 profile; every contracts/*.json matches its schema source "
          "(Flink DDL or enforced dbt model contract); registry equality, links and compatibility checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
