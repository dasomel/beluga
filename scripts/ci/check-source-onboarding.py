#!/usr/bin/env python3
"""Offline shop CDC manifest preflight (PyYAML for the registry; Issue #71)."""

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract_tree  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("sources/shop/shop-cdc.json")
CONNECTOR = Path("gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml")
SCHEMA = Path("gitops/charts/beluga-data/files/shop-schema.sql")
CLASSES = {"internal", "pii"}
# Targets a table may override; the source-level value is the default for every table.
TARGETS = ("freshness", "retention")
REGISTRY = Path("policies/data-standards.yaml")
CONTRACT_DIR = Path("contracts/apis")
DRIFT_SCRIPT = ROOT / "scripts/ci/check-api-contract-drift.py"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def text(value):
    return isinstance(value, str) and bool(value.strip())


def duration(value, label):
    require(text(value) and re.fullmatch(r"P(?:[1-9][0-9]*D|T[1-9][0-9]*[HMS])", value),
            f"{label} must be a positive duration (PnD or PTnH/M/S)")


def load_registry(path):
    """Return {table id: entry} from the authoritative registry, failing closed."""
    try:
        import yaml
    except ImportError as exc:
        raise ValueError(f"{REGISTRY}: PyYAML is required to read the registry "
                         "(install requirements-ci.txt)") from exc

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node):
        # safe_load keeps the last of two equal keys, which would hide a conflicting declaration.
        pairs = [(loader.construct_object(key, deep=True), loader.construct_object(value, deep=True))
                 for key, value in node.value]
        result = {}
        for key, value in pairs:
            require(key not in result, f"{REGISTRY}: duplicate YAML key: {key}")
            result[key] = value
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        registry = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{REGISTRY}: invalid YAML: {exc}") from exc
    require(isinstance(registry, dict), f"{REGISTRY}: registry must be a mapping")
    # bool is an int subclass, so `version: true` would otherwise compare equal to 1.
    require(type(registry.get("version")) is int and registry["version"] == 1,
            f"{REGISTRY}: registry version: expected 1, actual {registry.get('version')!r}")
    tables = registry.get("tables")
    require(isinstance(tables, list) and tables,
            f"{REGISTRY}: registry tables must be a non-empty list")
    entries = {}
    for entry in tables:
        require(isinstance(entry, dict) and text(entry.get("id")),
                f"{REGISTRY}: registry table entry needs a string id: {entry!r}")
        require(entry["id"] not in entries,
                f"{REGISTRY}: duplicate registry table id: {entry['id']}")
        entries[entry["id"]] = entry
    return entries


def check_registry(root, manifest):
    """Compare every declared table with the authoritative registry (Issue #71).

    Call after the manifest's own shape is validated. All disagreements are
    reported together; the registry value is always the expected one.
    """
    entries = load_registry(root / REGISTRY)
    errors = []

    def compare(label, expected, actual):
        if expected != actual:
            errors.append(f"{label} mismatch: expected {expected!r} ({REGISTRY}), "
                          f"actual {actual!r} (manifest)")

    for name, table in manifest["tables"].items():
        # The id prefix belongs to this adapter's engine (the PostgreSQL connector asserted above).
        table_id = f"postgres.{name}"
        entry = entries.get(table_id)
        if entry is None:
            errors.append(f"{name}: missing registry entry {table_id} in {REGISTRY}")
            continue
        located = (entry.get("source"), entry.get("ddl_object"))
        wanted = (SCHEMA.as_posix(), name.split(".", 1)[1])
        if located != wanted:
            errors.append(f"{name}: registry source/ddl_object mismatch for {table_id}: "
                          f"expected {wanted!r}, actual {located!r} ({REGISTRY})")
        metadata, columns = entry.get("metadata"), entry.get("columns")
        if not isinstance(metadata, dict):
            errors.append(f"{name}: {table_id} metadata must be an object in {REGISTRY}")
            continue
        if not isinstance(columns, dict):
            errors.append(f"{name}: {table_id} columns must be an object in {REGISTRY}")
            continue
        compare(f"{name}: owner", metadata.get("owner"), manifest["owner"])
        if "steward" in manifest:
            compare(f"{name}: steward", metadata.get("steward"), manifest["steward"])
        compare(f"{name}: table classification",
                metadata.get("classification"), table["classification"])
        for key in TARGETS:
            compare(f"{name}: {key}", metadata.get(key), table.get(key, manifest[key]))
        declared = table["columns"]
        for label, missing in (("registry", set(declared) - set(columns)),
                               ("manifest", set(columns) - set(declared))):
            if missing:
                errors.append(f"{name}: columns missing from {label}: "
                              f"{', '.join(sorted(map(str, missing)))}")
        for column in sorted(set(declared) & set(columns)):
            details = columns[column]
            compare(f"{name}.{column}: classification",
                    details.get("classification") if isinstance(details, dict) else None,
                    declared[column])
    # Completeness: every PostgreSQL entry built from this source's DDL is captured
    # (the manifest set equals table.include.list). Entries from another DDL are not ours.
    declared_ids = {f"postgres.{name}" for name in manifest["tables"]}
    for table_id, entry in entries.items():
        if (table_id.startswith("postgres.") and entry.get("source") == SCHEMA.as_posix()
                and table_id not in declared_ids):
            errors.append(f"{table_id.split('.', 1)[1]}: registry table {table_id} "
                          f"(source {SCHEMA}) is not declared: expected it in manifest tables "
                          "and table.include.list, actual absent")
    require(not errors, "; ".join(errors))


def schema_tables(sql):
    # D1: parse only the checked-in simple inline-PK DDL, avoiding a new SQL
    # dependency. Cost: no general PostgreSQL grammar; extend this fail-closed
    # adapter and fixtures explicitly when the source DDL needs richer forms.
    sql = re.sub(r"--[^\n]*", "", sql)
    headers = re.findall(r"\bCREATE\s+TABLE\b", sql, re.I)
    matches = list(re.finditer(
        r"CREATE TABLE IF NOT EXISTS ([a-z_][a-z0-9_]*)\s*\((.*?)^\);",
        sql, re.M | re.S,
    ))
    require(matches and len(headers) == len(matches), "unsupported or missing shop DDL")
    result = {}
    for match in matches:
        table, body = match.groups()
        parts, start, depth = [], 0, 0
        for index, char in enumerate(body):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(body[start:index].strip())
                start = index + 1
            require(depth >= 0, f"invalid DDL parentheses: {table}")
        parts.append(body[start:].strip())
        require(depth == 0, f"invalid DDL parentheses: {table}")
        columns, keys = set(), []
        for part in parts:
            column = re.fullmatch(r"([a-z_][a-z0-9_]*)\s+(.+)", part, re.S)
            require(column is not None, f"unsupported column DDL: {table}")
            name, definition = column.groups()
            require(name.upper() not in {"PRIMARY", "CONSTRAINT", "FOREIGN", "UNIQUE", "CHECK"},
                    f"unsupported table constraint: {table}")
            require(name not in columns, f"duplicate DDL column: {table}.{name}")
            columns.add(name)
            if re.search(r"\bPRIMARY\s+KEY\b", definition, re.I):
                keys.append(name)
        require(len(keys) == 1, f"expected one inline primary key: {table}")
        require(f"public.{table}" not in result, f"duplicate DDL table: {table}")
        result[f"public.{table}"] = (columns, keys)
    return result


def load_drift_module():
    spec = importlib.util.spec_from_file_location("api_contract_drift", DRIFT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_api_contract(root, manifest):
    """Validate the optional apiContract link (Issue #78): contract path, operationId, version.

    Optional because onboarding docs (section 4.4) require a contract only for API
    sources; required when sourceClass is external-api. The CDC adapter pins
    sourceClass, so the required branch is exercised by unit tests.
    """
    link = manifest.get("apiContract")
    if link is None:
        require(manifest.get("sourceClass") != "external-api",
                "missing apiContract (required for external-api sources)")
        return
    require(isinstance(link, dict), "apiContract must be an object")
    require(set(link) == {"contract", "operationId", "version"},
            "apiContract requires exactly contract, operationId, version")
    for key in ("contract", "operationId", "version"):
        require(text(link[key]), f"apiContract.{key} must be a non-empty string")
    path = Path(link["contract"])
    # The drift gate only discovers contracts/apis/<source>/{openapi,contract}.json (flat layout),
    # so a link to a nested or observed file would point at something the gate never checks.
    require(not path.is_absolute() and ".." not in path.parts
            and path.parts[:2] == CONTRACT_DIR.parts and len(path.parts) == 4
            and path.name in ("openapi.json", "contract.json"),
            "apiContract.contract must be a contracts/apis/<source>/openapi.json or contract.json path")
    require(path.as_posix() in contract_tree.files(root) and (root / path).is_file(),
            f"apiContract.contract not found: {link['contract']}")
    drift = load_drift_module()
    doc = drift.load(root / path)
    operations = {entry["operationId"] for entry in drift.inventory(doc).values()}
    require(link["operationId"] in operations,
            f"apiContract.operationId {link['operationId']!r} not found in {link['contract']}")
    current = drift.contract_info(doc)["version"]
    drift.parse_version(link["version"], "apiContract.version")
    require(link["version"] == current,
            f"apiContract.version {link['version']!r} does not match contract version {current!r}")


def validate(root, manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"),
                          object_pairs_hook=unique_object)
    require(isinstance(manifest, dict), "manifest must be an object")
    # D3: allowlist the scoped declaration to reject secret literals and typos.
    # Cost: extensions fail until reviewed here; add fields with validation and
    # fixtures when the registration contract grows.
    require(set(manifest) <= {"apiVersion", "kind", "name", "owner", "sourceClass",
                             "ingestionMode", "sourceSystem", "database", "topicPrefix",
                             "classification", "freshness", "retention", "tables",
                             "apiContract", "steward"},
            "unsupported manifest fields (credentials must remain in Secrets)")
    for key in ("name", "owner", "sourceSystem", "database", "topicPrefix"):
        require(text(manifest.get(key)), f"missing/non-string {key}")
    for key, expected in (("apiVersion", "beluga.data/v1alpha1"),
                          ("kind", "SourceRegistration"),
                          ("sourceClass", "relational-cdc"),
                          ("ingestionMode", "continuous-cdc")):
        require(manifest.get(key) == expected, f"invalid {key}: expected {expected}")
    if "steward" in manifest:
        require(text(manifest["steward"]), "missing/non-string steward")
    for key in TARGETS:
        duration(manifest.get(key), key)

    check_api_contract(root, manifest)

    template = (root / CONNECTOR).read_text(encoding="utf-8")
    # D2: read the actual literal registration body, not a copied config or Helm
    # render. Cost: this adapter is coupled to the heredoc; fail on refactoring
    # and replace it with an explicit adapter rather than silently skipping it.
    bodies = re.findall(r"BODY=\$\(cat <<'EOF'\n(.*?)\n\s*EOF\n", template, re.S)
    require(len(bodies) == 1, "expected exactly one connector config heredoc")
    config = json.loads(bodies[0], object_pairs_hook=unique_object)
    require(isinstance(config, dict), "connector config must be an object")
    names = re.findall(r"\$\{CONNECT\}/connectors/([^/\s\"]+)/config", template)
    require(names == [manifest["name"]], "connector name mismatch")
    require(config.get("connector.class") == "io.debezium.connector.postgresql.PostgresConnector",
            "expected PostgreSQL Debezium connector")
    for field, key in (("database.dbname", "database"), ("topic.prefix", "topicPrefix")):
        require(config.get(field) == manifest[key], f"{field} mismatch or missing")
    require("message.key.columns" not in config and not any(
        key == "transforms" or key.startswith("transforms.") for key in config),
        "key overrides/transforms unsupported: default PostgreSQL primary keys required")
    include = config.get("table.include.list")
    require(text(include), "missing table.include.list")
    tables = [name.strip() for name in include.split(",")]
    require(len(set(tables)) == len(tables), "duplicate connector table")
    declared = manifest.get("tables")
    require(isinstance(declared, dict) and declared, "missing/non-object tables")
    require(set(tables) == set(declared), "table.include.list mismatch")
    # D-WAL-5: fail closed on idle-database WAL retention, including pgoutput's
    # filtered publication. Cost: shop-specific UPSERT contract; extend this
    # adapter and negative fixtures together for another heartbeat strategy.
    interval = config.get("heartbeat.interval.ms")
    require(isinstance(interval, str) and interval.isdecimal()
            and 0 < int(interval) <= 60000,
            "heartbeat.interval.ms must be positive and <=60000")
    require(config.get("heartbeat.action.query") == (
        "INSERT INTO public.cdc_heartbeat (id, updated_at) VALUES (1, NOW()) "
        "ON CONFLICT (id) DO UPDATE SET updated_at = EXCLUDED.updated_at"),
        "heartbeat.action.query must UPSERT the singleton heartbeat table")
    require("public.cdc_heartbeat" in tables, "heartbeat table must be captured")
    require(config.get("plugin.name") == "pgoutput"
            and config.get("publication.autocreate.mode") == "filtered"
            and config.get("publication.name") == "dbz_publication",
            "heartbeat requires pgoutput filtered dbz_publication")
    require(config.get("topic.heartbeat.prefix") == "__debezium-heartbeat",
            "heartbeat topic prefix must match the GitOps KafkaTopic")
    actual = schema_tables((root / SCHEMA).read_text(encoding="utf-8"))
    source_class = manifest.get("classification")
    require(isinstance(source_class, str) and source_class in CLASSES,
            "missing/invalid source classification")
    for name, table in declared.items():
        require(name in actual, f"table not found in shop DDL: {name}")
        require(isinstance(table, dict), f"{name}: table must be an object")
        require(set(table) <= {"keyFields", "classification", "columns", *TARGETS},
                f"{name}: unsupported table fields")
        for key in TARGETS:
            if key in table:
                duration(table[key], f"{name}: {key}")
        columns, keys = actual[name]
        require(table.get("keyFields") == keys, f"{name}: keyFields mismatch or missing")
        classification = table.get("classification")
        require(isinstance(classification, str) and classification in CLASSES,
                f"{name}: missing/invalid classification")
        declared_columns = table.get("columns")
        require(isinstance(declared_columns, dict) and set(declared_columns) == columns,
                f"{name}: column classification coverage mismatch")
        require(all(isinstance(value, str) and value in CLASSES
                    for value in declared_columns.values()),
                f"{name}: invalid column classification")
        require("pii" not in declared_columns.values() or classification == "pii",
                f"{name}: table classification must cover pii columns")
        require(classification != "pii" or source_class == "pii",
                "source classification must cover pii tables")
    check_registry(root, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args()
    try:
        validate(args.root, args.root / args.manifest)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        print(f"FAIL source onboarding: {exc}", file=sys.stderr)
        return 1
    print("PASS shop-cdc source manifest matches connector, DDL and data-standards registry (static only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
