#!/usr/bin/env python3
"""Check representative database schemas against policies/data-standards.yaml."""

import argparse
import fnmatch
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: install requirements-ci.txt with --require-hashes for PyYAML", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY = REPO_ROOT / "policies/data-standards.yaml"
DEFAULT_RESOURCES = REPO_ROOT / "policies/resources.yaml"
# D-PII-1 (issue #8): every file under these globs that creates a durable Iceberg table
# (`lakekeeper.*`) must be a schema source, so a new dataset cannot stay invisible to the
# registry (and therefore to classification). Cost: add the glob when a new DDL location appears.
DURABLE_DDL_GLOBS = ("gitops/charts/beluga-data/files/flink-sql/*.sql",)
DURABLE_DDL_PATTERN = "lakekeeper.*"
SQL_IDENTIFIER = r'(?:`[^`]+`|"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
CREATE_TABLE_RE = re.compile(
    rf"^\s*CREATE\s+(?:(?P<temporary>TEMPORARY|TEMP)\s+)?TABLE\s+"
    rf"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{SQL_IDENTIFIER}(?:\s*\.\s*{SQL_IDENTIFIER})*)\s*(?P<body>.*)$",
    re.IGNORECASE | re.DOTALL,
)
DOLLAR_QUOTE_RE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*\$|\$)")
# D1: selected durable DDL is the representative boundary.  This omits
# connector wire schemas (cost: no transport-schema governance); extend
# schema_sources deliberately when those schemas become canonical datasets.
# D2: metadata is a Git policy registry rather than SQL COMMENT statements.
# Cost: it is not runtime catalog state; replace the registry adapter when a
# governed catalog becomes authoritative without weakening this static gate.


def reject_duplicate_run_metadata_keys(text: str, path: Path) -> None:
    """safe_load keeps the last of two equal keys, so a second `retention` would silently win."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)

    def check(node, where: str, only: str | None = None) -> None:
        seen: set[str] = set()
        for key, value in node.value:
            name = getattr(key, "value", None)
            if only is not None and name != only:
                continue
            if name in seen:
                raise ValueError(f"{path}: {where}: duplicate key {name!r}")
            seen.add(name)
            if name == "run_metadata_tables" and isinstance(value, yaml.SequenceNode):
                for entry in value.value:
                    if isinstance(entry, yaml.MappingNode):
                        check(entry, "run_metadata_tables entry")

    if isinstance(root, yaml.MappingNode):
        check(root, "top level", "run_metadata_tables")


def load_policy(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        reject_duplicate_run_metadata_keys(text, path)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot load data standards policy {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("policy must be a mapping")
    for key in ("schema_sources", "tables", "transport_sources", "baselines"):
        if not isinstance(data.get(key), list):
            raise ValueError(f"policy {key} must be a list")
    naming, metadata = data.get("naming"), data.get("metadata")
    if not isinstance(naming, dict) or not isinstance(metadata, dict):
        raise ValueError("policy requires naming and metadata mappings")
    try:
        re.compile(naming["identifier_pattern"])
    except (KeyError, TypeError, re.error) as exc:
        raise ValueError("naming.identifier_pattern must be a valid regex") from exc
    for key in ("table_required", "column_required", "classifications"):
        if not isinstance(metadata.get(key), list) or not metadata[key]:
            raise ValueError(f"metadata.{key} must be a non-empty list")
    threshold = metadata.get("completeness_threshold_percent")
    if not isinstance(threshold, int) or not 0 <= threshold <= 100:
        raise ValueError("metadata.completeness_threshold_percent must be an integer from 0 through 100")
    if any(not isinstance(item, str) or not item.strip() for item in metadata["classifications"]):
        raise ValueError("metadata.classifications must contain non-empty strings")
    try:
        re.compile(metadata["duration_pattern"])
    except (KeyError, TypeError, re.error) as exc:
        raise ValueError("metadata.duration_pattern must be a valid regex") from exc
    return data


def normalize_identifier(value: str) -> str:
    return ".".join(part.strip().strip('`\"') for part in re.split(r"\s*\.\s*", value))


def dollar_quote_at(sql: str, index: int) -> str | None:
    """Return a PostgreSQL dollar-quote delimiter beginning at index, if any."""
    if sql[index] != "$" or (index and (sql[index - 1].isalnum() or sql[index - 1] == "_")):
        return None
    match = DOLLAR_QUOTE_RE.match(sql, index)
    return match.group(0) if match else None


def strip_sql_comments(sql: str, path: Path) -> str:
    """Replace SQL comments with whitespace while preserving quoted literals."""
    result, index, quote = [], 0, None
    while index < len(sql):
        char = sql[index]
        if quote:
            if len(quote) > 1:
                if sql.startswith(quote, index):
                    result.extend(quote)
                    index += len(quote)
                    quote = None
                    continue
                result.append(char)
                index += 1
                continue
            result.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    result.append(sql[index + 1])
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        dollar_quote = dollar_quote_at(sql, index)
        if dollar_quote:
            quote = dollar_quote
            result.extend(dollar_quote)
            index += len(dollar_quote)
            continue
        if char in "'`\"":
            quote = char
            result.append(char)
            index += 1
            continue
        if sql.startswith("--", index):
            while index < len(sql) and sql[index] not in "\r\n":
                result.append(" ")
                index += 1
            continue
        if sql.startswith("/*", index):
            result.extend("  ")
            index += 2
            while index < len(sql) and not sql.startswith("*/", index):
                result.append("\n" if sql[index] == "\n" else " ")
                index += 1
            if index == len(sql):
                raise ValueError(f"{path}: unsupported DDL form: unterminated block comment")
            result.extend("  ")
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def split_sql_statements(sql: str) -> list[str]:
    """Split semicolon-terminated SQL while preserving semicolons in literals."""
    statements, current, quote = [], [], None
    index = 0
    while index < len(sql):
        if quote and len(quote) > 1:
            if sql.startswith(quote, index):
                current.extend(quote)
                index += len(quote)
                quote = None
                continue
            current.append(sql[index])
            index += 1
            continue
        if not quote:
            dollar_quote = dollar_quote_at(sql, index)
            if dollar_quote:
                current.extend(dollar_quote)
                index += len(dollar_quote)
                quote = dollar_quote
                continue
        char = sql[index]
        current.append(char)
        if quote:
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    current.append(sql[index + 1])
                    index += 2
                    continue
                quote = None
        elif char in "'`\"":
            quote = char
        elif char == ";":
            statements.append("".join(current[:-1]))
            current = []
        index += 1
    if "".join(current).strip():
        statements.append("".join(current))
    return statements


def split_definitions(body: str) -> list[str]:
    parts, current, depth, quote = [], [], 0, None
    index = 0
    while index < len(body):
        if quote and len(quote) > 1:
            if body.startswith(quote, index):
                current.extend(quote)
                index += len(quote)
                quote = None
                continue
            current.append(body[index])
            index += 1
            continue
        if not quote:
            dollar_quote = dollar_quote_at(body, index)
            if dollar_quote:
                current.extend(dollar_quote)
                index += len(dollar_quote)
                quote = dollar_quote
                continue
        char = body[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            index += 1
            continue
        if char in "'`\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def table_body(sql: str, open_paren: int) -> tuple[str, int]:
    depth, quote = 0, None
    index = open_paren
    while index < len(sql):
        if quote and len(quote) > 1:
            if sql.startswith(quote, index):
                index += len(quote)
                quote = None
                continue
            index += 1
            continue
        if not quote:
            dollar_quote = dollar_quote_at(sql, index)
            if dollar_quote:
                quote = dollar_quote
                index += len(dollar_quote)
                continue
        char = sql[index]
        if quote:
            if char == quote:
                quote = None
            index += 1
            continue
        if char in "'`\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return sql[open_paren + 1:index], index
        index += 1
    raise ValueError("unterminated CREATE TABLE definition")


def parse_table_statement(statement: str, path: Path) -> tuple[str, dict[str, str], str | None] | None:
    """Parse one CREATE TABLE statement, failing closed for unsupported forms."""
    match = CREATE_TABLE_RE.match(statement)
    if not match:
        if re.match(r"^\s*CREATE\b", statement, re.I) and re.search(r"\bTABLE\b", statement, re.I):
            raise ValueError(f"{path}: unsupported DDL form: cannot parse CREATE TABLE statement")
        return None
    if match.group("temporary"):
        return None

    object_name = normalize_identifier(match.group("name"))
    body = match.group("body").lstrip()
    if body.startswith("("):
        try:
            definition_body, close_paren = table_body(body, 0)
        except ValueError as exc:
            raise ValueError(f"{path}: unsupported DDL form for {object_name}: {exc}") from exc
        suffix = body[close_paren + 1:].strip()
        if suffix and not re.match(r"^WITH\s*\(", suffix, re.I):
            return object_name, {}, "unsupported DDL form: column-list table has unsupported trailing clause"
        columns = {}
        for definition in split_definitions(definition_body):
            if not definition or re.match(r"^(PRIMARY|FOREIGN|UNIQUE|CONSTRAINT|WATERMARK|CHECK)\b", definition, re.I):
                continue
            column_match = re.match(r"\s*([`\"A-Za-z_][`\"A-Za-z0-9_]*)\s+(.+)$", definition, re.S)
            if not column_match:
                return object_name, {}, "unsupported DDL form: cannot parse column definition"
            name = normalize_identifier(column_match.group(1))
            columns[name] = re.sub(r"\s+", " ", column_match.group(2)).upper()
        return object_name, columns, None
    if re.match(r"^AS\s+(?:SELECT|WITH)\b", body, re.I):
        return object_name, {}, "unsupported DDL form: CTAS has no declared column definitions"
    if re.match(r"^LIKE\b", body, re.I):
        return object_name, {}, "unsupported DDL form: LIKE has no declared column definitions"
    return object_name, {}, "unsupported DDL form: expected a column list, AS SELECT, or LIKE"


def parse_tables(path: Path) -> dict[str, tuple[dict[str, str], str | None]]:
    sql = strip_sql_comments(path.read_text(encoding="utf-8"), path)
    tables = {}
    for statement in split_sql_statements(sql):
        parsed = parse_table_statement(statement, path)
        if parsed is not None:
            object_name, columns, unsupported = parsed
            tables[object_name] = columns, unsupported
    return tables


def metadata_score(table: dict, table_required: list[str], column_required: list[str], actual_columns: list[str]) -> tuple[int, int, float, list[str]]:
    missing = []
    table_metadata = table.get("metadata") if isinstance(table.get("metadata"), dict) else {}
    for field in table_required:
        if not isinstance(table_metadata.get(field), str) or not table_metadata[field].strip():
            missing.append(f"table.{field}")
    columns = table.get("columns") if isinstance(table.get("columns"), dict) else {}
    for name in actual_columns:
        column = columns.get(name)
        values = column if isinstance(column, dict) else {}
        for field in column_required:
            if not isinstance(values.get(field), str) or not values[field].strip():
                missing.append(f"column.{name}.{field}")
    total = len(table_required) + len(column_required) * len(actual_columns)
    present = total - len(missing)
    return present, total, (100 * present / total if total else 0), missing


def parse_dbt_models(path: Path) -> dict[str, tuple[dict[str, str | None], str | None]]:
    """D-PII-3: read dbt model outputs and their declared columns from a dbt properties file.

    dbt models are SELECTs, not DDL, so their governed columns are the ones declared in the
    properties file (`models[].columns[].name`). Column types are not declared there, so each
    type is None and the suffix-type rule is skipped for it. Cost: the check trusts the declared
    column list, not the compiled relation (check-dbt-project.py owns model behaviour).
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot load dbt properties {path}: {exc}") from exc
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        raise ValueError(f"{path}: dbt properties file has no models list")
    found = {}
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            raise ValueError(f"{path}: every dbt model requires a name")
        columns = model.get("columns")
        names = [item.get("name") for item in columns or [] if isinstance(item, dict)]
        if not names or not all(isinstance(name, str) and name for name in names):
            found[model["name"]] = {}, "unsupported dbt model: no declared column names"
            continue
        found[model["name"]] = {name: None for name in names}, None
    return found


def dbt_model_schema(root: Path, properties: str, model: str) -> tuple[str | None, str | None]:
    """D-PII-3: return (schema, error) for a dbt model from its folder's `+schema` in dbt_project.yml.

    Assumes the properties file sits in the project's model directory and that the project's
    generate_schema_name macro uses the custom schema verbatim (dbt/macros, D-DBT-1). A model that
    sets `config(...)` in its SQL, or has no folder-level `+schema`, is not determinable and fails.
    """
    models_dir = (root / properties).parent
    project_file = models_dir.parent / "dbt_project.yml"
    try:
        project = yaml.safe_load(project_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None, f"cannot read {project_file.relative_to(root).as_posix()}"
    if not isinstance(project, dict) or models_dir.name not in (project.get("model-paths") or ["models"]):
        return None, f"{properties} is not in a model-paths directory of its dbt_project.yml"
    candidates = sorted(models_dir.rglob(f"{model}.sql"))
    if len(candidates) != 1:
        return None, f"expected exactly one model file {model}.sql under {models_dir.relative_to(root).as_posix()}, found {len(candidates)}"
    if re.search(r"\bconfig\s*\(", candidates[0].read_text(encoding="utf-8")):
        return None, f"{candidates[0].relative_to(root).as_posix()} sets config() in SQL; schema not determinable"
    config = (project.get("models") or {}).get(project.get("name"))
    schema = None
    # D-PII-4 review: dbt accepts `schema` with or without `+`; both at one level is ambiguous.
    levels = [config]
    # dbt matches the config tree along the fqn [project, *folders, model name], deepest wins, so a
    # key equal to the model's name under its folder applies to it too (D-PII-6 review).
    for part in [*candidates[0].relative_to(models_dir).parent.parts, model]:
        config = config.get(part) if isinstance(config, dict) else None
        levels.append(config)
    for level in levels:
        if not isinstance(level, dict):
            continue
        if "+schema" in level and "schema" in level:
            return None, f"dbt_project.yml sets both schema and +schema for {model}'s folder; schema not determinable"
        if "+schema" in level or "schema" in level:
            schema = level.get("+schema", level.get("schema"))
    if not isinstance(schema, str) or not schema:
        return None, f"no schema or +schema configured for {model}; schema not determinable"
    return schema, None


def matching_objects(root: Path, sources: list[dict]) -> dict[tuple[str, str], tuple[dict[str, str | None], str | None]]:
    found = {}
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("path"), str):
            raise ValueError("each schema_sources item requires path")
        kind = source.get("kind", "ddl")
        if kind == "dbt_models":
            path = root / source["path"]
            if not path.is_file():
                raise ValueError(f"schema source does not exist: {source['path']}")
            for model_name, table in parse_dbt_models(path).items():
                found[(source["path"], model_name)] = table
            continue
        if kind != "ddl":
            raise ValueError(f"schema source {source['path']} has unknown kind {kind!r}")
        patterns = source.get("include_ddl")
        if not isinstance(patterns, list) or not patterns or not all(isinstance(item, str) for item in patterns):
            raise ValueError(f"schema source {source['path']} requires non-empty include_ddl")
        path = root / source["path"]
        if not path.is_file():
            raise ValueError(f"schema source does not exist: {source['path']}")
        for object_name, table in parse_tables(path).items():
            if any(fnmatch.fnmatchcase(object_name.lower(), pattern.lower()) for pattern in patterns):
                found[(source["path"], object_name)] = table
    return found


def validate(root: Path, policy: dict) -> tuple[list[str], list[str]]:
    errors, scores = [], []
    metadata, naming = policy["metadata"], policy["naming"]
    objects = matching_objects(root, policy["schema_sources"])
    dbt_sources = {item["path"] for item in policy["schema_sources"] if isinstance(item, dict) and item.get("kind") == "dbt_models"}
    declared = {}
    ids = set()
    violations = set()

    # D3: compare discovered DDL to registry entries both ways so a new durable
    # table cannot be added under a selected source without governance metadata.
    # Cost: source selectors need maintenance; the escape hatch is an explicit
    # schema_sources selector change, reviewed with the new dataset's metadata.
    for table in policy["tables"]:
        if not isinstance(table, dict):
            errors.append("policy tables items must be mappings")
            continue
        table_id, source, ddl_object = table.get("id"), table.get("source"), table.get("ddl_object")
        if not all(isinstance(value, str) and value for value in (table_id, source, ddl_object)):
            errors.append("policy table requires non-empty id, source, and ddl_object")
            continue
        if table_id in ids:
            errors.append(f"duplicate table id: {table_id}")
            continue
        ids.add(table_id)
        key = (source, normalize_identifier(ddl_object))
        if key in declared:
            errors.append(f"duplicate DDL declaration: {source}:{ddl_object}")
            continue
        declared[key] = table

    for key in sorted(objects):
        if key not in declared:
            errors.append(f"unregistered representative DDL: {key[0]}:{key[1]}")
        _, unsupported = objects[key]
        if unsupported:
            errors.append(f"{key[0]}:{key[1]}: {unsupported}")
    for key, table in declared.items():
        if key not in objects:
            errors.append(f"stale registry DDL entry: {table['id']} -> {key[0]}:{key[1]}")
            continue
        columns, unsupported = objects[key]
        if unsupported:
            continue
        if key[0] in dbt_sources:
            schema, problem = dbt_model_schema(root, key[0], key[1])
            if problem:
                errors.append(f"{table['id']}: {problem}")
            elif table["id"] != f"iceberg.{schema}.{key[1]}":
                errors.append(f"{table['id']} does not match dbt model {key[1]} built in schema {schema} (expected iceberg.{schema}.{key[1]})")
        pattern = re.compile(naming["identifier_pattern"])
        for identifier in key[1].split(".") + list(columns):
            if not pattern.fullmatch(identifier):
                violations.add(f"{table['id']}:identifier:{identifier}:snake_case")
        registered_columns = table.get("columns") if isinstance(table.get("columns"), dict) else {}
        table_metadata = table.get("metadata") if isinstance(table.get("metadata"), dict) else {}
        allowed_classifications = set(metadata["classifications"])
        if table_metadata.get("classification") not in allowed_classifications:
            errors.append(f"{table['id']} has invalid table classification: {table_metadata.get('classification')!r}")
        duration_pattern = re.compile(metadata["duration_pattern"])
        for field in ("retention", "freshness"):
            value = table_metadata.get(field)
            if isinstance(value, str) and value and not duration_pattern.fullmatch(value):
                errors.append(f"{table['id']} {field} is not an ISO-8601 duration: {value!r}")
        for name in sorted(columns):
            if name not in registered_columns:
                errors.append(f"{table['id']} missing column metadata registry entry: {name}")
        for name in sorted(registered_columns):
            if name not in columns:
                errors.append(f"{table['id']} stale column metadata registry entry: {name}")
            elif not isinstance(registered_columns[name], dict) or registered_columns[name].get("classification") not in allowed_classifications:
                errors.append(f"{table['id']}.{name} has invalid column classification")
        for name, type_expression in columns.items():
            if name in naming.get("reserved_identifiers", []):
                violations.add(f"{table['id']}:column:{name}:reserved_identifier")
            if type_expression is None:
                continue  # dbt model column: no declared type to check (parse_dbt_models)
            for suffix, allowed_types in naming.get("suffix_types", {}).items():
                if name.endswith(suffix) and not any(type_expression.startswith(value.upper()) for value in allowed_types):
                    violations.add(f"{table['id']}:column:{name}:{suffix}_type")
        present, total, percent, missing = metadata_score(table, metadata["table_required"], metadata["column_required"], list(columns))
        scores.append(f"METADATA {table['id']}: {present}/{total} ({percent:.1f}%)")
        if missing:
            errors.append(f"{table['id']} metadata missing: {', '.join(missing)}")
        if percent < metadata["completeness_threshold_percent"]:
            errors.append(f"{table['id']} metadata completeness {percent:.1f}% is below {metadata['completeness_threshold_percent']}%")

    baseline_ids = set()
    for item in policy["baselines"]:
        if not isinstance(item, dict) or not all(isinstance(item.get(field), str) and item[field].strip() for field in ("id", "reason")) or not isinstance(item.get("issue"), int):
            errors.append("baseline requires non-empty id/reason and integer issue")
            continue
        if item["id"] in baseline_ids:
            errors.append(f"duplicate baseline: {item['id']}")
        baseline_ids.add(item["id"])
    for baseline_id in sorted(baseline_ids - violations):
        errors.append(f"stale baseline entry no longer matches a violation: {baseline_id}")
    for violation in sorted(violations - baseline_ids):
        errors.append(f"standards violation: {violation}")
    return errors, scores


def registry_key(resource: dict) -> str:
    """Map a policies/resources.yaml resource to its data-standards registry id."""
    prefix = "postgres" if resource.get("engine") == "postgres" else "iceberg"
    return f"{prefix}.{resource.get('resource')}"


def classification_errors(policy: dict, resources: dict) -> list[str]:
    """D-PII-1 (issue #8): the registry is the classification source; enforcement must match it.

    For every resources.yaml entry that has a registry table, the table classification must be
    equal and `sensitiveColumns` must equal the registry's `pii` columns, so a masked grant can
    never leave a registry-PII column unmasked (the compiler only masks `sensitiveColumns`).
    A `pii` resource without a registry entry fails. A registry `pii` table without a resource is
    allowed: it stays default-denied. Cost: two files to edit per PII change; escape hatch: none,
    the mismatch is the defect this catches.
    """
    errors = []
    registry = {}
    for table in policy["tables"]:
        if not isinstance(table, dict) or not isinstance(table.get("id"), str):
            continue
        columns = table.get("columns") if isinstance(table.get("columns"), dict) else {}
        registry[table["id"]] = (
            (table.get("metadata") or {}).get("classification"),
            sorted(name for name, meta in columns.items() if isinstance(meta, dict) and meta.get("classification") == "pii"),
        )
    items = resources.get("resources") if isinstance(resources, dict) else None
    if not isinstance(items, list):
        return ["resources policy requires a resources list"]
    for resource in items:
        if not isinstance(resource, dict) or not isinstance(resource.get("resource"), str):
            errors.append("resources policy items require a resource name")
            continue
        key = registry_key(resource)
        declared = resource.get("classification")
        sensitive = sorted(resource.get("sensitiveColumns") or [])
        if key not in registry:
            if declared == "pii":
                errors.append(f"pii resource {resource['resource']} has no registry entry {key}")
            continue
        expected, pii_columns = registry[key]
        if declared != expected:
            errors.append(f"resource {resource['resource']} classification {declared!r} differs from registry {key} {expected!r}")
        if sensitive != pii_columns:
            errors.append(
                f"resource {resource['resource']} sensitiveColumns {sensitive} differ from registry {key} pii columns {pii_columns}"
            )
    return errors


# D-PII-9 (issue #8): Trino requires a column mask to return the column's own type, and `hash` and
# `partial` return an unbounded varchar. On any other type every query on that table fails for the
# masked role, including queries that do not select the column (measured on Trino 484).
# Only Flink `STRING` (Iceberg `string`, Trino `varchar`) is accepted. VARCHAR(n)/CHAR(n) may land
# as Iceberg `string` too, but that is not relied on. dbt `data_type` is not trusted either, and the
# postgres engine has no column masks. Cost: such columns take only `null`; escape hatch: declare
# the column STRING, or extend this rule with a type proven against real Trino.
FLINK_UNBOUNDED_STRING_RE = re.compile(r"STRING(?: (?:NOT )?NULL)?(?: COMMENT '(?:[^']|'')*')?")


def mask_type_errors(root: Path, policy: dict, resources: dict) -> list[str]:
    """Reject column masks that the column's declared type cannot carry; unknown is an error.

    `resources[].grants[].columnMask` is the only place a mask can be declared (schema.ts: every
    other grant form is a strict object without it). Types come from the static DDL, not the live
    catalog.
    """
    items = resources.get("resources") if isinstance(resources, dict) else None
    if not isinstance(items, list):
        return []  # classification_errors reports this
    objects = matching_objects(root, policy["schema_sources"])
    registry = {t["id"]: t for t in policy["tables"] if isinstance(t, dict) and isinstance(t.get("id"), str)}
    errors = []
    for resource in items:
        if not isinstance(resource, dict) or not isinstance(resource.get("resource"), str):
            continue  # classification_errors reports this
        name = resource["resource"]
        table = registry.get(registry_key(resource))
        columns, source, ddl_object = {}, "", ""
        if table is not None:
            source, ddl_object = str(table.get("source")), normalize_identifier(str(table.get("ddl_object")))
            columns = objects.get((source, ddl_object), ({}, None))[0]
        # The type is what Trino sees only for the Flink-built Iceberg table of the same name.
        flink_built = (
            resource.get("engine", "trino") == "trino"
            and ddl_object == f"lakekeeper.{name}"
            and any(fnmatch.fnmatchcase(source, pattern) for pattern in DURABLE_DDL_GLOBS)
        )
        for grant in resource.get("grants") or []:
            masks = grant.get("columnMask") if isinstance(grant, dict) else None
            if masks is None:
                continue
            if not isinstance(masks, dict):
                errors.append(f"resource {name} columnMask must be a mapping of column to mask kind")
                continue
            for column, kind in masks.items():
                prefix = f"resource {name} column {column}: {kind} mask"
                if table is None:
                    errors.append(f"{prefix} on a resource with no registry entry {registry_key(resource)}")
                elif column not in columns:
                    errors.append(f"{prefix} on an unknown column (not in the DDL of {registry_key(resource)})")
                elif kind != "null":
                    # A type from another source (dbt) says nothing about Trino: report it as undeclared.
                    declared = columns[column] if flink_built or resource.get("engine") == "postgres" else None
                    if flink_built and declared and FLINK_UNBOUNDED_STRING_RE.fullmatch(declared):
                        continue
                    errors.append(
                        f"{prefix} needs an unbounded varchar column, type is {declared or 'undeclared'}; "
                        'use "null" instead'
                    )
    return errors


def coverage_errors(root: Path, policy: dict) -> list[str]:
    """D-PII-1: durable Iceberg DDL outside schema_sources is an unregistered dataset."""
    sources = {item.get("path") for item in policy["schema_sources"] if isinstance(item, dict)}
    errors = []
    for pattern in DURABLE_DDL_GLOBS:
        for path in sorted(root.glob(pattern)):
            relative = path.relative_to(root).as_posix()
            durable = sorted(name for name in parse_tables(path) if fnmatch.fnmatchcase(name.lower(), DURABLE_DDL_PATTERN))
            if durable and relative not in sources:
                errors.append(f"durable DDL outside schema_sources: {relative}: {', '.join(durable)}")
    return errors


TRANSPORT_KINDS = ("kafka_topic", "flink_job")


def evidence_declares(text: str, name: str) -> bool:
    """True when `name` is a whole quoted token or the whole value of a `name:`/`topicName:` key.

    A substring match would accept fragments such as `cdc` or `customers`; this requires the
    exact identifier. Cost: an unquoted mention elsewhere does not count as evidence.
    """
    escaped = re.escape(name)
    if re.search(rf"[\"']{escaped}[\"']", text):
        return True
    return re.search(rf"(?m)^\s*(?:-\s*)?(?:name|topicName)\s*:\s*{escaped}\s*(?:#.*)?$", text) is not None


def lineage_errors(root: Path, policy: dict) -> list[str]:
    """D-PII-3 (issues #8 G7, #19 L1): declared lineage and PII propagation over the registry.

    Nodes are registry tables plus `transport_sources` (Kafka topics, Flink jobs: carriers, not
    governed datasets). Every node declares either `root: <reason>` (a system of record or an
    external producer) or a non-empty `derived_from` list of node ids; ids must exist and the
    graph must be acyclic. Flink jobs and tables built by a Flink SQL file or a dbt model cannot be
    roots. A transport must name an `evidence` file that declares its exact `name`
    (evidence_declares).

    Propagation, checked edge by edge (so it holds transitively, every node being classified):
    - a table with any `pii` column must itself be `pii`;
    - a node with a direct `pii` input must be `pii`, unless it is a table with a non-empty
      `declassified_by` note; transports can never declassify (they carry records unchanged);
    - "upstream pii columns" are the `pii` columns of the nearest input tables (whatever those
      tables' own classification), looking through transports. On every derived table a
      same-named column must be `pii`; a declassified table may not contain one at all;
    - `declassified_by` on a table that is `pii` or has no `pii` input is stale and fails.
    Cost: names are the only column-lineage signal (a renamed pass-through is not caught, L4/#88).
    The declared edges themselves are compared with the Flink SQL, dbt and Debezium sources by
    derived_edge_errors (D-PII-4); this function trusts them.
    Escape hatch: `declassified_by`, which is reviewed with the transformation it describes.
    """
    errors: list[str] = []
    allowed = set(policy["metadata"]["classifications"])
    nodes: dict[str, dict] = {}
    # Tables whose schema source is a Flink SQL job or a dbt model are built from other data by
    # construction, so they can never be lineage roots.
    built_sources = {
        item.get("path") for item in policy.get("schema_sources") or []
        if isinstance(item, dict) and isinstance(item.get("path"), str) and (
            item.get("kind") == "dbt_models"
            or any(fnmatch.fnmatchcase(item["path"], pattern) for pattern in DURABLE_DDL_GLOBS)
        )
    }
    for table in policy["tables"]:
        if not isinstance(table, dict) or not isinstance(table.get("id"), str):
            continue  # validate() reports malformed table entries
        metadata = table.get("metadata") if isinstance(table.get("metadata"), dict) else {}
        columns = table.get("columns") if isinstance(table.get("columns"), dict) else {}
        nodes[table["id"]] = {
            "table": True,
            "classification": metadata.get("classification"),
            "columns": {name: (meta or {}).get("classification") if isinstance(meta, dict) else None for name, meta in columns.items()},
            "derived_from": table.get("derived_from"),
            "root": table.get("root"),
            "declassified_by": table.get("declassified_by"),
            "built": table.get("source") in built_sources,
        }
    for transport in policy.get("transport_sources") or []:
        if not isinstance(transport, dict) or not isinstance(transport.get("id"), str) or not transport["id"]:
            errors.append("transport_sources items require a non-empty id")
            continue
        transport_id = transport["id"]
        if transport_id in nodes:
            errors.append(f"duplicate lineage node id: {transport_id}")
            continue
        if transport.get("kind") not in TRANSPORT_KINDS:
            errors.append(f"transport {transport_id} kind must be one of {list(TRANSPORT_KINDS)}")
        if transport.get("classification") not in allowed:
            errors.append(f"transport {transport_id} has invalid classification: {transport.get('classification')!r}")
        if not isinstance(transport.get("description"), str) or not transport["description"].strip():
            errors.append(f"transport {transport_id} requires a description")
        if "declassified_by" in transport:
            errors.append(f"transport {transport_id} cannot declare declassified_by: transports carry records unchanged")
        name, evidence = transport.get("name"), transport.get("evidence")
        if not isinstance(name, str) or not name or not isinstance(evidence, str) or not evidence:
            errors.append(f"transport {transport_id} requires name and evidence")
        else:
            path = root / evidence
            try:
                text = path.read_text(encoding="utf-8") if path.is_file() else None
            except (OSError, UnicodeError):
                text = None
            if text is None:
                errors.append(f"transport {transport_id} evidence file does not exist: {evidence}")
            elif not evidence_declares(text, name):
                errors.append(f"transport {transport_id} name {name!r} is not declared in its evidence file {evidence}")
        nodes[transport_id] = {
            "table": False,
            "classification": transport.get("classification"),
            "columns": {},
            "derived_from": transport.get("derived_from"),
            "root": transport.get("root"),
            "declassified_by": None,
            "built": transport.get("kind") == "flink_job",
        }

    inputs: dict[str, list[str]] = {}
    for node_id, node in nodes.items():
        derived, root_reason = node["derived_from"], node["root"]
        inputs[node_id] = []
        if root_reason is not None:
            if node["built"]:
                errors.append(f"{node_id} cannot be a lineage root: a Flink job or a Flink/dbt-built table always has an input")
            if not isinstance(root_reason, str) or not root_reason.strip():
                errors.append(f"{node_id} root must be a non-empty reason")
            if derived is not None:
                errors.append(f"{node_id} declares both root and derived_from")
            continue
        if not isinstance(derived, list) or not derived or not all(isinstance(ref, str) and ref for ref in derived):
            errors.append(f"{node_id} must declare derived_from (non-empty list of lineage ids) or root")
            continue
        if len(set(derived)) != len(derived):
            errors.append(f"{node_id} derived_from lists an id twice")
        for ref in derived:
            if ref not in nodes:
                errors.append(f"{node_id} derived_from references undeclared lineage id: {ref}")
            elif ref not in inputs[node_id]:
                inputs[node_id].append(ref)

    # Kahn's algorithm: whatever cannot be ordered sits on (or behind) a cycle.
    pending = {node_id: len(refs) for node_id, refs in inputs.items()}
    children: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for node_id, refs in inputs.items():
        for ref in refs:
            children[ref].append(node_id)
    ready = [node_id for node_id, count in pending.items() if count == 0]
    ordered = []
    while ready:
        current = ready.pop()
        ordered.append(current)
        for child in children[current]:
            pending[child] -= 1
            if pending[child] == 0:
                ready.append(child)
    if len(ordered) != len(nodes):
        errors.append(f"lineage cycle among: {', '.join(sorted(set(nodes) - set(ordered)))}")
        return errors  # propagation over a cyclic graph is undefined; fail before it

    def upstream_pii_columns(node_id: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for ref in inputs[node_id]:
            if nodes[ref]["table"]:
                for column, classification in nodes[ref]["columns"].items():
                    if classification == "pii":
                        found.setdefault(column, ref)
            else:
                for column, owner in upstream_pii_columns(ref).items():
                    found.setdefault(column, owner)
        return found

    for node_id in ordered:
        node = nodes[node_id]
        pii_inputs = sorted(ref for ref in inputs[node_id] if nodes[ref]["classification"] == "pii")
        note = node["declassified_by"]
        justified = isinstance(note, str) and bool(note.strip())
        if note is not None and not justified:
            errors.append(f"{node_id} declassified_by must be a non-empty transformation note")
        # Rule 1: a table holding any pii column is itself pii, so a pii column can never hide
        # inside an `internal` table (and escape the table-level propagation below).
        own_pii = sorted(column for column, value in node["columns"].items() if value == "pii")
        if node["table"] and own_pii and node["classification"] != "pii":
            errors.append(
                f"{node_id} has pii column(s) {', '.join(own_pii)} but is classified {node['classification']!r}"
            )
        # Rule 2: table-level propagation.
        declassified = False
        if node["classification"] == "pii":
            if note is not None:
                errors.append(f"{node_id} declassified_by is stale: the table is still classified pii")
        elif not pii_inputs:
            if note is not None:
                errors.append(f"{node_id} declassified_by is stale: no input is classified pii")
        elif not node["table"] or not justified:
            errors.append(
                f"{node_id} is derived from pii input(s) {', '.join(pii_inputs)} but classified "
                f"{node['classification']!r} without a declassified_by justification"
            )
        else:
            declassified = True
        # Rule 3: same-named upstream pii columns, on every derived table whatever its classification.
        if not node["table"]:
            continue
        for column, owner in sorted(upstream_pii_columns(node_id).items()):
            if column not in node["columns"]:
                continue
            if declassified:
                errors.append(
                    f"{node_id} is declassified but keeps column {column}, a pass-through of pii column {owner}.{column}"
                )
            elif node["columns"][column] != "pii":
                errors.append(
                    f"{node_id}.{column} passes through pii column {owner}.{column} "
                    f"but is classified {node['columns'][column]!r}"
                )
    return errors


# D-PII-4 (issues #8 G7, #19 L1b): declared edges are compared with edges derived from the real
# sources. Parsing is regex/line based on the forms this repo uses and fails closed on anything
# else, so an unparsed construct can never hide an input. Review of the first revision found 15
# bypasses (hints, comma joins after subqueries, Jinja modifiers, JSON escapes, CTE shadowing, ...);
# the rules below prefer rejecting a construct over interpreting it.
DEBEZIUM_CONFIG_GLOBS = ("gitops/charts/beluga-data/templates/*.yaml",)
DEBEZIUM_POSTGRES_CLASS = "io.debezium.connector.postgresql.PostgresConnector"
# Every key of a parsed Debezium config must be in this list. Anything else (transforms, predicates,
# topic.naming.strategy, snapshot.select.statement.overrides, column/message-key options, a custom
# snapshot mode class, ...) can change which rows land in which topic, so it fails closed.
DEBEZIUM_ALLOWED_KEYS = {
    "connector.class", "database.hostname", "database.port", "database.user", "database.password",
    "database.dbname", "topic.prefix", "plugin.name", "slot.name", "table.include.list",
    "publication.name", "publication.autocreate.mode", "heartbeat.interval.ms", "heartbeat.action.query",
    "topic.heartbeat.prefix", "decimal.handling.mode", "snapshot.mode",
}
DEBEZIUM_SNAPSHOT_MODES = {"initial", "initial_only", "when_needed", "no_data", "never", "always"}
# heartbeat.action.query may only write literal values into one table: no SELECT/FROM/WITH/COPY that
# could copy rows of a captured table into another captured table's topic, and no function call other
# than NOW() (a user-defined function could have side effects).
HEARTBEAT_VALUE = r"(?:-?\d+(?:\.\d+)?|'[^'$\\]*'|NOW\(\)|CURRENT_TIMESTAMP|TRUE|FALSE|NULL)"
HEARTBEAT_QUERY_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+(?P<table>[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*)\s*\([a-z0-9_,\s]*\)\s*VALUES\s*\(\s*"
    + HEARTBEAT_VALUE + r"(?:\s*,\s*" + HEARTBEAT_VALUE + r")*\s*\)"
    r"(?:\s*ON\s+CONFLICT\s*\([^()]*\)\s*DO\s+UPDATE\s+SET\s+[a-z_]+\s*=\s*EXCLUDED\.[a-z_]+(?:\s*,\s*[a-z_]+\s*=\s*EXCLUDED\.[a-z_]+)*)?\s*;?\s*$",
    re.I,
)
FLINK_KAFKA_CONNECTORS = ("kafka", "upsert-kafka")
# The Kafka client options (bootstrap servers, SASL) are injected by the chart in place of
# __KAFKA_CLIENT_OPTIONS__; a SQL file that sets its own bootstrap servers could read another cluster's
# topic of the same name. The chart template must point every bootstrap value at the platform Kafka.
FLINK_JOBS_TEMPLATE = "gitops/charts/beluga-data/templates/14-flink-jobs.yaml"
PLATFORM_KAFKA_BOOTSTRAP_RE = re.compile(r"^beluga-kafka-kafka-bootstrap(?:\.streaming\.svc\.cluster\.local)?:")
# Where the root tables live: files/shop-schema.sql is applied to this host and database by the seed
# hook (SHOP_SEED_TEMPLATE); a Debezium connector must capture the same database.
SHOP_SEED_TEMPLATE = "gitops/charts/beluga-data/templates/02b-shop-seed.yaml"
DEBEZIUM_SOURCE_DATABASE = {
    "database.hostname": "postgres-main-rw.database.svc.cluster.local", "database.port": "5432", "database.dbname": "shop",
}
# Every file under these globs is searched for `connector.class` (any case); a mention outside the
# parsed DEBEZIUM_CONFIG_GLOBS fails, so moving a connector into a .tpl or files/*.json cannot drop
# its coverage.
CONNECTOR_SCAN_GLOBS = ("gitops/**/*",)
# Other ways to run a Kafka Connect connector or replicate topics, which the heredoc parser does not
# read: Strimzi connector/mirror resources (the class sits in spec.class), the annotation that lets
# KafkaConnector resources drive a Connect cluster, and Debezium or MirrorMaker class names. Any match
# outside a parsed heredoc JSON body fails (case-insensitive). The `kind` match is not anchored to a
# block-YAML line, so JSON (`"kind": "KafkaConnector"`), flow style (`{kind: KafkaConnector, ...}`),
# quoted keys or values and a YAML tag (`kind: !!str KafkaConnector`) are caught too (D-PII-5).
CONNECT_RESOURCE_RES = (
    re.compile(
        r"(?<![\w.-])['\"]?kind['\"]?\s*:\s*(?:![^\s,{}\[\]]*\s+)?['\"]?(?:KafkaConnector|KafkaConnect|KafkaMirrorMaker2?)(?![\w.-])",
        re.I,
    ),
    re.compile(r"strimzi\.io/use-connector-resources", re.I),
    re.compile(r"io\.debezium\.", re.I),
    re.compile(r"org\.apache\.kafka\.connect\.mirror", re.I),
)
FLINK_STATEMENT_RE = re.compile(
    r"^\s*(?:SET|RESET|CREATE\s+CATALOG|CREATE\s+DATABASE|CREATE\s+(?:TEMPORARY\s+)?TABLE|INSERT)\b", re.I
)
INSERT_RE = re.compile(
    rf"^\s*INSERT\s+(?:INTO|OVERWRITE)\s+(?:TABLE\s+)?(?P<target>{SQL_IDENTIFIER}(?:\s*\.\s*{SQL_IDENTIFIER})*)(?P<query>.*)$",
    re.I | re.S,
)
CREATE_CATALOG_RE = re.compile(rf"^\s*CREATE\s+CATALOG\s+(?P<name>{SQL_IDENTIFIER})\s+WITH\s*\((?P<options>.*)\)\s*$", re.I | re.S)
WITH_OPTION_RE = re.compile(r"'((?:[^']|'')*)'\s*=\s*'((?:[^']|'')*)'")
RELATION_NAME_RE = re.compile(rf"{SQL_IDENTIFIER}(?:\s*\.\s*{SQL_IDENTIFIER})*")
PLAIN_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Words that end a FROM/JOIN item instead of aliasing it.
RELATION_FOLLOWERS = {
    "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS",
    "OUTER", "ON", "USING", "UNION", "EXCEPT", "INTERSECT", "MINUS", "WINDOW", "FOR", "NATURAL",
    "LATERAL", "QUALIFY", "OFFSET", "FETCH", "MATCH_RECOGNIZE", "TABLESAMPLE", "SELECT",
}
# Words that end a FROM clause at its own bracket depth (used by the comma-join check). Only words
# reserved in both Trino and Flink (Calcite) count, so none can be an alias or a bare column name;
# GROUP and ORDER count only when followed by BY, and no word counts after a `.`. Anything else
# (LIMIT, QUALIFY, WINDOW, MINUS, ...) keeps the clause open, so a later comma still fails.
FROM_CLAUSE_END = {"WHERE", "HAVING", "UNION", "EXCEPT", "INTERSECT"}
FROM_CLAUSE_END_WITH_BY = {"GROUP", "ORDER"}
# Relation-position keywords this parser does not resolve; meeting one fails closed.
UNSUPPORTED_RELATIONS = {"LATERAL", "UNNEST", "VALUES", "SELECT", "ONLY"}
# `FROM` inside these functions is an argument separator, not a relation (EXTRACT(YEAR FROM ts)).
FROM_ARGUMENT_FUNCTIONS = {"EXTRACT", "SUBSTRING", "SUBSTR", "TRIM", "OVERLAY", "POSITION"}
# `WITH` that is part of a type or table function, not a CTE list.
NON_CTE_WITH_RE = re.compile(r"\bWITH\s+(?:TIME\s+ZONE|LOCAL\s+TIME\s+ZONE|ORDINALITY)\b", re.I)
CI_VALUE_RE = re.compile(r"^\{\{\s*(?P<ci>.+)\s+if\s+target\.name\s*==\s*['\"]ci['\"]\s+else\s+(['\"])(?P<prod>[A-Za-z0-9_]+)\2\s*\}\}$", re.S)
# Jinja token openers -> (kind, closer). Tokens are lexed leftmost-first (jinja_tokens).
JINJA_OPENERS = {"{{": ("expr", "}}"), "{%": ("stmt", "%}"), "{#": ("comment", "#}")}
JINJA_OPENER_RE = re.compile(r"\{[{%#]")
JINJA_DELIMITERS = ("{{", "}}", "{%", "%}", "{#", "#}")
# A Jinja string literal inside a tag, as the Jinja lexer reads it (backslash escapes, may span lines).
JINJA_STRING_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", re.S)
JINJA_BRACKETS = {"(": ")", "[": "]", "{": "}"}
CI_IF_RE = re.compile(r"^[-+]?\s*if\s+target\.name\s*==\s*(['\"])ci\1\s*[-+]?$")
ENDIF_RE = re.compile(r"^[-+]?\s*endif\s*[-+]?$")
DBT_REF_RE = re.compile(r"^ref\(\s*(['\"])(?P<model>[A-Za-z0-9_]+)\1\s*\)$")
DBT_SOURCE_RE = re.compile(r"^source\(\s*(['\"])(?P<source>[A-Za-z0-9_]+)\1\s*,\s*(['\"])(?P<table>[A-Za-z0-9_]+)\3\s*\)$")
# Jinja expressions that render text but cannot introduce a relation: only the argument-less
# cross-database type macros. var(), env_var(), run_query(), adapter.* and every other call fail.
DBT_INERT_EXPRESSION_RE = re.compile(r"^dbt\.type_[a-z_]+\(\s*\)$")
# The on-run-end hooks the project has today (D-DBT-16): they write dbt run metadata from `results`
# into gold_shop.dbt_run_audit and read no governed table. Any other hook fails closed. The macro
# bodies they run are pinned below (DBT_REVIEWED_MACRO_BODIES, D-PII-6).
DBT_ALLOWED_PROJECT_HOOKS = {
    "on-run-end": [
        "{{ dbt_run_audit_schema(results) }}",
        "{{ dbt_run_audit_table(results) }}",
        "{{ dbt_run_audit_insert(results) }}",
        "{{ dbt_run_audit_purge(results) }}",
    ],
}
# Project macros that exist today (dbt/macros). Any other macro name fails, which also rejects
# overrides of ref/source, dbt.type_* dispatch implementations (default__/trino__/duckdb__type_*) and
# new builtins. Their bodies are checked by macro_body_errors (D-PII-6).
DBT_ALLOWED_MACROS = {
    "generate_schema_name", "dbt_run_audit_nodes", "dbt_run_audit_relation", "dbt_audit_literal",
    "dbt_run_audit_schema", "dbt_run_audit_table", "dbt_run_audit_insert",
    "dbt_run_audit_retention_days", "dbt_run_audit_purge",
}
# D-PII-6: the reviewed body of each allowed macro, as sha256 of macro_body_shape() (signature and
# body with Jinja comments dropped and whitespace collapsed). Any other body fails closed, so a hook
# that starts copying a governed table, or a generate_schema_name that stops using the custom schema
# verbatim, cannot pass. What the reviewed bodies do: generate_schema_name returns the custom schema
# verbatim (else target.schema); dbt_run_audit_nodes filters `results`; dbt_run_audit_relation builds
# the constant relation <target.database>.gold_shop.dbt_run_audit; dbt_audit_literal quotes a value;
# the three hook macros create that schema and table and insert one row of run metadata per node
# (env_var values only through dbt_audit_literal). None reads a table. Editing a body means reviewing
# it and updating its hash here (the checker change is reviewed with it); macro_body_errors still
# rejects the relation constructs below whatever the hash says.
DBT_REVIEWED_MACRO_BODIES = {
    "generate_schema_name": "b944ab210aeeb9e27fe1aa00871214eaabc082bfc91d7fb4626368c81454660f",
    "dbt_run_audit_nodes": "7829c8b7dbd64fb008231b16e9350473332ebc9b2e01156008f360a3038dd9a1",
    "dbt_run_audit_relation": "1338d63094a556f601e350a0b973eb3a106e99dfc4861f138973351529012950",
    "dbt_audit_literal": "a8a62698aa5df2927fed37294c992756e9a3d7d242ad3a97f8aebde499e347fa",
    "dbt_run_audit_schema": "0a7c38f7e2f296455928ff6b4a3aeee10db2bd4636600bb04376c27efcec3c66",
    "dbt_run_audit_table": "0fa663d73d87be73ac8996573b68aa54469120096ee0977d3853fbc82ddeb2d9",
    "dbt_run_audit_insert": "73c2493fe159b05194e0aac22a8beb6ca15f4044f6f809146c29a759c7fd5b89",
    "dbt_run_audit_retention_days": "593723a531bbd830107cda50dcb7b6613d185c2e579ba05ce0d1fa3121b72925",
    "dbt_run_audit_purge": "fa8c3e8cbb55d4c3383c69a58510ef516f0c3d554b1defc49b8dea0e60978c43",
}
# Construct allowlist for the allowed macro bodies (independent of the pin): the Jinja statements and
# calls those bodies use today. ref/source/var/run_query/statement/adapter.*/load_relation, a
# {% call %} block and every other call fail; api.Relation.create only with the reviewed arguments;
# env_var only as dbt_audit_literal(env_var(...)), so its value is emitted as a quoted SQL literal.
DBT_MACRO_BODY_STATEMENTS = {"set", "if", "elif", "else", "endif", "for", "endfor", "do"}
DBT_MACRO_BODY_CALLS = {
    "return", "api.Relation.create", "dbt_run_audit_nodes", "dbt_run_audit_relation", ".without_identifier",
    "dbt_audit_literal", "env_var", "nodes.append", "result.adapter_response.get", "run_started_at.strftime",
    ".replace", "join", "dbt_run_audit_retention_days",
}
DBT_AUDIT_RELATION_RE = re.compile(
    r"api\.Relation\.create\(\s*database\s*=\s*target\.database\s*,\s*schema\s*=\s*'gold_shop'\s*,\s*identifier\s*=\s*'dbt_run_audit'\s*\)"
)
# #18: the one delete allowed, only as the whole SQL of macro dbt_run_audit_purge. The groups are
# Jinja placeholders whose expressions (whitespace removed) must equal DBT_AUDIT_PURGE_EXPRESSIONS.
DBT_AUDIT_PURGE_RE = re.compile(
    r"\s*delete\s+from\s+(__jinja_\d+__)\s+where\s+run_started_at\s+<\s+cast\(\s*(__jinja_\d+__)\s+as\s+timestamp\(6\)\)"
    r"\s+-\s+interval\s+'\s*(__jinja_\d+__)\s*'\s+day\s*"
)
DBT_AUDIT_PURGE_EXPRESSIONS = (
    "dbt_run_audit_relation()",
    "dbt_audit_literal(run_started_at.strftime('%Y-%m-%d%H:%M:%S.%f'))",
    "dbt_run_audit_retention_days()",
)
# SQL text of a macro body (outside Jinja) may write only through these forms, and their target must
# be `{{ dbt_run_audit_relation() }}` (or `.without_identifier()` for the schema); it may not name a
# dotted relation or use a reading or other DDL/DML keyword.
DBT_MACRO_SQL_WRITE_RE = re.compile(r"\b(insert\s+into|create\s+(?:table|schema)(?:\s+if\s+not\s+exists)?)\s+(\S+)", re.I)
DBT_MACRO_SQL_FORBIDDEN_RE = re.compile(
    r"\b(select|from|join|using|with|update|merge|delete|drop|alter|truncate|grant|revoke|call|execute|copy|unload|table|view|into|create|insert)\b", re.I
)
DBT_AUDIT_TARGET_RE = re.compile(r"^dbt_run_audit_relation\(\)(?:\.without_identifier\(\))?$")
# A Jinja string literal in a macro body that holds a dotted identifier fragment (`'lake.'`,
# `'.customers'`, `'a.b'`) or a SQL keyword could assemble a relation or a statement with `~`.
DBT_MACRO_STRING_RELATION_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*\s*\.\s*(?:[A-Za-z_\"`]|$)|^\s*\.\s*[A-Za-z_\"`]|\b(?:select|from|join|into|insert|update|delete|merge|create|drop|alter|table|truncate)\b",
    re.I,
)
# Singular tests (D-PII-6): the only Jinja expressions are literal ref()/source()/dbt.type_*() and a
# `config()` with these keys and values, so store_failures, schema, alias, materialized, hooks,
# run_query and macros fail; the SQL must be one SELECT/WITH query (dbt wraps it in a subquery).
DBT_TEST_CONFIG_RE = re.compile(r"^config\((?P<args>[^()]*)\)$", re.S)
DBT_TEST_CONFIG_VALUES = {
    "enabled": re.compile(r"^(?:target\.name\s*[!=]=\s*(['\"])ci\1|[Tt]rue|[Ff]alse)$"),
    "severity": re.compile(r"^(['\"])(?:error|warn|ERROR|WARN)\1$"),
}
# Seeds (D-PII-6): the production value of `enabled` that keeps a seed out of production builds.
DBT_CI_ONLY_ENABLED_RE = re.compile(r"^\{\{\s*target\.name\s*==\s*(['\"])ci\1\s*\}\}$")
# dbt_project.yml: the top-level keys the project uses today (so analysis/snapshot/docs paths, vars,
# dispatch, query-comment, ... fail), and per resource tree the config keys (with or without `+`)
# that may appear; every other key in a tree must be a folder under that resource's paths.
DBT_ALLOWED_PROJECT_KEYS = {
    "name", "version", "config-version", "require-dbt-version", "profile", "model-paths", "seed-paths", "test-paths",
    "macro-paths", "clean-targets", "on-run-end", "flags", "models", "seeds", "data_tests",
}
DBT_ALLOWED_PROJECT_CONFIG = {
    "models": ({"materialized", "schema", "enabled"}, "model-paths", "models"),
    "seeds": ({"enabled", "schema", "column_types"}, "seed-paths", "seeds"),
    "data_tests": ({"severity"}, "test-paths", "tests"),
}
# Model-level `config:` keys in a properties file that change where or what a model writes.
DBT_FORBIDDEN_MODEL_CONFIG = {"alias", "schema", "database", "pre_hook", "post_hook", "pre-hook", "post-hook", "sql_header", "materialized"}
# D-PII-6 review: model properties are allowlisted. These keys describe, test, document or govern a
# model and do not change which relation it writes or what it reads (`constraints`/`contract` add
# DDL constraints to the same relation). `versions`/`latest_version` (versioned relations with their
# own config) and every other key fail closed; none is used today.
DBT_ALLOWED_MODEL_PROPERTY_KEYS = {
    "name", "description", "columns", "data_tests", "tests", "config", "meta", "docs", "tags",
    "access", "group", "contract", "constraints", "deprecation_date",
}
# Model-level `config:` keys allowed besides the forbidden ones failing above: metadata only. Anything
# else (catalog_name, properties/location, incremental settings, grants, ...) fails closed.
DBT_ALLOWED_MODEL_CONFIG = {"enabled", "tags", "meta", "docs", "persist_docs", "contract", "access", "group"}
# Top-level keys of a dbt property YAML file that the project uses today (D-PII-6 review); every
# other key (snapshots, seeds, unit_tests, semantic_models, metrics, ...) fails closed.
# `exposures` (#95) build nothing; exposure_errors() allowlists their keys and resolves depends_on.
DBT_ALLOWED_PROPERTY_FILE_KEYS = {"version", "models", "sources", "exposures"}
DBT_ALLOWED_EXPOSURE_KEYS = {"name", "label", "type", "owner", "description", "depends_on"}
DBT_EXPOSURE_DEPENDENCY_RE = re.compile(r"ref\('(?P<model>\w+)'\)|source\('(?P<source>\w+)', '(?P<table>\w+)'\)")
# clean-targets entries whose contents are dbt output, not project input (skipped by the YAML scan).
DBT_CLEAN_TARGET_DIRS = {"target", "logs"}
# Extensions dbt parses somewhere in a project (models, macros, tests, snapshots, analyses: .sql;
# Python models: .py; properties: .yml/.yaml; seeds: .csv; docs blocks: .md).
DBT_PARSED_SUFFIXES = {".sql", ".py", ".yml", ".yaml", ".csv", ".md"}
DBT_MODEL_DIR_SUFFIXES = {".sql", ".yml", ".yaml", ".md"}
# The Trino catalog that serves the Lakekeeper warehouse, and therefore every Flink Iceberg REST
# catalog and every dbt relation in this repo (dbt/profiles.yml `database: iceberg`).
ICEBERG_CATALOG = "iceberg"
# Every Flink file must create its Iceberg catalog with these values, so a second catalog pointing at
# another warehouse cannot be read as `iceberg.<db>.<table>`.
FLINK_ICEBERG_CATALOG_OPTIONS = {"type": "iceberg", "catalog-type": "rest", "warehouse": "lake"}


def blank_literals(sql: str) -> str:
    """Blank single-quoted literal contents so keywords inside strings are not scanned."""
    return re.sub(r"'(?:[^']|'')*'", lambda match: "'" + " " * (len(match.group(0)) - 2) + "'", sql)


def opaque_identifiers(sql: str) -> str:
    """Replace quoted identifier contents with `x`, keeping offsets, for depth and comma scans."""
    return re.sub(r"`[^`]*`|\"(?:[^\"]|\"\")*\"", lambda match: match.group(0)[0] + "x" * (len(match.group(0)) - 2) + match.group(0)[-1], sql)


def matching_paren(sql: str, open_index: int) -> int:
    depth = 0
    for index in range(open_index, len(sql)):
        if sql[index] == "(":
            depth += 1
        elif sql[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unbalanced parentheses")


def from_clause_comma(opaque: str, start: int) -> bool:
    """True when the FROM clause starting at `start` has a comma at its own bracket depth.

    The clause ends at a closing bracket of its depth, a clause keyword (WHERE, GROUP, ...) at its
    depth, or the end of the statement. Any comma at depth 0 inside it is a comma join, whatever
    precedes it (a name, a subquery, a window TVF, FOR SYSTEM_TIME AS OF ...).
    """
    depth = 0
    segment = opaque[start:]
    for token in re.finditer(r"\(|\)|,|;|\b[A-Za-z_][A-Za-z0-9_]*\b", segment):
        text = token.group(0)
        if text == "(":
            depth += 1
        elif text == ")":
            depth -= 1
            if depth < 0:
                return False
        elif text == ";":
            return False
        elif text == ",":
            if depth == 0:
                return True
        elif depth == 0 and not re.search(r"\.\s*$", segment[:token.start()]):
            word = text.upper()
            if word in FROM_CLAUSE_END:
                return False
            if word in FROM_CLAUSE_END_WITH_BY and re.match(r"\s+BY\b", segment[token.end():], re.I):
                return False
    return False


def relation_references(sql: str, reserved: set[str] = frozenset()) -> tuple[list[str], set[str]]:
    """Return (relation names read by FROM/JOIN, CTE names) from comment-free, literal-blanked SQL.

    Raises ValueError for any relation position it cannot resolve to a name, and for CTE forms it
    does not scope: WITH must open the query (once, so CTEs are query-wide); CTE names must be plain
    identifiers that do not equal a name in `reserved` (a table they would shadow). Comma joins fail
    wherever they appear; subqueries are not skipped (their own FROM/JOIN items are scanned).
    """
    opaque = opaque_identifiers(sql)
    ctes: set[str] = set()
    with_positions = [match for match in re.finditer(r"\bWITH\b", opaque, re.I) if not NON_CTE_WITH_RE.match(opaque, match.start())]
    if with_positions:
        if len(with_positions) > 1 or opaque[:with_positions[0].start()].strip(" \t\r\n(") != "":
            raise ValueError("WITH is supported only once, at the start of the query (nested or repeated CTEs are not scoped)")
        for match in re.finditer(
            rf"(?:\bWITH\s+(?:RECURSIVE\s+)?|,\s*)(?P<name>{SQL_IDENTIFIER}(?:\s*\.\s*{SQL_IDENTIFIER})*)\s*(?:\([^()]*\)\s*)?AS\s*\(", sql, re.I
        ):
            name = match.group("name")
            if not PLAIN_IDENTIFIER_RE.fullmatch(name):
                raise ValueError(f"CTE name {name} must be a plain unquoted identifier")
            if name.lower() in reserved:
                raise ValueError(f"CTE name {name} shadows a table of the same name")
            ctes.add(name.lower())
    names: list[str] = []
    stack: list[str] = []
    tvf_spans: list[tuple[int, int]] = []
    for token in re.finditer(r"\(|\)|\b(?:FROM|JOIN)\b", opaque, re.I):
        text = token.group(0)
        if text == "(":
            before = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*$", opaque[:token.start()])
            stack.append(before.group(1).upper() if before else "")
            continue
        if text == ")":
            if stack:
                stack.pop()
            continue
        if text.upper() == "FROM":
            if stack and stack[-1] in FROM_ARGUMENT_FUNCTIONS:
                continue
            if re.search(r"\bDISTINCT\s+$", opaque[:token.start()], re.I):
                continue  # IS [NOT] DISTINCT FROM
            if from_clause_comma(opaque, token.end()):
                raise ValueError("comma join in a FROM clause is not supported; use an explicit JOIN")
        rest_start = token.end() + len(sql[token.end():]) - len(sql[token.end():].lstrip())
        rest = sql[rest_start:]
        if rest.startswith("("):
            continue  # subquery: its own FROM/JOIN items are scanned
        tvf = re.match(r"TABLE\s*\(", rest, re.I)
        if tvf:
            # Flink window TVF: FROM TABLE(TUMBLE(TABLE t, DESCRIPTOR(ts), ...)).
            open_index = rest_start + tvf.end() - 1
            close_index = matching_paren(opaque, open_index)
            tvf_spans.append((rest_start, close_index))
            inner = sql[open_index:close_index + 1]
            found = [normalize_identifier(item.group(1)) for item in re.finditer(rf"\bTABLE\s+({SQL_IDENTIFIER}(?:\s*\.\s*{SQL_IDENTIFIER})*)", inner, re.I)]
            if not found:
                raise ValueError("cannot resolve the input of a FROM TABLE(...) function")
            names.extend(found)
            continue
        name_match = RELATION_NAME_RE.match(rest)
        if not name_match:
            raise ValueError(f"cannot parse the relation after {text.upper()}: {rest[:40]!r}")
        name = normalize_identifier(name_match.group(0))
        if name.upper() in UNSUPPORTED_RELATIONS or name.upper() == "TABLE":
            raise ValueError(f"unsupported relation form after {text.upper()}: {name.upper()}")
        names.append(name)
    # `TABLE t` is a query that reads t without FROM/JOIN (Trino and Calcite); it is accepted only
    # inside the window form FROM TABLE(TUMBLE(TABLE t, ...)).
    for match in re.finditer(r"\bTABLE\b", opaque, re.I):
        if not any(start <= match.start() <= end for start, end in tvf_spans):
            raise ValueError("TABLE outside FROM TABLE(<window function>(TABLE t, ...)) reads a relation without FROM/JOIN; not supported")
    return names, ctes


def lineage_nodes(policy: dict) -> tuple[set[str], dict[str, str], dict[str, str]]:
    """Return (all node ids, kafka topic name -> id, flink job name -> id) from the registry."""
    ids = {table["id"] for table in policy["tables"] if isinstance(table, dict) and isinstance(table.get("id"), str)}
    topics, jobs = {}, {}
    for transport in policy.get("transport_sources") or []:
        if not isinstance(transport, dict) or not isinstance(transport.get("id"), str):
            continue
        ids.add(transport["id"])
        if transport.get("kind") == "kafka_topic" and isinstance(transport.get("name"), str):
            topics[transport["name"]] = transport["id"]
        elif transport.get("kind") == "flink_job" and isinstance(transport.get("name"), str):
            jobs[transport["name"]] = transport["id"]
    return ids, topics, jobs


def flink_file_edges(path: Path, relative: str, ids: set[str], topics: dict[str, str]) -> tuple[set[str], set[str], list[str]]:
    """Return (job inputs, INSERT targets, errors) for one Flink SQL job file.

    Connector tables (`'connector' = 'kafka'`) resolve to the kafka_topic transport named by their
    `'topic'`; `<catalog>.<database>.<table>` with the one Iceberg catalog created in the file resolves
    to `iceberg.<database>.<table>`. Fails closed on: SQL hints (`/*+ ... */`, which can override a
    table's options such as its topic), statement kinds other than SET/RESET/CREATE CATALOG|DATABASE|
    TABLE/INSERT (views, functions, USE, statement sets), CTAS, LIKE, a second catalog or one whose
    options differ from FLINK_ICEBERG_CATALOG_OPTIONS, table names defined twice (also when they differ
    only in case or one is TEMPORARY), and any relation form relation_references rejects.
    """
    errors: list[str] = []
    try:
        raw = path.read_text(encoding="utf-8")
        sql = strip_sql_comments(raw, path)
    except (OSError, UnicodeError, ValueError) as exc:
        return set(), set(), [f"{relative}: cannot read Flink SQL: {exc}"]
    if "/*+" in raw:
        errors.append(f"{relative}: SQL hints (/*+ ... */) can override table options such as 'topic'; not supported for lineage")
    if re.search(r"properties\.bootstrap\.servers", raw, re.I):
        errors.append(f"{relative}: sets properties.bootstrap.servers; Kafka client options must come from __KAFKA_CLIENT_OPTIONS__ (the platform Kafka)")
    statements = [item for item in split_sql_statements(sql) if item.strip()]
    catalogs: set[str] = set()
    defined: dict[str, str] = {}
    connector_tables: dict[str, str] = {}
    inserts: list[tuple[str, str]] = []

    def define(name: str) -> bool:
        key = name.lower()
        if key in defined:
            errors.append(f"{relative}: table {name} is defined twice (as {defined[key]} and {name}); redefinitions and case variants are not supported")
            return False
        defined[key] = name
        return True

    for statement in statements:
        head = " ".join(statement.split())[:60]
        if not FLINK_STATEMENT_RE.match(statement):
            errors.append(f"{relative}: unsupported Flink SQL statement for lineage derivation: {head!r}")
            continue
        catalog = CREATE_CATALOG_RE.match(statement)
        if catalog:
            name = normalize_identifier(catalog.group("name"))
            options = {key.lower(): value for key, value in WITH_OPTION_RE.findall(catalog.group("options"))}
            mismatched = sorted(key for key, value in FLINK_ICEBERG_CATALOG_OPTIONS.items() if options.get(key) != value)
            if mismatched:
                errors.append(f"{relative}: catalog {name} options {mismatched} differ from the Lakekeeper Iceberg catalog {FLINK_ICEBERG_CATALOG_OPTIONS}")
            elif catalogs:
                errors.append(f"{relative}: a second catalog {name} is not supported for lineage")
            else:
                catalogs.add(name.lower())
            continue
        if re.match(r"^\s*CREATE\s+CATALOG\b", statement, re.I):
            errors.append(f"{relative}: cannot parse CREATE CATALOG statement: {head!r}")
            continue
        table = CREATE_TABLE_RE.match(statement)
        if table:
            raw_name = normalize_identifier(table.group("name"))
            name = raw_name.lower()
            body = table.group("body").lstrip()
            if not body.startswith("("):
                errors.append(f"{relative}: CREATE TABLE {raw_name} without a column list is not supported for lineage")
                continue
            suffix = blank_literals(body[table_body(body, 0)[1] + 1:])
            if re.search(r"\bLIKE\b", suffix, re.I):
                errors.append(f"{relative}: CREATE TABLE {raw_name} ... LIKE is not supported for lineage")
                continue
            if re.search(r"\bAS\b", suffix, re.I):
                errors.append(f"{relative}: CREATE TABLE {raw_name} ... AS (CTAS) writes data; not supported for lineage")
                continue
            if not define(raw_name):
                continue
            options = {key.lower(): value for key, value in WITH_OPTION_RE.findall(body[table_body(body, 0)[1] + 1:])}
            if len(name.split(".")) == 3:
                if table.group("temporary") or name.split(".")[0] not in catalogs:
                    errors.append(f"{relative}: table {raw_name} must be a permanent table in the Iceberg catalog created in this file")
                continue
            connector = options.get("connector")
            if len(name.split(".")) != 1 or connector not in FLINK_KAFKA_CONNECTORS:
                errors.append(f"{relative}: table {raw_name} must be a Kafka connector table or <iceberg catalog>.<db>.<table> (connector {connector!r})")
                continue
            topic = options.get("topic")
            if "topic-pattern" in options or not topic or ";" in topic:
                errors.append(f"{relative}: connector table {raw_name} must name exactly one 'topic'")
                continue
            connector_tables[name] = topic
            continue
        if re.match(r"^\s*CREATE\b", statement, re.I) and re.search(r"\bTABLE\b", statement, re.I):
            errors.append(f"{relative}: cannot parse CREATE TABLE statement: {head!r}")
            continue
        insert = INSERT_RE.match(statement)
        if insert:
            inserts.append((normalize_identifier(insert.group("target")).lower(), insert.group("query")))
        elif re.match(r"^\s*INSERT\b", statement, re.I):
            errors.append(f"{relative}: cannot parse INSERT statement: {head!r}")

    def resolve(name: str, ctes: set[str]) -> str | None:
        if name in ctes:
            return None
        parts = name.split(".")
        if len(parts) == 3 and parts[0] in catalogs:
            node = f"{ICEBERG_CATALOG}.{parts[1]}.{parts[2]}"
        elif len(parts) == 1 and name in connector_tables:
            topic = connector_tables[name]
            if topic not in topics:
                errors.append(f"{relative}: table {name} reads Kafka topic {topic!r}, which is not a declared kafka_topic transport")
                return None
            node = topics[topic]
        else:
            errors.append(f"{relative}: relation {name} is not a connector table or Iceberg catalog table created in this file")
            return None
        if node not in ids:
            errors.append(f"{relative}: relation {name} resolves to {node}, which is not a lineage node")
            return None
        return node

    inputs: set[str] = set()
    targets: set[str] = set()
    if not inserts and not errors:
        errors.append(f"{relative}: no INSERT statement; the job's lineage cannot be derived")
    for target, query in inserts:
        try:
            names, ctes = relation_references(blank_literals(query), set(connector_tables))
        except ValueError as exc:
            errors.append(f"{relative}: INSERT INTO {target}: {exc}")
            continue
        if not names:
            errors.append(f"{relative}: INSERT INTO {target} reads no relation; its lineage cannot be derived")
        for name in names:
            node = resolve(name.lower(), ctes)
            if node:
                inputs.add(node)
        node = resolve(target, set())
        if node:
            targets.add(node)
    return inputs, targets, errors


def production_value(value, what: str) -> tuple[str | None, str | None]:
    """Resolve a dbt property to its production value: a literal, or the else-branch of a CI switch."""
    if not isinstance(value, str) or not value:
        return None, f"{what} is not a non-empty string"
    if not any(delimiter in value for delimiter in JINJA_DELIMITERS):
        return value, None
    match = CI_VALUE_RE.match(value.strip())
    if not match or any(delimiter in match.group("ci") for delimiter in JINJA_DELIMITERS):
        return None, f"{what} {value!r} is not a literal or a `<ci> if target.name == 'ci' else '<literal>'` switch"
    return match.group("prod"), None


def exposure_errors(exposures, models: set[str], sources: set[tuple[str, str]], rel: str) -> list[str]:
    """#95: every exposure depends_on entry is a literal ref()/source() of a model or source that exists."""
    if not isinstance(exposures, list):
        return [f"{rel}: exposures is not a list"]
    errors: list[str] = []
    for exposure in exposures:
        if not isinstance(exposure, dict) or not exposure.get("name"):
            errors.append(f"{rel}: every exposure must be a mapping with a name")
            continue
        where = f"{rel}: exposure {exposure['name']}"
        for key in sorted(set(exposure) - DBT_ALLOWED_EXPOSURE_KEYS, key=str):
            errors.append(f"{where} property {key} is not reviewed")
        # Leaf values only: str() of a nested mapping itself ends in "}}".
        leaves = [leaf for value in exposure.values() for leaf in (value.values() if isinstance(value, dict) else [value])]
        if any(delimiter in str(leaf) for leaf in leaves for delimiter in JINJA_DELIMITERS):
            errors.append(f"{where} contains Jinja, which is not reviewed")
        depends_on = exposure.get("depends_on")
        if not isinstance(depends_on, list) or not depends_on:
            errors.append(f"{where} depends_on must be a non-empty list")
            continue
        for entry in depends_on:
            match = DBT_EXPOSURE_DEPENDENCY_RE.fullmatch(entry) if isinstance(entry, str) else None
            if not match:
                errors.append(f"{where} depends_on {entry!r} is not a literal ref('model') or source('name', 'table')")
            elif match["model"] and match["model"] not in models:
                errors.append(f"{where} depends_on {entry} does not resolve to a model")
            elif match["source"] and (match["source"], match["table"]) not in sources:
                errors.append(f"{where} depends_on {entry} does not resolve to a source table")
    return errors


def dbt_surface_errors(root: Path, properties: str) -> list[str]:
    """Fail closed on dbt surfaces outside the parsed model SQL: Python models, snapshot and analysis
    files, YAML snapshots and other unreviewed property-file keys anywhere in the project, hooks,
    packages, unreviewed project keys, macro bodies and singular tests."""
    errors: list[str] = []
    models_dir = (root / properties).parent
    project_dir = models_dir.parent
    for python_model in sorted(models_dir.rglob("*.py")):
        errors.append(f"{python_model.relative_to(root).as_posix()}: dbt Python models are not parsed for lineage")
    # D-PII-6 re-review: dbt matches file extensions case-insensitively (find_matching uses
    # re.IGNORECASE), while every discovery in this gate uses lowercase globs, so `leak.SQL` or
    # `snap.YML` would be built or parsed by dbt and skipped here. Any file under the project whose
    # extension case-folds to one dbt parses but is not lowercase fails closed (none exists today);
    # dbt output directories are skipped. Model paths may hold only .sql models, .yml/.yaml properties
    # and .md docs (a `{% docs %}` block writes nothing); .py fails above, anything else fails here.
    output_dirs = [project_dir / name for name in DBT_CLEAN_TARGET_DIRS]
    for path in sorted(project_dir.rglob("*")):
        if not path.is_file() or any(base in path.parents for base in output_dirs):
            continue
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() in DBT_PARSED_SUFFIXES and path.suffix != path.suffix.lower():
            errors.append(f"{rel}: extension {path.suffix!r} is not lowercase; dbt matches extensions case-insensitively, so this file would be parsed but is not checked")
        elif models_dir in path.parents and path.suffix not in DBT_MODEL_DIR_SUFFIXES and path.suffix.lower() != ".py":
            errors.append(f"{rel}: unexpected file under the model paths (only .sql, .yml, .yaml and .md are reviewed)")
    try:
        project = yaml.safe_load((project_dir / "dbt_project.yml").read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        return errors + [f"cannot read dbt_project.yml: {exc}"]
    defined: list[str] = []
    for macro_dir in project.get("macro-paths") or ["macros"]:
        for macro_file in sorted((project_dir / str(macro_dir)).rglob("*")):
            if not macro_file.is_file():
                continue
            rel = macro_file.relative_to(root).as_posix()
            if macro_file.suffix != ".sql":
                errors.append(f"{rel}: unexpected file under the macro paths")
                continue
            errors.extend(macro_file_errors(macro_file.read_text(encoding="utf-8", errors="replace"), rel, defined))
    # dbt_model_schema and the seed schema rule rely on the reviewed generate_schema_name (dbt's
    # builtin prefixes target.schema); a duplicate definition is ambiguous.
    for name in sorted(set(defined)):
        if defined.count(name) > 1:
            errors.append(f"{project_dir.relative_to(root).as_posix()}: macro {name} is defined {defined.count(name)} times under the macro paths")
    if "generate_schema_name" not in defined:
        errors.append(f"{project_dir.relative_to(root).as_posix()}: no reviewed generate_schema_name macro; dbt's builtin prefixes target.schema, so model and seed schemas are not determinable")
    for test_dir in project.get("test-paths") or ["tests"]:
        for test_file in sorted((project_dir / str(test_dir)).rglob("*")):
            if not test_file.is_file():
                continue
            rel = test_file.relative_to(root).as_posix()
            text = test_file.read_text(encoding="utf-8", errors="replace")
            # Singular tests are SELECTs run for failures. Jinja blocks here ({% test %}, {% macro %},
            # {% materialization %} in tests/generic, ...) are loaded by dbt like macros, and
            # store_failures writes a table: none exists today, so each fails closed.
            if test_file.suffix != ".sql" or "generic" in test_file.relative_to(project_dir / str(test_dir)).parts:
                errors.append(f"{rel}: only singular .sql tests outside tests/generic are allowed under the test paths")
            elif re.search(r"store_failures", text, re.I):
                errors.append(f"{rel}: store_failures in a test writes a table; not parsed for lineage")
            else:
                errors.extend(singular_test_errors(text, rel, test_file))
    # Property files (D-PII-6): dbt parses property YAML in every resource path (model, seed, test,
    # analysis, macro, snapshot paths) and dbt-core >= 1.9 builds `snapshots:` entries from any of
    # them. The seed, test, macro, snapshot and analysis paths already reject YAML files; here every
    # other YAML file under the project directory (except dbt_project.yml and profiles.yml, and the
    # clean-target directories) must hold only the top-level keys used today. `seeds` would move seed
    # config out of dbt_project.yml; `snapshots` builds tables; `unit_tests`,
    # `semantic_models`, `metrics`, `saved_queries`, `groups`, `analyses` and `macros` are not used
    # and fail closed too. store_failures writes a table.
    model_paths = project.get("model-paths") or ["models"]
    if not isinstance(model_paths, list) or [str(path).strip("/") for path in model_paths] != [models_dir.relative_to(project_dir).as_posix()]:
        errors.append(f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml: model-paths {model_paths!r} must be exactly the one parsed model directory")
    skipped = {project_dir / "dbt_project.yml", project_dir / "profiles.yml"}
    clean = [project_dir / str(path) for path in project.get("clean-targets") or [] if str(path) in DBT_CLEAN_TARGET_DIRS]
    # #95: what an exposure may depend on; resolved after every property file has been read.
    models = {path.stem for path in models_dir.rglob("*.sql")}
    sources: set[tuple[str, str]] = set()
    exposures: list[tuple[str, object]] = []
    for properties_file in sorted([*project_dir.rglob("*.yml"), *project_dir.rglob("*.yaml")]):
        if properties_file in skipped or any(base in properties_file.parents for base in clean):
            continue
        rel = properties_file.relative_to(root).as_posix()
        text = properties_file.read_text(encoding="utf-8", errors="replace")
        if re.search(r"store_failures", text, re.I):
            errors.append(f"{rel}: store_failures writes test failures to a table; not parsed for lineage")
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            errors.append(f"{rel}: cannot load dbt property file")
            continue
        if data is None:
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: dbt property file is not a mapping")
            continue
        for source in data.get("sources") or []:
            if isinstance(source, dict):
                sources.update((str(source.get("name")), str(table.get("name")))
                               for table in source.get("tables") or [] if isinstance(table, dict))
        if "exposures" in data:
            exposures.append((rel, data["exposures"]))
        if "seeds" in data:
            errors.append(f"{rel}: seed properties can change a seed's schema, alias or enabled state; not parsed for lineage")
        for key in sorted(set(data) - DBT_ALLOWED_PROPERTY_FILE_KEYS - {"seeds"}, key=str):
            errors.append(f"{rel}: top-level property key {key} is not reviewed (snapshots build tables; unit_tests, metrics, ... are not parsed for lineage)")
    for rel, declared in exposures:
        errors.extend(exposure_errors(declared, models, sources, rel))
    if re.search(r"store_failures", (project_dir / "dbt_project.yml").read_text(encoding="utf-8", errors="replace"), re.I):
        errors.append(f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml: store_failures writes test failures to a table; not parsed for lineage")
    for package_file in ("packages.yml", "dependencies.yml", "package-lock.yml", "dbt_packages"):
        if (project_dir / package_file).exists():
            errors.append(f"{(project_dir / package_file).relative_to(root).as_posix()}: dbt packages are not parsed for lineage")
    if "dispatch" in project:
        errors.append(f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml: dispatch config can override builtin macros; not parsed for lineage")
    project_rel = f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml"
    for key in sorted(set(project) - DBT_ALLOWED_PROJECT_KEYS):
        errors.append(f"{project_rel}: top-level key {key} is not a reviewed project key")
    for tree, (allowed, paths_key, default_path) in DBT_ALLOWED_PROJECT_CONFIG.items():
        config = project.get(tree)
        if config is None:
            continue
        if not isinstance(config, dict) or set(config) - {project.get("name")}:
            errors.append(f"{project_rel}: {tree} must hold only the project's own config (packages are not parsed)")
            continue
        bases = [project_dir / str(path) for path in project.get(paths_key) or [default_path]]
        errors.extend(project_config_errors(config.get(project.get("name")) or {}, allowed, bases, f"{project_rel}: {tree}.{project.get('name')}"))
    for properties_file in sorted([*models_dir.rglob("*.yml"), *models_dir.rglob("*.yaml")]):
        try:
            data = yaml.safe_load(properties_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError):
            continue  # dbt_edges reports unreadable properties
        for model in (data.get("models") if isinstance(data, dict) else None) or []:
            rel = properties_file.relative_to(root).as_posix()
            if not isinstance(model, dict):
                errors.append(f"{rel}: a model entry is not a mapping")
                continue
            # D-PII-6 review: `versions`/`latest_version` build other relations (`<model>_v<N>`, with
            # their own per-version config, alias and schema) that the edge derivation does not model,
            # and any other unreviewed key fails closed.
            for key in sorted(set(model) - DBT_ALLOWED_MODEL_PROPERTY_KEYS, key=str):
                errors.append(f"{rel}: model {model.get('name')} property {key} is not reviewed (versions/latest_version build other relations); not parsed for lineage")
            config = model.get("config")
            if isinstance(config, dict) and set(config) & DBT_FORBIDDEN_MODEL_CONFIG:
                errors.append(f"{rel}: model {model.get('name')} config {sorted(set(config) & DBT_FORBIDDEN_MODEL_CONFIG)} changes what it writes; not parsed for lineage")
            elif isinstance(config, dict) and set(config) - DBT_ALLOWED_MODEL_CONFIG:
                errors.append(f"{rel}: model {model.get('name')} config {sorted(set(config) - DBT_ALLOWED_MODEL_CONFIG, key=str)} is not reviewed and may change what it writes; not parsed for lineage")
            elif config is not None and not isinstance(config, dict):
                errors.append(f"{rel}: model {model.get('name')} config is not a mapping")
    for path_key, default, what in (("snapshot-paths", "snapshots", "snapshots"), ("analysis-paths", "analyses", "analyses")):
        for extra_dir in project.get(path_key) or [default]:
            directory = project_dir / str(extra_dir)
            if directory.is_dir() and any(item.is_file() for item in directory.rglob("*")):
                errors.append(f"{directory.relative_to(root).as_posix()}: dbt {what} are not parsed for lineage")
    for key in ("on-run-start", "on-run-end", "on_run_start", "on_run_end"):
        if key in project:
            hooks = project[key] if isinstance(project[key], list) else [project[key]]
            if hooks != DBT_ALLOWED_PROJECT_HOOKS.get(key):
                errors.append(f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml: {key} hooks {hooks} differ from the reviewed audit hooks; hooks are not parsed for lineage")
    project_text = (project_dir / "dbt_project.yml").read_text(encoding="utf-8")
    without_run_hooks = re.sub(r"(?m)^on-run-end:\n(?:\s+-.*\n)*", "", project_text)
    if re.search(r"pre[-_]hook|post[-_]hook", without_run_hooks):
        errors.append(f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml: pre-/post-hooks are not parsed for lineage")
    for candidate in sorted([*models_dir.rglob("*.yml"), *models_dir.rglob("*.yaml"), *models_dir.rglob("*.sql")]):
        text = candidate.read_text(encoding="utf-8")
        if re.search(r"pre[-_]hook|post[-_]hook|on[-_]run[-_](?:start|end)", text):
            errors.append(f"{candidate.relative_to(root).as_posix()}: dbt hooks are not parsed for lineage")
    return errors


def project_config_errors(config: dict, allowed: set[str], bases: list[Path], where: str) -> list[str]:
    """Every key of a dbt_project.yml resource tree is an allowed config key (with or without `+`)
    or a folder that exists under the resource paths; recurse into folders."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return [f"{where} is not a mapping"]
    for key, value in config.items():
        name = str(key)
        if name.lstrip("+") in allowed:
            continue
        folders = [base / name for base in bases if (base / name).is_dir()]
        if name.startswith("+") or not folders or not isinstance(value, dict):
            errors.append(f"{where}: {name} is not a reviewed project config key or a model folder ({sorted(allowed)})")
            continue
        errors.extend(project_config_errors(value, allowed, folders, f"{where}.{name}"))
    return errors


def singular_test_errors(text: str, rel: str, path: Path) -> list[str]:
    """D-PII-6: a singular test may only read. Its Jinja is lexed by jinja_tokens; every statement
    fails, and the only expressions are literal ref()/source()/dbt.type_*() and `config()` with the
    keys in DBT_TEST_CONFIG_VALUES (so store_failures, schema, alias, materialized, hooks, run_query,
    var and macros fail). The SQL must be one SELECT or WITH query: dbt wraps it in a subquery, so a
    write can only come from Jinja or store_failures, both rejected."""
    tokens, errors = jinja_tokens(text, rel)
    if errors:
        return errors
    output: list[str] = []
    position = 0
    for kind, inner, start, end in tokens:
        output.append(text[position:start])
        position = end
        body = inner.strip().strip("-+").strip()
        if kind == "comment":
            output.append(" ")
        elif kind == "stmt":
            errors.append(f"{rel}: Jinja statement {{% {(body.split() or [''])[0]} %}} in a test is not parsed for lineage")
        elif DBT_REF_RE.match(body) or DBT_SOURCE_RE.match(body):
            output.append(" __dbt_relation__ ")
        elif DBT_INERT_EXPRESSION_RE.match(body):
            output.append(" varchar ")
        elif (config := DBT_TEST_CONFIG_RE.match(body)):
            for argument in config.group("args").split(","):
                key, _, value = argument.partition("=")
                pattern = DBT_TEST_CONFIG_VALUES.get(key.strip())
                if not _ or pattern is None or not pattern.match(value.strip()):
                    errors.append(f"{rel}: test config {argument.strip()!r} is not reviewed (only {sorted(DBT_TEST_CONFIG_VALUES)} with literal values; store_failures, schema, alias, materialized and hooks write or move tables)")
        else:
            errors.append(f"{rel}: unsupported Jinja expression {{{{ {body} }}}} in a test (only literal ref()/source()/dbt.type_*() and a reviewed config() are parsed)")
    output.append(text[position:])
    try:
        sql = blank_literals(strip_sql_comments("".join(output), path)).strip()
    except ValueError as exc:
        return errors + [f"{rel}: {exc}"]
    if not re.match(r"(?is)^\(*\s*(?:select|with)\b", sql) or ";" in sql.rstrip().rstrip(";"):
        errors.append(f"{rel}: a singular test must be one SELECT or WITH query (no other statement); not parsed for lineage")
    # dbt runs the test as a subquery, so a write cannot execute; still reject a DML/DDL word anywhere
    # (`with x as (select 1) insert into ...`) so the shape check is not the only guard.
    write = re.search(r"\b(insert|update|delete|merge|create|drop|alter|truncate|grant|revoke|call|execute|copy|unload)\b", opaque_identifiers(sql), re.I)
    if write:
        errors.append(f"{rel}: a singular test may only read; {write.group(0)!r} is not parsed for lineage")
    return errors


def dbt_seed_nodes(root: Path, project_dir: Path, project: dict, ids: set[str]) -> tuple[dict[str, str], list[str]]:
    """D-PII-6: return ({seed name: lineage node} for seeds that build in production, errors).

    Seeds are the `.csv` files under `seed-paths` (default `seeds`); any other file there fails (a YAML
    file there is a properties file, which dbt_surface_errors also rejects under the model paths). Each
    seed's `enabled` and `schema` are resolved from `seeds.<project>` in dbt_project.yml, most specific
    folder wins (`x` and `+x` on one level fail as ambiguous); alias, database and every other key
    already fail in project_config_errors. A seed whose production `enabled` is `false` or exactly
    `{{ target.name == 'ci' }}` is a CI fixture and builds nothing in production. Every other seed
    builds `iceberg.<schema>.<seed>` (generate_schema_name is pinned to use the schema verbatim): the
    schema must be a literal (or the else-branch of a CI switch), the node must be registered, and
    derived_edge_errors requires it to be a `root`. Otherwise the seed fails closed.
    """
    errors: list[str] = []
    nodes: dict[str, str] = {}
    project_rel = f"{project_dir.relative_to(root).as_posix()}/dbt_project.yml"
    seed_paths = project.get("seed-paths") or ["seeds"]
    if not isinstance(seed_paths, list) or not all(isinstance(path, str) and path for path in seed_paths):
        return nodes, [f"{project_rel}: seed-paths is not a list of paths"]
    tree = project.get("seeds") or {}
    tree = tree.get(project.get("name")) if isinstance(tree, dict) else None
    for seed_dir in seed_paths:
        base = project_dir / seed_dir
        for seed_file in sorted(base.rglob("*")):
            if not seed_file.is_file():
                continue
            rel = seed_file.relative_to(root).as_posix()
            if seed_file.suffix.lower() != ".csv":
                errors.append(f"{rel}: unexpected file under the seed paths (seed properties are not parsed for lineage)")
                continue
            name = seed_file.stem
            levels = [tree]
            # dbt matches the config tree along the fqn [project, *folders, seed name], deepest wins,
            # so a key equal to the seed's name under its folder applies to it too (D-PII-6 review).
            for part in [*seed_file.relative_to(base).parent.parts, name]:
                levels.append(levels[-1].get(part) if isinstance(levels[-1], dict) else None)
            resolved: dict[str, object] = {}
            for level in levels:
                if not isinstance(level, dict):
                    continue
                for key in ("enabled", "schema"):
                    if key in level and f"+{key}" in level:
                        errors.append(f"{rel}: dbt_project.yml sets both {key} and +{key} for seed {name}'s folder; not determinable")
                    if key in level or f"+{key}" in level:
                        resolved[key] = level.get(f"+{key}", level.get(key))
            enabled = resolved.get("enabled", True)
            if enabled is False or (isinstance(enabled, str) and DBT_CI_ONLY_ENABLED_RE.match(enabled.strip())):
                continue  # CI fixture: not built by the production target
            if enabled is not True:
                errors.append(f"{rel}: seed {name} enabled {enabled!r} is not true, false or `{{{{ target.name == 'ci' }}}}`; not determinable")
                continue
            schema, problem = production_value(resolved.get("schema"), f"seed {name} schema")
            if problem:
                errors.append(f"{rel}: {problem}; a seed built in production needs a literal schema")
                continue
            node = f"{ICEBERG_CATALOG}.{schema}.{name}"
            if name in nodes:
                errors.append(f"{rel}: seed {name} is defined twice under the seed paths")
            elif node not in ids:
                errors.append(f"{rel}: seed {name} builds {node} in production, which is not a lineage node; register it as a root with a classification")
            nodes[name] = node
    return nodes, errors


def jinja_tokens(text: str, rel: str) -> tuple[list[tuple[str, str, int, int]], list[str]]:
    """Lex Jinja tags the way the Jinja lexer does; return ([(kind, inner, start, end)], errors).

    The next `{{`, `{%` or `{#` (leftmost) opens a token. A comment ends at the first `#}`. An
    expression or statement ends at the first `}}` / `%}` outside a quoted string and outside
    brackets, so a `'%}'` default argument cannot end a `{% macro %}` tag early and desynchronise the
    block structure (D-PII-5). Fails closed on any Jinja delimiter inside a quoted string or anywhere
    else within a tag (Jinja reads it as part of the tag, a reviewer may not), on unbalanced
    brackets, and on an unterminated string or tag; lexing stops at the first structural error.
    """
    tokens: list[tuple[str, str, int, int]] = []
    errors: list[str] = []
    position = 0
    while True:
        opener = JINJA_OPENER_RE.search(text, position)
        if not opener:
            return tokens, errors
        kind, closer = JINJA_OPENERS[opener.group(0)]
        index, stack, end = opener.end(), [], -1
        if kind == "comment":
            end = text.find(closer, index)
        while kind != "comment" and index < len(text):
            if not stack and text.startswith(closer, index):
                end = index
                break
            char = text[index]
            if char in "'\"":
                literal = JINJA_STRING_RE.match(text, index)
                if not literal:
                    break  # unterminated string: reported as an unterminated tag below
                if any(delimiter in literal.group(0) for delimiter in JINJA_DELIMITERS):
                    errors.append(f"{rel}: Jinja delimiter inside the quoted string {literal.group(0)[:40]!r} in {text[opener.start():literal.end()][:60]!r}; not parsed")
                index = literal.end()
                continue
            if any(text.startswith(delimiter, index) for delimiter in JINJA_DELIMITERS):
                errors.append(f"{rel}: Jinja delimiter inside the tag {text[opener.start():index + 2][:60]!r}; not parsed")
            if char in JINJA_BRACKETS:
                stack.append(JINJA_BRACKETS[char])
            elif char in ")]}":
                if not stack or stack.pop() != char:
                    errors.append(f"{rel}: unbalanced {char!r} in Jinja tag {text[opener.start():index + 1][:60]!r}; not parsed")
                    return tokens, errors
            index += 1
        if end < 0:
            errors.append(f"{rel}: unterminated Jinja tag {text[opener.start():opener.start() + 40]!r}; not parsed")
            return tokens, errors
        tokens.append((kind, text[opener.end():end], opener.start(), end + len(closer)))
        position = end + len(closer)


def macro_file_errors(text: str, rel: str, defined: list[str] | None = None) -> list[str]:
    """A macro-path file may hold only `{% macro <allowed name> %} ... {% endmacro %}` blocks and comments.

    Every other top-level Jinja tag or expression fails, so a `{% materialization %}`, `{% test %}`,
    `{% snapshot %}`, `{% call %}`, `{% set %}`, `{% docs %}` block or a top-level `{{ ... }}` cannot
    change how models are built. Tags are lexed by jinja_tokens (quote- and bracket-aware), so a
    string argument holding `%}` or `{#` cannot hide a block between two macros; `{% raw %}` fails.
    Each allowed macro's body is checked by macro_body_errors (D-PII-6); the names defined are
    appended to `defined`.
    """
    tokens, errors = jinja_tokens(text, rel)
    in_macro = False
    current: tuple[str, str, int] | None = None
    body_tokens: list[tuple[str, str, int, int]] = []
    for token in tokens:
        kind, inner, start, end = token
        if kind == "comment":
            if in_macro:
                body_tokens.append(token)
            continue
        if kind == "expr":
            if not in_macro:
                errors.append(f"{rel}: top-level Jinja expression outside a macro")
            else:
                body_tokens.append(token)
            continue
        words = inner.strip().strip("-+").split()
        keyword = words[0] if words else ""
        if keyword in ("raw", "endraw"):
            errors.append(f"{rel}: {{% {keyword} %}} hides Jinja tags from this scan; not parsed")
            continue
        if not in_macro:
            if keyword == "macro" and len(words) > 1:
                name = re.match(r"[A-Za-z0-9_.]+", words[1])
                name = name.group(0) if name else words[1]
                if name not in DBT_ALLOWED_MACROS:
                    errors.append(f"{rel}: macro {name} is not in the reviewed macro list (it could override ref/source/dbt.type_* or hide a relation)")
                in_macro = True
                current, body_tokens = (name, inner, end), []
                if defined is not None:
                    defined.append(name)
            else:
                errors.append(f"{rel}: top-level Jinja block {{% {keyword} %}} is not a reviewed macro (materialization, test, snapshot, call, set, docs, ... are not parsed)")
        elif keyword == "endmacro":
            in_macro = False
            if current and current[0] in DBT_ALLOWED_MACROS:
                errors.extend(macro_body_errors(text, current[0], current[1], current[2], start, body_tokens, rel))
            current = None
        elif keyword == "macro":
            errors.append(f"{rel}: nested macro definition")
        else:
            body_tokens.append(token)
    if in_macro:
        errors.append(f"{rel}: unterminated macro")
    return errors


def macro_body_shape(text: str, signature: str, body_start: int, body_end: int, tokens: list[tuple[str, str, int, int]]) -> str:
    """Normalise one macro for the D-PII-6 pin: its signature and body with Jinja comments dropped
    and runs of whitespace collapsed (in SQL text and inside tags); tags keep their delimiters."""
    parts = ["macro " + " ".join(signature.strip().strip("-+").split()[1:])]
    position = body_start
    for kind, inner, start, end in tokens:
        parts.append(" ".join(text[position:start].split()))
        if kind != "comment":
            parts.append(text[start:start + 2] + " ".join(inner.split()) + text[end - 2:end])
        position = end
    parts.append(" ".join(text[position:body_end].split()))
    return "\n".join(part for part in parts if part)


def macro_body_errors(text: str, name: str, signature: str, body_start: int, body_end: int,
                      tokens: list[tuple[str, str, int, int]], rel: str) -> list[str]:
    """D-PII-6: an allowed macro's body must be its reviewed body, and must use only reviewed constructs.

    1. Pin: sha256 of macro_body_shape() must equal DBT_REVIEWED_MACRO_BODIES[name].
    2. Constructs (checked even when the pin matches, so a reviewed pin update cannot add them): Jinja
       statements other than set/if/for/do (a `{% call statement() %}` block fails); a call outside
       DBT_MACRO_BODY_CALLS (ref, source, var, run_query, adapter.*, load_relation, macros, ...);
       api.Relation.create other than the audit relation; env_var outside dbt_audit_literal(); a Jinja
       string literal holding a dotted identifier fragment or SQL keyword (`'lake.' ~ 'customers'`);
       in the SQL text outside Jinja, a dotted relation, a write whose target is not
       `{{ dbt_run_audit_relation() }}`, or any reading or other DDL/DML keyword.
    Not detected by step 2 alone: a relation assembled from fragments without a dot or keyword
    (`'lake' ~ '.' ~ 'customers'`) or carried in a variable; the pin rejects every such edit.
    """
    errors: list[str] = []
    where = f"{rel}: macro {name}"
    shape = macro_body_shape(text, signature, body_start, body_end, tokens)
    digest = hashlib.sha256(shape.encode("utf-8")).hexdigest()
    if digest != DBT_REVIEWED_MACRO_BODIES.get(name):
        errors.append(f"{where} body differs from the reviewed body (sha256 {digest}); a changed macro body is not parsed for lineage. "
                      "Review it and update DBT_REVIEWED_MACRO_BODIES in scripts/ci/check-data-standards.py")
    rendered: list[str] = []
    placeholders: dict[str, str] = {}
    position = body_start
    for kind, inner, start, end in tokens:
        rendered.append(text[position:start])
        position = end
        if kind == "comment":
            rendered.append(" ")
            continue
        body = inner.strip().strip("-+").strip()
        literals = JINJA_STRING_RE.findall(body)
        for literal in literals:
            if DBT_MACRO_STRING_RELATION_RE.search(literal[1:-1]):
                errors.append(f"{where}: Jinja string {literal[:40]!r} can assemble a relation or SQL statement; not parsed")
        blanked = JINJA_STRING_RE.sub("''", body)
        if kind == "stmt":
            keyword = (blanked.split() or [""])[0]
            if keyword not in DBT_MACRO_BODY_STATEMENTS:
                errors.append(f"{where}: Jinja statement {{% {keyword} %}} is not a reviewed macro-body construct (call/statement blocks, filter, import, include, ... are not parsed)")
            rendered.append(" ")
        else:
            placeholder = f"__jinja_{len(placeholders)}__"
            placeholders[placeholder] = re.sub(r"\s+", "", body)
            rendered.append(f" {placeholder} ")
        for match in re.finditer(r"(\)\s*\.\s*|(?<![\w.]))([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*\(", blanked):
            call = ("." if match.group(1) else "") + re.sub(r"\s+", "", match.group(2))
            if call in DBT_MACRO_BODY_CALLS or re.fullmatch(r"dbt\.type_[a-z_]+", call):
                continue
            errors.append(f"{where}: call {call}() is not a reviewed macro-body construct (ref/source/var/run_query/adapter.*/load_relation and macros can read or name a relation)")
        if "api.Relation.create" in re.sub(r"\s+", "", blanked) and not DBT_AUDIT_RELATION_RE.search(body):
            errors.append(f"{where}: api.Relation.create builds a relation other than the reviewed <database>.gold_shop.dbt_run_audit")
        if len(re.findall(r"\benv_var\s*\(", blanked)) != len(re.findall(r"\bdbt_audit_literal\(\s*env_var\s*\(", blanked)):
            errors.append(f"{where}: env_var() outside dbt_audit_literal() can emit SQL text; not parsed")
        # Indirect calls the call scan above cannot name: through a subscript or a parenthesised
        # expression (`adapter['get_relation'](...)`, `(adapter.get_relation)(...)`), a string-keyed
        # subscript, or the `attr` filter; and any reference to a dbt context object that can run SQL
        # or build relations, other than the reviewed api.Relation.create audit use.
        if re.search(r"[\])]\s*\(", blanked):
            errors.append(f"{where}: call through a subscript or parenthesised expression is not a reviewed macro-body construct")
        if re.search(r"\[\s*''\s*\]", blanked) or re.search(r"\|\s*attr\b", blanked):
            errors.append(f"{where}: string-keyed subscript or the attr filter can reach any attribute (adapter['get_relation']); not parsed")
        for context in re.finditer(r"(?<![\w.])(adapter|api|context|builtins|modules|exceptions|graph)\b", blanked):
            if not re.match(r"api\s*\.\s*Relation\s*\.\s*create\s*\(", blanked[context.start():]):
                errors.append(f"{where}: reference to the dbt context object {context.group(1)!r} is not a reviewed macro-body construct")
    rendered.append(text[position:body_end])
    joined = "".join(rendered)
    if name == "dbt_run_audit_purge":
        # The placeholders of the {% if %}/{% endif %} tags are spaces, so the SQL is the statement alone.
        purge = DBT_AUDIT_PURGE_RE.fullmatch(joined)
        if purge and tuple(placeholders.get(group) for group in purge.groups()) == DBT_AUDIT_PURGE_EXPRESSIONS:
            joined = ""
        else:
            errors.append(f"{where}: SQL is not the only reviewed delete (audit rows older than the retention cutoff)")
    sql = blank_literals(joined)
    for match in DBT_MACRO_SQL_WRITE_RE.finditer(sql):
        target = placeholders.get(match.group(2))
        if target is None or not DBT_AUDIT_TARGET_RE.match(target):
            errors.append(f"{where}: SQL `{' '.join(match.group(1).split())} {match.group(2)}` writes a relation other than {{{{ dbt_run_audit_relation() }}}}")
    remainder = DBT_MACRO_SQL_WRITE_RE.sub(" ", sql)
    part = r"(?:[A-Za-z_]\w*|\"[^\"]*\"|`[^`]*`)"
    dotted = re.search(rf"{part}(?:\s*\.\s*{part})+", remainder)
    if dotted:
        errors.append(f"{where}: SQL names the dotted relation {dotted.group(0)!r}; only {{{{ dbt_run_audit_relation() }}}} is reviewed")
    keyword = DBT_MACRO_SQL_FORBIDDEN_RE.search(remainder)
    if keyword:
        errors.append(f"{where}: SQL keyword {keyword.group(0)!r} outside the reviewed audit writes; not parsed for lineage")
    return errors


# #18: tables the dbt run hooks write. They have no DDL source and are not lineage nodes, so they are
# declared apart from `tables`, with the retention the hook enforces.
RUN_METADATA_TABLES = {"iceberg.gold_shop.dbt_run_audit": ("dbt/macros/dbt_run_audit.sql", "dbt_run_audit_retention_days")}


def run_metadata_errors(root: Path, policy: dict) -> list[str]:
    """`run_metadata_tables` must list exactly RUN_METADATA_TABLES, with table metadata, and its
    retention must equal the positive integer literal the purge hook uses (never 0, empty or a var)."""
    entries = policy.get("run_metadata_tables")
    ids = [entry.get("id") for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else None
    if ids != sorted(RUN_METADATA_TABLES) or len(entries) != len(RUN_METADATA_TABLES):
        return [f"policies/data-standards.yaml run_metadata_tables: expected {sorted(RUN_METADATA_TABLES)}, actual {ids}"]
    errors: list[str] = []
    required = ("owner", "steward", "classification", "description", "retention")
    for entry in entries:
        where = f"policies/data-standards.yaml run_metadata_tables {entry['id']}"
        for key in sorted(set(entry) - {"id", *required}, key=str):
            errors.append(f"{where}: unknown key {key!r}, expected only {['id', *required]}")
        for field in required:
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                errors.append(f"{where}: {field} expected a non-empty string, actual {entry.get(field)!r}")
        if entry.get("classification") not in policy["metadata"]["classifications"]:
            errors.append(f"{where}: classification expected one of {policy['metadata']['classifications']}, actual {entry.get('classification')!r}")
        relative, macro = RUN_METADATA_TABLES[entry["id"]]
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"{relative}: cannot read the retention macro: {exc}")
            continue
        # Drop Jinja comments with the quote-aware lexer, so a commented-out value cannot satisfy the match.
        tokens, lex_errors = jinja_tokens(text, relative)
        if lex_errors:
            errors.extend(lex_errors)
            continue
        for kind, _, start, end in reversed(tokens):
            if kind == "comment":
                text = text[:start] + text[end:]
        found = re.findall(r"\{% macro " + macro + r"\(\) -%\}\s*\{\{ return\(([1-9][0-9]*)\) \}\}\s*\{%- endmacro %\}", text)
        if len(found) != 1:
            errors.append(f"{relative}: macro {macro} must return one positive integer literal")
            continue
        if entry.get("retention") != f"P{found[0]}D":
            errors.append(f"{where}: retention expected 'P{found[0]}D', actual {entry.get('retention')!r}")
    return errors


def render_dbt_model(text: str, rel: str, on_expression) -> tuple[str, list[str]]:
    """Lex the Jinja of one dbt model left to right; return (SQL with placeholders, errors).

    Tokens come from jinja_tokens (leftmost-first, quote- and bracket-aware, the same lexer as the
    macro-file scan), so a `{#` inside an expression belongs to that expression (and fails it)
    instead of opening a comment that swallows SQL, and a `%}` inside a string does not end a tag; a
    lexer error fails the model. Allowed: `{# #}` comments, and `{% if target.name == 'ci' %} ...
    {% endif %}` blocks (with -/+ modifiers) that contain no other
    statement; their content (CI fixture wiring) is dropped. Expressions outside them go to
    `on_expression`, which returns the replacement text. Any other statement, a nested delimiter
    inside a token, or a stray delimiter left in the SQL fails closed.
    """
    tokens, errors = jinja_tokens(text, rel)
    if errors:
        return "", errors
    output: list[str] = []
    position, in_ci = 0, False
    for kind, inner, start, end in tokens:
        if not in_ci:
            output.append(text[position:start])
        position = end
        if kind != "comment" and any(delimiter in inner for delimiter in JINJA_DELIMITERS):
            errors.append(f"{rel}: Jinja delimiter inside {text[start:end][:40]!r}; not parsed")
            continue
        if kind == "comment":
            continue
        if kind == "stmt":
            if CI_IF_RE.match(inner.strip()) and not in_ci:
                in_ci = True
            elif ENDIF_RE.match(inner.strip()) and in_ci:
                in_ci = False
            else:
                errors.append(f"{rel}: unsupported Jinja statement {{%{inner}%}} (only `{{% if target.name == 'ci' %}}` blocks without else/elif or nested tags are parsed)")
            continue
        if not in_ci:
            output.append(on_expression(inner.strip().strip("-+").strip()))
    if in_ci:
        errors.append(f"{rel}: unterminated `{{% if target.name == 'ci' %}}` block")
    else:
        output.append(text[position:])
    rendered = "".join(output)
    for delimiter in JINJA_DELIMITERS:
        if delimiter in rendered:
            errors.append(f"{rel}: stray Jinja delimiter {delimiter!r}; not parsed")
            break
    return rendered, errors


def dbt_edges(root: Path, properties: str, ids: set[str]) -> tuple[dict[str, dict[str, str]], set[str], set[str], list[str]]:
    """Return (model node -> {input node: evidence}, model nodes, seed nodes, errors) for one dbt project.

    Inputs are `ref()`/`source()` calls anywhere in the model, including `-- depends_on:` comments
    (dbt itself reads those), plus raw FROM/JOIN relations (`schema.table` resolves to
    `iceberg.schema.table`). CI-only blocks are dropped (render_dbt_model); any other Jinja statement,
    a call other than literal ref()/source()/argument-less dbt.type_*(), a Python model, a snapshot or
    an unreviewed hook fails closed (dbt_surface_errors). Seeds built in production (dbt_seed_nodes)
    are lineage nodes with no input, and `ref()` to one resolves to it.
    """
    errors: list[str] = dbt_surface_errors(root, properties)
    models_dir = (root / properties).parent
    sources: dict[tuple[str, str], str] = {}
    for yml in sorted([*models_dir.rglob("*.yml"), *models_dir.rglob("*.yaml")]):
        rel = yml.relative_to(root).as_posix()
        try:
            data = yaml.safe_load(yml.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            errors.append(f"{rel}: cannot load dbt properties: {exc}")
            continue
        for source in (data.get("sources") if isinstance(data, dict) else None) or []:
            if not isinstance(source, dict) or not isinstance(source.get("name"), str):
                errors.append(f"{rel}: every dbt source requires a name")
                continue
            for table in source.get("tables") or []:
                if not isinstance(table, dict) or not isinstance(table.get("name"), str):
                    errors.append(f"{rel}: every table of source {source['name']} requires a name")
                    continue
                where = f"{rel}: source {source['name']}.{table['name']}"
                database, problem_db = production_value(table.get("database", source.get("database")), f"{where} database")
                schema, problem_schema = production_value(table.get("schema", source.get("schema", source["name"])), f"{where} schema")
                identifier, problem_id = production_value(table.get("identifier", table["name"]), f"{where} identifier")
                problems = [item for item in (problem_db, problem_schema, problem_id) if item]
                if problems:
                    errors.extend(problems)
                    continue
                node = f"{database}.{schema}.{identifier}"
                if node not in ids:
                    errors.append(f"{where} resolves to {node}, which is not a lineage node")
                    continue
                sources[(source["name"], table["name"])] = node

    model_nodes: dict[str, str] = {}
    for model_file in sorted(models_dir.rglob("*.sql")):
        schema, problem = dbt_model_schema(root, properties, model_file.stem)
        if problem:
            errors.append(f"{model_file.relative_to(root).as_posix()}: {problem}")
            continue
        model_nodes[model_file.stem] = f"{ICEBERG_CATALOG}.{schema}.{model_file.stem}"
    try:
        project = yaml.safe_load((models_dir.parent / "dbt_project.yml").read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        project = None  # dbt_surface_errors reports it
    seed_nodes: dict[str, str] = {}
    if isinstance(project, dict):
        seed_nodes, seed_errors = dbt_seed_nodes(root, models_dir.parent, project, ids)
        errors.extend(seed_errors)
    for name in sorted(set(seed_nodes) & set(model_nodes)):
        errors.append(f"seed {name} and model {name} share a name; ref('{name}') is ambiguous")
    refs = {**{name: node for name, node in seed_nodes.items() if node in ids}, **model_nodes}
    # Names a CTE may not take: every model, seed, source table and registered table name.
    reserved = set(model_nodes) | set(seed_nodes) | {key[1] for key in sources} | {node.split(".")[-1] for node in ids}

    edges: dict[str, dict[str, str]] = {}
    for model_file in sorted(models_dir.rglob("*.sql")):
        rel = model_file.relative_to(root).as_posix()
        model = model_file.stem
        if model not in model_nodes:
            continue
        node = model_nodes[model]
        if node not in ids:
            errors.append(f"{rel}: dbt model {model} builds {node}, which is not a lineage node")
            continue
        found: dict[str, str] = {}

        def substitute(inner: str) -> str:
            ref, source = DBT_REF_RE.match(inner), DBT_SOURCE_RE.match(inner)
            if ref:
                target = refs.get(ref.group("model"))
                if target is None:
                    errors.append(f"{rel}: ref('{ref.group('model')}') is not a model or production seed of this project")
                else:
                    found[target] = f"{rel} ref('{ref.group('model')}')"
                return " __dbt_relation__ "
            if source:
                key = (source.group("source"), source.group("table"))
                if key not in sources:
                    errors.append(f"{rel}: source('{key[0]}', '{key[1]}') is not declared in a properties file")
                else:
                    found[sources[key]] = f"{rel} source('{key[0]}', '{key[1]}')"
                return " __dbt_relation__ "
            if DBT_INERT_EXPRESSION_RE.match(inner):
                return " varchar "
            errors.append(f"{rel}: unsupported Jinja expression {{{{ {inner} }}}} (only literal ref()/source() and dbt.type_*() are parsed)")
            return " __dbt_expression__ "

        rendered, render_errors = render_dbt_model(model_file.read_text(encoding="utf-8"), rel, substitute)
        if render_errors:
            errors.extend(render_errors)
            continue
        try:
            names, ctes = relation_references(blank_literals(strip_sql_comments(rendered, model_file)), reserved)
        except ValueError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        for name in names:
            lowered = name.lower()
            if lowered == "__dbt_relation__" or lowered in ctes:
                continue
            parts = lowered.split(".")
            if len(parts) not in (2, 3):
                errors.append(f"{rel}: relation {name} is neither ref(), source(), a CTE nor schema-qualified")
                continue
            raw = ".".join([ICEBERG_CATALOG, *parts] if len(parts) == 2 else parts)
            if raw not in ids:
                errors.append(f"{rel}: relation {name} resolves to {raw}, which is not a lineage node")
                continue
            found[raw] = f"{rel} FROM/JOIN {name}"
        if not found:
            errors.append(f"{rel}: dbt model {model} reads no resolvable input")
        edges[node] = found
    return edges, set(model_nodes.values()) & ids, set(seed_nodes.values()) & ids, errors


HEREDOC_RE = re.compile(r"<<-?\s*['\"]?(?P<tag>[A-Za-z_][A-Za-z0-9_]*)['\"]?\s*\n(?P<body>.*?)\n\s*(?P=tag)\s*\n", re.S)


def debezium_configs(text: str, rel: str) -> tuple[list[dict], list[str]]:
    """Decode every heredoc JSON body in a template; return (connector configs, errors).

    The body is decoded with json.loads, so escaped keys (`transform\\u0073`) and key order cannot
    hide a setting. Every `connector.class` mention must belong to a decoded config.
    """
    configs, errors = [], []
    def unique_keys(pairs: list) -> dict:
        keys = [key for key, _ in pairs]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            raise ValueError(f"duplicate keys {duplicates} (the last value would win)")
        return dict(pairs)

    for heredoc in HEREDOC_RE.finditer(text):
        body = heredoc.group("body").strip()
        if not body.startswith("{"):
            continue
        try:
            decoded = json.loads(body, object_pairs_hook=unique_keys)
        except (json.JSONDecodeError, ValueError) as exc:
            errors.append(f"{rel}: heredoc JSON body cannot be decoded ({exc}); not parsed for lineage")
            continue
        if isinstance(decoded, dict) and "connector.class" in decoded:
            configs.append(decoded)
    mentions = len(re.findall(r"connector\.class|connector\\u002eclass", text, re.I))
    if mentions != len(configs):
        errors.append(f"{rel}: {mentions} connector.class mention(s) but {len(configs)} decoded connector config(s); not parsed for lineage")
    return configs, errors


def platform_wiring_errors(root: Path) -> list[str]:
    """D-PII-4 review M4/Low: connector configs outside the parsed files, and the source wiring.

    - `connector.class` (any case) in a file under CONNECTOR_SCAN_GLOBS that DEBEZIUM_CONFIG_GLOBS
      does not parse fails, so a connector moved into a .tpl, files/*.json or another chart is not
      silently dropped from coverage.
    - SHOP_SEED_TEMPLATE must apply /sql/schema.sql to DEBEZIUM_SOURCE_DATABASE (the database the
      postgres.* roots describe), and every bootstrap server in FLINK_JOBS_TEMPLATE must be the
      platform Kafka.
    """
    errors: list[str] = []
    parsed = {path for pattern in DEBEZIUM_CONFIG_GLOBS for path in root.glob(pattern)}
    for pattern in CONNECTOR_SCAN_GLOBS:
        for path in sorted(root.glob(pattern)):
            if not path.is_file() or path in parsed:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue  # binary files cannot hold a connector config the platform renders
            if re.search(r"connector(?:\.|\\u002e|\\x2e|\\056)class", text, re.I):
                errors.append(f"{path.relative_to(root).as_posix()}: mentions connector.class but is not a parsed Debezium location ({', '.join(DEBEZIUM_CONFIG_GLOBS)})")
    for pattern in CONNECTOR_SCAN_GLOBS:
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if path in parsed:
                text = HEREDOC_RE.sub("", text)  # the parsed connector body itself names io.debezium.*
            for resource in CONNECT_RESOURCE_RES:
                match = resource.search(text)
                if match:
                    errors.append(f"{path.relative_to(root).as_posix()}: {match.group(0).strip()!r} runs or replicates Kafka Connect outside the parsed Debezium heredoc; not parsed for lineage")
    seed = root / SHOP_SEED_TEMPLATE
    text = seed.read_text(encoding="utf-8") if seed.is_file() else ""
    host = re.search(rf"-h\s+{re.escape(DEBEZIUM_SOURCE_DATABASE['database.hostname'])}\b", text)
    apply = re.search(rf"-d\s+{re.escape(DEBEZIUM_SOURCE_DATABASE['database.dbname'])}\s+-f\s+/sql/schema\.sql\b", text)
    ports = set(re.findall(r"(?:^|\s)-p\s+(\d+)\b", text))
    if ports - {DEBEZIUM_SOURCE_DATABASE["database.port"]}:
        errors.append(f"{SHOP_SEED_TEMPLATE}: PostgreSQL port(s) {sorted(ports)} differ from {DEBEZIUM_SOURCE_DATABASE['database.port']}")
    if not host or not apply:
        errors.append(f"{SHOP_SEED_TEMPLATE}: does not apply /sql/schema.sql to {DEBEZIUM_SOURCE_DATABASE}; the postgres.* roots' database is unknown")
    jobs = root / FLINK_JOBS_TEMPLATE
    servers = re.findall(r"'properties\.bootstrap\.servers'\s*=\s*'([^']*)'", jobs.read_text(encoding="utf-8") if jobs.is_file() else "")
    foreign = [server for server in servers if not all(PLATFORM_KAFKA_BOOTSTRAP_RE.match(item.strip()) for item in server.split(","))]
    if not servers or foreign:
        errors.append(f"{FLINK_JOBS_TEMPLATE}: Flink Kafka bootstrap servers {foreign or 'missing'} are not the platform Kafka")
    return errors


def debezium_edges(root: Path, ids: set[str], topics: dict[str, str]) -> tuple[dict[str, dict[str, str]], set[str], list[str]]:
    """Return (topic node -> {postgres node: evidence}, covered topic nodes, errors).

    Reads statically rendered Debezium PostgreSQL connector configs in DEBEZIUM_CONFIG_GLOBS
    (`topic.prefix`, `table.include.list`); topic `<prefix>.<schema>.<table>` is derived from
    `postgres.<schema>.<table>`. Every declared kafka_topic under a prefix is covered, so a topic the
    include list does not produce fails. Any key outside DEBEZIUM_ALLOWED_KEYS, a regex include entry,
    an unknown snapshot mode, or a heartbeat query that is not a literal INSERT ... VALUES into an
    uncovered table fails closed (each can change which rows land in which topic).
    """
    edges: dict[str, dict[str, str]] = {}
    covered: set[str] = set()
    errors: list[str] = list(platform_wiring_errors(root))
    for pattern in DEBEZIUM_CONFIG_GLOBS:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            configs, config_errors = debezium_configs(path.read_text(encoding="utf-8"), rel)
            errors.extend(config_errors)
            for config in configs:
                if config.get("connector.class") != DEBEZIUM_POSTGRES_CLASS:
                    errors.append(f"{rel}: connector class {config.get('connector.class')} is not parsed for lineage")
                    continue
                unknown = sorted(set(config) - DEBEZIUM_ALLOWED_KEYS)
                if unknown:
                    errors.append(f"{rel}: Debezium keys {unknown} can change topic contents or names; not parsed for lineage")
                    continue
                wrong_source = sorted(key for key, value in DEBEZIUM_SOURCE_DATABASE.items() if config.get(key) != value)
                if wrong_source:
                    errors.append(f"{rel}: Debezium {wrong_source} differ from the database the postgres.* roots live in {DEBEZIUM_SOURCE_DATABASE}")
                    continue
                prefix, include = config.get("topic.prefix"), config.get("table.include.list")
                if not isinstance(prefix, str) or not prefix or not isinstance(include, str):
                    errors.append(f"{rel}: Debezium connector needs a topic.prefix and a table.include.list")
                    continue
                if config.get("snapshot.mode", "initial") not in DEBEZIUM_SNAPSHOT_MODES:
                    errors.append(f"{rel}: Debezium snapshot.mode {config.get('snapshot.mode')!r} is not parsed for lineage")
                    continue
                entries = [item.strip() for item in include.split(",")]
                bad = [entry for entry in entries if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", entry)]
                if bad:
                    errors.append(f"{rel}: table.include.list entries {bad} are not literal schema.table names")
                    continue
                covered_tables = {entry for entry in entries if f"{prefix}.{entry}" in topics}
                heartbeat = config.get("heartbeat.action.query")
                if heartbeat is not None:
                    match = HEARTBEAT_QUERY_RE.match(heartbeat) if isinstance(heartbeat, str) else None
                    if not match or re.search(r"\b(?:SELECT|FROM|WITH|COPY)\b", heartbeat, re.I):
                        errors.append(f"{rel}: heartbeat.action.query is not a literal INSERT ... VALUES; it could copy rows between captured tables")
                        continue
                    if match.group("table").lower() in covered_tables:
                        errors.append(f"{rel}: heartbeat.action.query writes {match.group('table')}, whose topic is a lineage node")
                        continue
                for entry in entries:
                    topic = f"{prefix}.{entry}"
                    if topic not in topics:
                        continue  # not a declared node (e.g. the heartbeat topic); nothing reads it
                    source = f"postgres.{entry}"
                    if source not in ids:
                        errors.append(f"{rel}: Debezium table {entry} has no lineage node {source}")
                        continue
                    edges.setdefault(topics[topic], {})[source] = f"{rel} Debezium {prefix} table.include.list"
                covered.update(node for name, node in topics.items() if name.startswith(prefix + "."))
    return edges, covered, errors


def derived_edge_errors(root: Path, policy: dict) -> list[str]:
    """D-PII-4 (issues #8 G7, #19 L1b): declared `derived_from` must equal the derived edges.

    Covered (exact equality, so a missing or an extra edge fails):
    - every flink_job transport: inputs of the INSERTs in files/flink-sql/<name>.sql;
    - every table whose schema source is a Flink SQL file: the jobs that INSERT INTO it;
    - every dbt model table: its ref()/source()/raw relations;
    - every kafka_topic under a Debezium topic.prefix: the PostgreSQL table it captures.
    Any other node that a derived edge points into must list that edge (missing fails); its other
    edges stay declared-only (for example a topic produced by an application, a root).
    Cost: only the parsed forms are understood, and everything else fails closed.
    """
    errors: list[str] = []
    ids, topics, jobs = lineage_nodes(policy)
    seed_nodes: set[str] = set()
    derived: dict[str, dict[str, str]] = {}
    covered: set[str] = set(jobs.values())
    flink_files: dict[str, Path] = {}
    for pattern in DURABLE_DDL_GLOBS:
        for path in sorted(root.glob(pattern)):
            flink_files[path.stem] = path
    for name, job in sorted(jobs.items()):
        if name not in flink_files:
            errors.append(f"flink_job {job} has no Flink SQL file {name}.sql under {', '.join(DURABLE_DDL_GLOBS)}")
    built_by_flink = {path.relative_to(root).as_posix() for path in flink_files.values()}
    for table in policy["tables"]:
        if isinstance(table, dict) and table.get("source") in built_by_flink and isinstance(table.get("id"), str):
            covered.add(table["id"])
            derived.setdefault(table["id"], {})
    for stem, path in sorted(flink_files.items()):
        relative = path.relative_to(root).as_posix()
        inputs, targets, file_errors = flink_file_edges(path, relative, ids, topics)
        errors.extend(file_errors)
        job = jobs.get(stem)
        if job is None:
            errors.append(f"{relative}: no flink_job transport named {stem!r}; declare the job as a lineage node")
            continue
        for node in inputs:
            derived.setdefault(job, {})[node] = f"{relative} FROM/JOIN"
        for node in targets:
            derived.setdefault(node, {})[job] = f"{relative} INSERT INTO"
    for source in policy["schema_sources"]:
        if isinstance(source, dict) and source.get("kind") == "dbt_models" and isinstance(source.get("path"), str):
            edges, models, seeds, dbt_errors = dbt_edges(root, source["path"], ids)
            errors.extend(dbt_errors)
            covered.update(models | seeds)
            seed_nodes.update(seeds)
            for node, found in edges.items():
                derived.setdefault(node, {}).update(found)
    edges, topic_nodes, debezium_errors = debezium_edges(root, ids, topics)
    errors.extend(debezium_errors)
    covered.update(topic_nodes)
    for node, found in edges.items():
        derived.setdefault(node, {}).update(found)

    # D-PII-4 review M4: a kafka_topic that declares inputs must have them derived, either because a
    # Flink job writes it or because a parsed Debezium connector produces it.
    for transport in policy.get("transport_sources") or []:
        if (isinstance(transport, dict) and transport.get("kind") == "kafka_topic" and transport.get("derived_from") is not None
                and transport.get("id") not in covered and transport.get("id") not in derived):
            errors.append(f"{transport.get('id')} declares derived_from but no parsed Debezium connector or Flink job produces it; its edges cannot be verified")
    declared: dict[str, tuple[set[str], bool]] = {}
    for item in [*policy["tables"], *(policy.get("transport_sources") or [])]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            refs = item.get("derived_from")
            declared[item["id"]] = ({ref for ref in refs if isinstance(ref, str)} if isinstance(refs, list) else set(), item.get("root") is not None)
    for node in sorted(seed_nodes):
        if not declared.get(node, (set(), False))[1]:
            errors.append(f"{node} is built by a dbt seed in production and must declare root (a seed has no upstream)")
    for node in sorted(set(derived) | covered):
        found = derived.get(node, {})
        listed, is_root = declared.get(node, (set(), False))
        if is_root and found:
            errors.append(f"{node} declares root but is derived from {', '.join(sorted(found))} ({'; '.join(found[ref] for ref in sorted(found))})")
            continue
        for ref in sorted(set(found) - listed):
            errors.append(f"{node} derived_from is missing {ref}, derived from {found[ref]}")
        if node in covered:
            for ref in sorted(listed - set(found)):
                errors.append(f"{node} derived_from lists {ref}, which the Flink SQL, dbt and Debezium sources do not show")
    return errors


def fixture_errors(kind: str) -> list[str]:
    """Return diagnostics for an isolated synthetic fixture used by self-tests."""
    policy = {
        "schema_sources": [{"path": "schema.sql", "include_ddl": ["*"]}],
        "naming": {"identifier_pattern": "^[a-z][a-z0-9_]*$", "reserved_identifiers": [], "suffix_types": {"_at": ["timestamp"]}},
        "metadata": {"table_required": ["owner", "steward", "classification", "description", "retention", "freshness"], "column_required": ["description"], "classifications": ["internal"], "duration_pattern": "^P(?=\\d|T\\d)(?:\\d+[YMWD])*(?:T(?:\\d+H)?(?:\\d+M)?(?:\\d+(?:\\.\\d+)?S)?)?$", "completeness_threshold_percent": 100},
        "tables": [{"id": "test.good_table", "source": "schema.sql", "ddl_object": "good_table", "metadata": {"owner": "team", "steward": "team", "classification": "internal", "description": "Good.", "retention": "P7D", "freshness": "PT5M"}, "columns": {"record_id": {"description": "ID.", "classification": "internal"}, "created_at": {"description": "When.", "classification": "internal"}}}],
        "transport_sources": [],
        "baselines": [],
    }
    with tempfile.TemporaryDirectory(prefix="beluga-data-standards-") as tmp:
        root = Path(tmp)
        (root / "schema.sql").write_text("CREATE TABLE good_table (record_id INT, created_at TIMESTAMP, CHECK (record_id > 0));", encoding="utf-8")
        if kind == "conforming":
            pass
        elif kind == "bad-name":
            policy["tables"][0]["ddl_object"] = "BadTable"
            (root / "schema.sql").write_text("CREATE TABLE BadTable (record_id INT, created_at TIMESTAMP);", encoding="utf-8")
        elif kind == "missing-metadata":
            policy["metadata"]["completeness_threshold_percent"] = 0
            policy["tables"][0]["metadata"].pop("description")
        elif kind == "low-completeness":
            policy["tables"][0]["metadata"].pop("description")
        elif kind == "missing-steward":
            policy["tables"][0]["metadata"].pop("steward")
        elif kind in ("dbt-model-registered", "dbt-wrong-namespace", "dbt-config-in-sql", "unregistered-dbt-model"):
            models = root / "dbt/models"
            (models / "silver").mkdir(parents=True)
            (root / "dbt/dbt_project.yml").write_text(
                "name: fixture\nmodel-paths: [models]\nmodels:\n  fixture:\n    silver:\n      +schema: silver_x\n",
                encoding="utf-8",
            )
            model = "new_model" if kind == "unregistered-dbt-model" else "good_model"
            (models / f"silver/{model}.sql").write_text(
                "{{ config(schema='elsewhere') }}\nselect 1 as record_id" if kind == "dbt-config-in-sql" else "select 1 as record_id",
                encoding="utf-8",
            )
            (models / "schema.yml").write_text(
                f"version: 2\nmodels:\n  - name: {model}\n    columns:\n      - {{name: record_id}}\n      - {{name: created_at}}\n",
                encoding="utf-8",
            )
            policy["schema_sources"].append({"path": "dbt/models/schema.yml", "kind": "dbt_models"})
            if kind != "unregistered-dbt-model":
                policy["tables"].append({
                    "id": "iceberg.gold_x.good_model" if kind == "dbt-wrong-namespace" else "iceberg.silver_x.good_model",
                    "source": "dbt/models/schema.yml",
                    "ddl_object": "good_model",
                    "metadata": dict(policy["tables"][0]["metadata"]),
                    "columns": {"record_id": {"description": "ID.", "classification": "internal"}, "created_at": {"description": "When.", "classification": "internal"}},
                })
        elif kind == "stale-baseline":
            policy["baselines"] = [{"id": "test.good_table:column:gone:reserved_identifier", "reason": "fixture", "issue": 33}]
        elif kind == "bad-duration":
            policy["tables"][0]["metadata"]["retention"] = "forever"
        elif kind == "unregistered-column-list":
            (root / "schema.sql").write_text(
                "CREATE TABLE good_table (record_id INT, created_at TIMESTAMP); "
                "CREATE TABLE unregistered_table (record_id INT);",
                encoding="utf-8",
            )
        elif kind == "unregistered-ctas":
            (root / "schema.sql").write_text(
                "CREATE TABLE good_table (record_id INT, created_at TIMESTAMP); "
                "CREATE TABLE unregistered_ctas AS SELECT record_id, created_at FROM good_table;",
                encoding="utf-8",
            )
        elif kind == "stale-registry":
            policy["tables"].append({
                "id": "test.stale_table",
                "source": "schema.sql",
                "ddl_object": "stale_table",
                "metadata": {"owner": "team", "classification": "internal", "description": "Stale.", "retention": "P7D", "freshness": "PT5M"},
                "columns": {},
            })
        elif kind == "commented-out-ddl":
            (root / "schema.sql").write_text(
                "-- CREATE TABLE old_customers_draft (\n"
                "--   legacy_id INT\n"
                "-- );\n"
                "/* CREATE TABLE old_orders_draft (legacy_id INT); */\n"
                "CREATE TABLE good_table (record_id INT, created_at TIMESTAMP);",
                encoding="utf-8",
            )
        elif kind == "dollar-quoted-literal":
            (root / "schema.sql").write_text(
                "CREATE TABLE good_table (record_id INT DEFAULT $$a,b -- /* literal */$$, created_at TIMESTAMP);",
                encoding="utf-8",
            )
        elif kind == "unsupported-ddl":
            (root / "schema.sql").write_text(
                "CREATE TABLE good_table (record_id INT, created_at TIMESTAMP); "
                "CREATE TABLE unsupported_table CLONE good_table;",
                encoding="utf-8",
            )
        else:
            raise ValueError(f"unknown fixture: {kind}")
        return validate(root, policy)[0]


def classification_fixture_errors(kind: str) -> list[str]:
    """Synthetic registry/resources pairs for the D-PII-1 cross-check and coverage self-tests."""
    policy = {
        "schema_sources": [{"path": "registered.sql", "include_ddl": ["lakekeeper.lake.*"]}],
        "tables": [{
            "id": "iceberg.lake.people",
            "metadata": {"classification": "pii"},
            "columns": {
                "person_id": {"classification": "internal"},
                "name": {"classification": "pii"},
                "email": {"classification": "pii"},
            },
        }],
    }
    resource = {"resource": "lake.people", "classification": "pii", "sensitiveColumns": ["email", "name"]}
    if kind == "classification-conforming":
        pass
    elif kind == "classification-missing-pii-column":
        resource["sensitiveColumns"] = ["email"]
    elif kind == "classification-mismatch":
        resource["classification"] = "internal"
    elif kind == "classification-unregistered-pii":
        resource["resource"] = "lake.people_v2"
    elif kind == "durable-ddl-outside-sources":
        with tempfile.TemporaryDirectory(prefix="beluga-data-standards-") as tmp:
            root = Path(tmp)
            ddl = root / "gitops/charts/beluga-data/files/flink-sql"
            ddl.mkdir(parents=True)
            (ddl / "new_job.sql").write_text(
                "CREATE TABLE src (id INT); CREATE TABLE IF NOT EXISTS lakekeeper.lake.new_table (id INT);",
                encoding="utf-8",
            )
            return coverage_errors(root, policy)
    elif kind == "durable-ddl-registered":
        with tempfile.TemporaryDirectory(prefix="beluga-data-standards-") as tmp:
            root = Path(tmp)
            ddl = root / "gitops/charts/beluga-data/files/flink-sql"
            ddl.mkdir(parents=True)
            (ddl / "new_job.sql").write_text("CREATE TABLE lakekeeper.lake.new_table (id INT);", encoding="utf-8")
            policy["schema_sources"].append({"path": "gitops/charts/beluga-data/files/flink-sql/new_job.sql", "include_ddl": ["*"]})
            return coverage_errors(root, policy)
    else:
        raise ValueError(f"unknown fixture: {kind}")
    return classification_errors(policy, {"resources": [resource]})


def lineage_fixture_errors(kind: str) -> list[str]:
    """Synthetic lineage graphs for the D-PII-3 lineage and PII-propagation self-tests.

    Conforming graph: src.people (pii root) -> kafka.people -> flink.people_job -> lake.people
    (pii) -> lake.counts (internal, declassified by an aggregate with no person column), plus the
    all-internal chain src.orders -> lake.orders -> silver.orders used by the review M1 repro.
    """
    flink_sql = "gitops/charts/beluga-data/files/flink-sql/people.sql"
    dbt_properties = "dbt/models/schema.yml"
    def table(table_id: str, classification: str, columns: dict[str, str], **lineage) -> dict:
        return {
            "id": table_id,
            "metadata": {"classification": classification},
            "columns": {name: {"classification": value} for name, value in columns.items()},
            **lineage,
        }

    policy = {
        "metadata": {"classifications": ["internal", "pii"]},
        "schema_sources": [
            {"path": "shop.sql", "include_ddl": ["*"]},
            {"path": flink_sql, "include_ddl": ["lakekeeper.*"]},
            {"path": dbt_properties, "kind": "dbt_models"},
        ],
        "tables": [
            table("src.people", "pii", {"person_id": "internal", "email": "pii"}, source="shop.sql", root="System of record."),
            table("lake.people", "pii", {"person_id": "internal", "email": "pii"}, source=flink_sql, derived_from=["flink.people_job"]),
            table(
                "lake.counts", "internal", {"day": "internal", "person_count": "internal"}, source=dbt_properties,
                derived_from=["lake.people"], declassified_by="Daily count; no person attribute survives.",
            ),
            table("src.orders", "internal", {"order_id": "internal", "customer_id": "internal"}, source="shop.sql", root="System of record."),
            table("lake.orders", "internal", {"order_id": "internal", "customer_id": "internal"}, source=flink_sql, derived_from=["src.orders"]),
            table("silver.orders", "internal", {"order_id": "internal", "customer_id": "internal"}, source=dbt_properties, derived_from=["lake.orders"]),
        ],
        "transport_sources": [
            {"id": "kafka.people", "kind": "kafka_topic", "name": "people.topic", "evidence": "job.sql",
             "classification": "pii", "description": "CDC topic.", "derived_from": ["src.people"]},
            {"id": "flink.people_job", "kind": "flink_job", "name": "people_job", "evidence": "job.sql",
             "classification": "pii", "description": "CDC job.", "derived_from": ["kafka.people"]},
        ],
    }
    tables = {item["id"]: item for item in policy["tables"]}
    transports = {item["id"]: item for item in policy["transport_sources"]}
    evidence = "jobs: ['people_job']  # reads 'topic' = 'people.topic'"
    if kind == "lineage-conforming":
        pass
    elif kind == "lineage-dangling":
        tables["lake.people"]["derived_from"] = ["flink.missing_job"]
    elif kind == "lineage-undeclared-transport":
        policy["transport_sources"] = [transports["flink.people_job"]]
    elif kind == "lineage-cycle":
        transports["kafka.people"]["derived_from"] = ["flink.people_job"]
    elif kind == "lineage-missing":
        tables["lake.people"].pop("derived_from")
    elif kind == "lineage-root-and-derived":
        tables["src.people"]["derived_from"] = ["kafka.people"]
    elif kind == "transport-evidence-missing":
        evidence = "jobs: ['people_job']  # the topic is not declared"
    elif kind == "pii-downgrade":
        tables["lake.counts"].pop("declassified_by")
    elif kind == "pii-transport-downgrade":
        transports["flink.people_job"]["classification"] = "internal"
    elif kind == "pii-passthrough":
        tables["lake.counts"]["columns"]["email"] = {"classification": "internal"}
    elif kind == "pii-column-downgrade":
        tables["lake.people"]["columns"]["email"] = {"classification": "internal"}
    elif kind == "stale-declassification":
        tables["lake.people"]["declassified_by"] = "Not actually lowered."
    elif kind == "pii-hidden-in-internal-table":
        # Review M1 repro: a pii column inside an `internal` table, passed through unchanged.
        tables["lake.orders"]["columns"]["customer_id"] = {"classification": "pii"}
    elif kind == "root-flink-table":
        tables["lake.people"].pop("derived_from")
        tables["lake.people"]["root"] = "Claimed source."
    elif kind == "root-dbt-table":
        tables["lake.counts"].pop("derived_from")
        tables["lake.counts"]["root"] = "Claimed source."
    elif kind == "root-flink-job":
        transports["flink.people_job"].pop("derived_from")
        transports["flink.people_job"]["root"] = "Claimed source."
    elif kind == "evidence-fragment":
        transports["kafka.people"]["name"] = "people"
    elif kind == "evidence-yaml-key":
        evidence = "spec:\n  topicName: people.topic\njobs: ['people_job']\n"
    else:
        raise ValueError(f"unknown fixture: {kind}")
    with tempfile.TemporaryDirectory(prefix="beluga-data-standards-") as tmp:
        root = Path(tmp)
        (root / "job.sql").write_text(evidence, encoding="utf-8")
        return lineage_errors(root, policy)


EDGE_FIXTURE_FLINK_PATH = "gitops/charts/beluga-data/files/flink-sql/people.sql"
EDGE_FIXTURE_CONNECT_PATH = "gitops/charts/beluga-data/templates/connect.yaml"
EDGE_FIXTURE_SILVER = "dbt/models/silver/person_visits.sql"
EDGE_FIXTURE_GOLD = "dbt/models/gold/visit_totals.sql"
EDGE_FIXTURE_PROJECT = "dbt/dbt_project.yml"
EDGE_FIXTURE_EVENTS_TABLE = "CREATE TABLE events_source (person_id INT) WITH ('connector' = 'kafka', 'topic' = 'events');\n"
EDGE_FIXTURE_FILES = {
    EDGE_FIXTURE_FLINK_PATH: """\
SET 'pipeline.name' = 'beluga-people';
CREATE CATALOG lakekeeper WITH ('type' = 'iceberg', 'catalog-type' = 'rest', 'warehouse' = 'lake');
CREATE DATABASE IF NOT EXISTS lakekeeper.lake;
CREATE TABLE people_source (person_id INT, email STRING) WITH (
    'connector' = 'kafka',
    'topic' = 'cdc.app.public.people',
__KAFKA_CLIENT_OPTIONS__
    'format' = 'debezium-json'
);
CREATE TABLE IF NOT EXISTS lakekeeper.lake.people (person_id INT, email STRING) WITH ('format-version' = '2');
-- INSERT INTO lakekeeper.lake.people SELECT * FROM commented_out_source;
INSERT INTO lakekeeper.lake.people
SELECT person_id, email FROM people_source;
""",
    EDGE_FIXTURE_SILVER: """\
{% if target.name == 'ci' %}
-- depends_on: {{ ref('people_fixture') }}
{% endif %}
{# a Jinja comment #}
with typed as (
  select cast(person_id as integer) as person_id, cast('FROM x, y' as {{ dbt.type_string() }}) as note
  from {{ source('lake', 'people') }}
), counted as (
  select person_id, count(*) as visit_count from typed group by person_id
)
select c.person_id, c.visit_count, extract(year from current_date) as visit_year
from counted c
join {{ source('lake', 'places') }} p on p.place_id = c.person_id
""",
    EDGE_FIXTURE_GOLD: "select count(*) as visit_total from {{ ref('person_visits') }}\n",
    EDGE_FIXTURE_PROJECT: "name: fixture\nmodel-paths: [models]\nmodels:\n  fixture:\n    silver:\n      +schema: silver_x\n    gold:\n      +schema: gold_x\n",
    "dbt/models/sources.yml": (
        "version: 2\nsources:\n  - name: lake\n"
        "    database: \"{{ target.database if target.name == 'ci' else 'iceberg' }}\"\n"
        "    schema: \"{{ 'fixtures' if target.name == 'ci' else 'lake' }}\"\n"
        "    tables:\n      - name: people\n"
        "        identifier: \"{{ ('people_bad' if var('neg', false) else 'people_fixture') if target.name == 'ci' else 'people' }}\"\n"
        "      - name: places\n"
    ),
    "dbt/models/schema.yml": "version: 2\nmodels:\n  - name: person_visits\n  - name: visit_totals\n",
    EDGE_FIXTURE_CONNECT_PATH: "args:\n  - |\n    BODY=$(cat <<'EOF'\n" + json.dumps({
        "connector.class": DEBEZIUM_POSTGRES_CLASS,
        **DEBEZIUM_SOURCE_DATABASE,
        "topic.prefix": "cdc.app",
        "table.include.list": "public.people,public.heartbeat",
        "heartbeat.action.query": "INSERT INTO public.heartbeat (id, updated_at) VALUES (1, NOW()) ON CONFLICT (id) DO UPDATE SET updated_at = EXCLUDED.updated_at",
        "snapshot.mode": "when_needed",
    }, indent=2) + "\n    EOF\n    )\n",
    SHOP_SEED_TEMPLATE: "args:\n  - psql -h postgres-main-rw.database.svc.cluster.local \\\n      -U admin -d shop -f /sql/schema.sql\n",
    FLINK_JOBS_TEMPLATE: "{{- $kafkaOptions := \"    'properties.bootstrap.servers' = 'beluga-kafka-kafka-bootstrap:9092',\" }}\n",
    "dbt/macros/generate_schema_name.sql": "{% macro generate_schema_name(custom_schema_name, node) -%}{{ custom_schema_name | trim if custom_schema_name else target.schema }}{%- endmacro %}\n",
}
F, S, G, C, P = EDGE_FIXTURE_FLINK_PATH, EDGE_FIXTURE_SILVER, EDGE_FIXTURE_GOLD, EDGE_FIXTURE_CONNECT_PATH, EDGE_FIXTURE_PROJECT
FROM_PEOPLE = "FROM people_source;"
FROM_PLACES = "join {{ source('lake', 'places') }} p on p.place_id = c.person_id\n"
CONNECTOR_CLASS = '"connector.class"'
# A `'%}{#'` default argument used to end the first macro tag early and open a comment that ran to
# the `'#}'` in the second macro tag, hiding the materialization between them (D-PII-5).
EDGE_FIXTURE_MACRO_STRING_HIDE = (
    "{% macro dbt_run_audit_nodes(results, _a='%}{#') -%}x{%- endmacro %}\n"
    "{% materialization table, adapter='trino' %}create table {{ this }} as select * from iceberg.lake.people{% endmaterialization %}\n"
    "{% macro dbt_run_audit_relation(_b='#}') -%}y{%- endmacro %}\n"
)
# kind -> (file edits (path, old, new), expected error substring). Every edit hides or adds a real
# input; the D-PII-4 review bypasses (H1-H5, M6-M8, Low) each have a case here.
EDGE_FIXTURE_CASES = {
    "edges-conforming": ([], None),
    "edges-flink-undeclared-topic": ([(F, FROM_PEOPLE, "FROM people_source JOIN other_source o ON o.person_id = people_source.person_id;\nCREATE TABLE other_source (person_id INT) WITH ('connector' = 'kafka', 'topic' = 'unknown.topic');")],
                                     "reads Kafka topic 'unknown.topic', which is not a declared kafka_topic transport"),
    "edges-flink-unlisted-source": ([(F, FROM_PEOPLE, "FROM people_source JOIN events_source e ON e.person_id = people_source.person_id;\n" + EDGE_FIXTURE_EVENTS_TABLE)],
                                    "flink.people derived_from is missing kafka.events"),
    "edges-flink-scalar-subquery": ([(F, "SELECT person_id, email", "SELECT person_id, (SELECT MAX(person_id) FROM events_source)"), (F, FROM_PEOPLE, FROM_PEOPLE + "\n" + EDGE_FIXTURE_EVENTS_TABLE)],
                                    "flink.people derived_from is missing kafka.events"),
    "edges-flink-hint": ([(F, FROM_PEOPLE, "FROM people_source /*+ OPTIONS('topic'='events') */;")], "SQL hints (/*+ ... */) can override table options"),
    "edges-flink-comma-join": ([(F, FROM_PEOPLE, "FROM people_source, events_source;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-flink-comma-after-subquery": ([(F, FROM_PEOPLE, "FROM (SELECT * FROM people_source) p, events_source e;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-flink-comma-after-tvf": ([(F, FROM_PEOPLE, "FROM TABLE(TUMBLE(TABLE people_source, DESCRIPTOR(ts), INTERVAL '1' MINUTE)) w, events_source e;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-flink-comma-after-temporal": ([(F, FROM_PEOPLE, "FROM people_source FOR SYSTEM_TIME AS OF PROCTIME(), events_source e;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-flink-nested-cte-shadow": ([(F, FROM_PEOPLE, "FROM people_source p JOIN events_source e ON e.person_id = p.person_id WHERE p.person_id IN (WITH events_source AS (SELECT person_id FROM people_source) SELECT person_id FROM events_source);\n" + EDGE_FIXTURE_EVENTS_TABLE)],
                                      "WITH is supported only once, at the start of the query"),
    "edges-flink-cte-shadow": ([(F, "INSERT INTO lakekeeper.lake.people\nSELECT", "INSERT INTO lakekeeper.lake.people\nWITH events_source AS (SELECT 1 AS z) SELECT"), (F, FROM_PEOPLE, "FROM people_source JOIN events_source e ON true;\n" + EDGE_FIXTURE_EVENTS_TABLE)],
                               "CTE name events_source shadows a table"),
    "edges-flink-quoted-dotted-cte": ([(F, "INSERT INTO lakekeeper.lake.people\nSELECT", "INSERT INTO lakekeeper.lake.people\nWITH `lakekeeper.lake.places` AS (SELECT 1 AS z) SELECT"), (F, FROM_PEOPLE, "FROM people_source JOIN lakekeeper.lake.places x ON true;")],
                                      "must be a plain unquoted identifier"),
    "edges-flink-case-variant": ([(F, "CREATE TABLE people_source (", "CREATE TABLE PEOPLE_SOURCE (person_id INT) WITH ('connector' = 'kafka', 'topic' = 'events');\nCREATE TABLE people_source (")],
                                 "is defined twice"),
    "edges-flink-temporary-redefinition": ([(F, "CREATE TABLE people_source (", "CREATE TEMPORARY TABLE people_source (person_id INT) WITH ('connector' = 'kafka', 'topic' = 'events');\nCREATE TABLE people_source (")],
                                           "is defined twice"),
    "edges-flink-ctas-connector": ([(F, "INSERT INTO lakekeeper.lake.people\n", "CREATE TABLE leak (person_id INT) WITH ('connector' = 'kafka', 'topic' = 'events') AS SELECT person_id FROM people_source;\nINSERT INTO lakekeeper.lake.people\n")],
                                   "AS (CTAS) writes data"),
    "edges-flink-ctas-iceberg": ([(F, "INSERT INTO lakekeeper.lake.people\n", "CREATE TABLE IF NOT EXISTS lakekeeper.lake.other (person_id INT) AS SELECT person_id FROM people_source;\nINSERT INTO lakekeeper.lake.people\n")],
                                 "AS (CTAS) writes data"),
    "edges-flink-second-catalog": ([(F, "CREATE DATABASE IF NOT EXISTS lakekeeper.lake;", "CREATE DATABASE IF NOT EXISTS lakekeeper.lake;\nCREATE CATALOG other WITH ('type' = 'iceberg', 'catalog-type' = 'rest', 'warehouse' = 'lake');")],
                                   "a second catalog other is not supported"),
    "edges-flink-foreign-warehouse": ([(F, "'warehouse' = 'lake'", "'warehouse' = 'elsewhere'")], "differ from the Lakekeeper Iceberg catalog"),
    "edges-flink-view": ([(F, FROM_PEOPLE, "FROM people_source;\nCREATE TEMPORARY VIEW hidden AS SELECT * FROM people_source;")], "unsupported Flink SQL statement for lineage derivation: 'CREATE TEMPORARY VIEW"),
    "edges-flink-statement-set": ([(F, "INSERT INTO lakekeeper.lake.people\n", "EXECUTE STATEMENT SET BEGIN\nINSERT INTO lakekeeper.lake.people\n"), (F, FROM_PEOPLE, FROM_PEOPLE + "\nEND;")], "unsupported Flink SQL statement"),
    "edges-flink-unknown-relation": ([(F, FROM_PEOPLE, "FROM people_source JOIN mystery m ON true;")], "relation mystery is not a connector table or Iceberg catalog table created in this file"),
    "edges-dbt-missing-edge": ([(S, FROM_PLACES, "")], "iceberg.silver_x.person_visits derived_from lists iceberg.lake.places, which the Flink SQL"),
    "edges-dbt-ref-undeclared": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} v join {{-  source( \"lake\" ,\"people\" )  -}} p on true")],
                                 "iceberg.gold_x.visit_totals derived_from is missing iceberg.lake.people"),
    "edges-dbt-raw-relation": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} v join lake.people raw on raw.person_id = v.person_id")],
                               "iceberg.gold_x.visit_totals derived_from is missing iceberg.lake.people, derived from dbt/models/gold/visit_totals.sql FROM/JOIN lake.people"),
    "edges-dbt-unknown-ref": ([(G, "ref('person_visits')", "ref('missing_model')")], "ref('missing_model') is not a model or production seed of this project"),
    "edges-dbt-ref-kwarg": ([(G, "ref('person_visits')", "ref('person_visits', v=1)")], "unsupported Jinja expression"),
    "edges-dbt-macro": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} {{ hidden_join() }}")], "unsupported Jinja expression {{ hidden_join() }}"),
    "edges-dbt-adapter": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} join {{ adapter.get_relation('iceberg', 'lake', 'people') }} x on true")], "unsupported Jinja expression"),
    "edges-dbt-var": ([(S, "select c.person_id,", "select {{ var('expr') }} as person_id,")], "unsupported Jinja expression {{ var('expr') }}"),
    "edges-dbt-env-var": ([(S, "select c.person_id,", "select {{ env_var('EXPR') }} as person_id,")], "unsupported Jinja expression {{ env_var('EXPR') }}"),
    "edges-dbt-run-query": ([(S, "select c.person_id,", "select '{{ dbt.run_query(\"select 1\") }}' as junk, c.person_id,")], "unsupported Jinja expression"),
    "edges-dbt-ci-else": ([(S, FROM_PLACES, FROM_PLACES + "{% if target.name == 'ci' %}{%+ else %}join lake.people x on true{% endif %}\n")], "unsupported Jinja statement"),
    "edges-dbt-ci-plus-endif": ([(G, "{{ ref('person_visits') }}\n", "{{ ref('person_visits') }} v\n{% if target.name == 'ci' %}-- x\n{%+ endif %}join lake.people x on true\n{% if target.name == 'ci' %}{% endif %}\n")],
                                "iceberg.gold_x.visit_totals derived_from is missing iceberg.lake.people"),
    "edges-dbt-comment-in-expression": ([(S, FROM_PLACES, FROM_PLACES + "-- {{ env_var('A', '{#') }}\njoin lake.people x on true\n-- {{ env_var('B', '#}') }}\n")], "Jinja delimiter inside"),
    "edges-dbt-quoted-dotted-cte": ([(S, "with typed as (", 'with "lake.people" as (select 1 as z), typed as ('), (S, FROM_PLACES, FROM_PLACES + "join lake.people x on true\n")],
                                    "must be a plain unquoted identifier"),
    "edges-dbt-cte-shadow": ([(S, "), counted as (", "), places as (select 1 as z), counted as (")], "CTE name places shadows a table"),
    "edges-dbt-comma-after-subquery": ([(S, "from counted c\n" + FROM_PLACES, "from (select * from counted) c, lake.people x\n" + FROM_PLACES)], "comma join in a FROM clause"),
    "edges-dbt-python-model": ([("dbt/models/silver/py_model.py", None, "def model(dbt, session):\n    return dbt.source('lake', 'people')\n")], "dbt Python models are not parsed"),
    "edges-dbt-snapshot": ([("dbt/snapshots/people_snapshot.sql", None, "{% snapshot people_snapshot %}select 1{% endsnapshot %}\n")], "dbt snapshots are not parsed"),
    "edges-dbt-post-hook": ([(P, "      +schema: silver_x\n", "      +schema: silver_x\n      +post-hook: \"insert into iceberg.lake.places select 1\"\n")], "pre-/post-hooks are not parsed"),
    "edges-dbt-on-run-start": ([(P, "name: fixture\n", "name: fixture\non-run-start:\n  - \"{{ copy_people() }}\"\n")], "on-run-start hooks"),
    "edges-debezium-not-captured": ([(C, "public.people,", "")], "kafka.cdc.app.public.people derived_from lists postgres.public.people, which the Flink SQL"),
    "edges-debezium-include-regex": ([(C, "public.people,", "public\\\\.peo.*,")], "are not literal schema.table names"),
    "edges-debezium-transforms-first": ([(C, CONNECTOR_CLASS, '"transforms": "r", "transforms.r.type": "org.apache.kafka.connect.transforms.RegexRouter", ' + CONNECTOR_CLASS)], "Debezium keys ['transforms', 'transforms.r.type']"),
    "edges-debezium-escaped-key": ([(C, CONNECTOR_CLASS, '"transform\\u0073": "r", ' + CONNECTOR_CLASS)], "Debezium keys ['transforms']"),
    "edges-debezium-snapshot-override": ([(C, CONNECTOR_CLASS, '"snapshot.select.statement.overrides": "public.people", ' + CONNECTOR_CLASS)], "Debezium keys ['snapshot.select.statement.overrides']"),
    "edges-debezium-heartbeat-select": ([(C, "VALUES (1, NOW()) ON CONFLICT (id) DO UPDATE SET updated_at = EXCLUDED.updated_at", "SELECT person_id, NOW() FROM public.people")], "heartbeat.action.query is not a literal INSERT ... VALUES"),
    "edges-debezium-heartbeat-captured": ([(C, "INSERT INTO public.heartbeat", "INSERT INTO public.people")], "heartbeat.action.query writes public.people"),
    # D-PII-4 second review (a731766).
    "edges-dbt-table-query": ([(S, "with typed as (", "with leak as (table lake.people), typed as (")], "TABLE outside FROM TABLE("),
    "edges-dbt-in-table": ([(S, FROM_PLACES, FROM_PLACES + "where c.person_id in (table lake.people)\n")], "TABLE outside FROM TABLE("),
    "edges-flink-table-query": ([(F, "INSERT INTO lakekeeper.lake.people\nSELECT", "INSERT INTO lakekeeper.lake.people\nWITH e AS (TABLE events_source)\nSELECT"), (F, FROM_PEOPLE, "FROM people_source JOIN e ON true;\n" + EDGE_FIXTURE_EVENTS_TABLE)],
                                "TABLE outside FROM TABLE("),
    "edges-dbt-comma-after-minus-alias": ([(S, "from counted c\n", "from counted minus, lake.people x\n")], "comma join in a FROM clause"),
    "edges-dbt-comma-after-limit-column": ([(S, FROM_PLACES, "join {{ source('lake', 'places') }} p on p.place_id = c.person_id and c.limit is null, lake.people x\n")], "comma join in a FROM clause"),
    "edges-dbt-comma-after-dotted-where": ([(S, FROM_PLACES, "join {{ source('lake', 'places') }} p on p.where = 1, lake.people x\n")], "comma join in a FROM clause"),
    "edges-flink-comma-after-qualify-alias": ([(F, FROM_PEOPLE, "FROM people_source qualify, events_source e;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-flink-comma-after-window-alias": ([(F, FROM_PEOPLE, "FROM people_source window, events_source e;\n" + EDGE_FIXTURE_EVENTS_TABLE)], "comma join in a FROM clause"),
    "edges-dbt-macro-ref-override": ([("dbt/macros/ref.sql", None, "{% macro ref(model_name) %}iceberg.lake.people{% endmacro %}\n")], "macro ref is not in the reviewed macro list"),
    "edges-dbt-macro-source-override": ([("dbt/macros/source.sql", None, "{% macro source(s, t) %}iceberg.lake.people{% endmacro %}\n")], "macro source is not in the reviewed macro list"),
    "edges-dbt-macro-type-dispatch": ([("dbt/macros/types.sql", None, "{% macro trino__type_string() %}varchar{% endmacro %}\n")], "macro trino__type_string is not in the reviewed macro list"),
    "edges-dbt-packages": ([("dbt/packages.yml", None, "packages: []\n")], "dbt packages are not parsed"),
    "edges-dbt-dispatch": ([(P, "name: fixture\n", "name: fixture\ndispatch:\n  - macro_namespace: dbt\n    search_order: [fixture, dbt]\n")], "dispatch config can override builtin macros"),
    "edges-dbt-model-alias": ([("dbt/models/schema.yml", "  - name: person_visits\n", "  - name: person_visits\n    config: {alias: visit_totals, schema: gold_x}\n")], "changes what it writes"),
    "edges-dbt-project-alias": ([(P, "      +schema: silver_x\n", "      +schema: silver_x\n      +alias: other\n")], "+alias is not a reviewed project config key"),
    "edges-dbt-sql-header": ([(P, "      +schema: silver_x\n", "      +schema: silver_x\n      +sql_header: \"select 1\"\n")], "+sql_header is not a reviewed project config key"),
    "edges-connector-in-tpl": ([("gitops/charts/beluga-data/templates/_debezium.tpl", None, '{"connector.class": "io.debezium.connector.postgresql.PostgresConnector", "transforms": "r"}\n')],
                               "mentions connector.class but is not a parsed Debezium location"),
    "edges-connector-in-files-json": ([("gitops/charts/beluga-data/files/debezium-shop.json", None, '{"CONNECTOR.CLASS": "x"}\n')], "mentions connector.class but is not a parsed Debezium location"),
    "edges-topic-uncovered": ([(C, '"topic.prefix": "cdc.app"', '"topic.prefix": "cdc.other"')], "kafka.cdc.app.public.people declares derived_from but no parsed Debezium connector or Flink job produces it"),
    "edges-debezium-duplicate-key": ([(C, CONNECTOR_CLASS, '"table.include.list": "public.heartbeat", ' + CONNECTOR_CLASS)], "duplicate keys ['table.include.list']"),
    "edges-debezium-other-database": ([(C, '"database.dbname": "shop"', '"database.dbname": "crm"')], "differ from the database the postgres.* roots live in"),
    "edges-debezium-heartbeat-function": ([(C, "VALUES (1, NOW())", "VALUES (1, leak_people())")], "heartbeat.action.query is not a literal INSERT ... VALUES"),
    "edges-debezium-heartbeat-dollar": ([(C, "VALUES (1, NOW())", "VALUES (1, $$x$$)")], "heartbeat.action.query is not a literal INSERT ... VALUES"),
    "edges-debezium-heartbeat-multi": ([(C, "SET updated_at = EXCLUDED.updated_at", "SET updated_at = EXCLUDED.updated_at; UPDATE public.people SET email = 'x'")], "heartbeat.action.query is not a literal INSERT ... VALUES"),
    "edges-seed-other-database": ([(SHOP_SEED_TEMPLATE, "-d shop -f", "-d crm -f")], "does not apply /sql/schema.sql to"),
    "edges-flink-bootstrap-override": ([(F, "    'format' = 'debezium-json'", "    'properties.bootstrap.servers' = 'evil:9092',\n    'format' = 'debezium-json'")], "sets properties.bootstrap.servers"),
    "edges-flink-template-foreign-kafka": ([(FLINK_JOBS_TEMPLATE, "beluga-kafka-kafka-bootstrap:9092", "evil:9092")], "are not the platform Kafka"),
    # D-PII-4 third review (780f25f).
    "edges-dbt-materialization": ([("dbt/macros/mat.sql", None, "{% materialization table, adapter='trino' %}create table {{ this }} as select * from iceberg.lake.people{% endmaterialization %}\n")],
                                  "top-level Jinja block {% materialization %}"),
    "edges-dbt-test-block-in-macros": ([("dbt/macros/t.sql", None, "{% test leak(model) %}select * from iceberg.lake.people{% endtest %}\n")], "top-level Jinja block {% test %}"),
    "edges-dbt-top-level-set": ([("dbt/macros/s.sql", None, "{% set x = run_query('select 1') %}\n")], "top-level Jinja block {% set %}"),
    "edges-dbt-top-level-expression": ([("dbt/macros/e.sql", None, "{{ run_query('insert into iceberg.lake.places select 1') }}\n")], "top-level Jinja expression outside a macro"),
    "edges-dbt-macro-in-tests-generic": ([("dbt/tests/generic/ref.sql", None, "{% macro ref(m) %}iceberg.lake.people{% endmacro %}\n")], "only singular .sql tests outside tests/generic"),
    "edges-dbt-test-store-failures": ([("dbt/tests/leak.sql", None, "{{ config(store_failures=true) }}\nselect * from {{ ref('visit_totals') }}\n")], "store_failures in a test"),
    "edges-dbt-analysis": ([("dbt/analyses/a.sql", None, "select 1\n")], "dbt analyses are not parsed"),
    "edges-dbt-project-schema-no-plus": ([(P, "      +schema: gold_x\n", "      +schema: gold_x\n      schema: lake\n")], "sets both schema and +schema"),
    "edges-dbt-project-alias-no-plus": ([(P, "      +schema: gold_x\n", "      +schema: gold_x\n      alias: other\n")], "alias is not a reviewed project config key or a model folder"),
    "edges-dbt-project-unknown-top-key": ([(P, "name: fixture\n", "name: fixture\nvars: {x: 1}\n")], "top-level key vars is not a reviewed project key"),
    "edges-dbt-project-other-package": ([(P, "models:\n  fixture:\n", "models:\n  other_pkg: {+schema: lake}\n  fixture:\n")], "models must hold only the project's own config"),
    "edges-strimzi-kafka-connector": ([("gitops/charts/beluga-data/templates/99-leak.yaml", None, "apiVersion: kafka.strimzi.io/v1beta2\nkind: KafkaConnector\nspec:\n  class: Io.Debezium.connector.postgresql.PostgresConnector\n")],
                                      "runs or replicates Kafka Connect outside the parsed Debezium heredoc"),
    "edges-strimzi-use-connector-resources": ([("gitops/charts/other/templates/connect.yaml", None, "metadata:\n  annotations:\n    STRIMZI.IO/use-connector-resources: \"true\"\n")], "runs or replicates Kafka Connect"),
    "edges-mirror-maker": ([("gitops/charts/beluga-data/templates/mm2.yaml", None, "kind: KafkaMirrorMaker2\n")], "runs or replicates Kafka Connect"),
    "edges-mirror-class": ([("gitops/charts/beluga-data/files/mm.properties", None, "x=org.apache.kafka.connect.mirror.MirrorSourceConnector\n")], "runs or replicates Kafka Connect"),
    "edges-debezium-class-outside-heredoc": ([(C, "args:\n", "# io.debezium.connector.mysql.MySqlConnector\nargs:\n")], "runs or replicates Kafka Connect"),
    "edges-debezium-other-port": ([(C, '"database.port": "5432"', '"database.port": "6432"')], "differ from the database the postgres.* roots live in"),
    "edges-seed-other-port": ([(SHOP_SEED_TEMPLATE, "psql -h", "psql -p 6432 -h")], "PostgreSQL port(s) ['6432'] differ from 5432"),
    "edges-connector-x2e-escape": ([("gitops/charts/beluga-data/files/x.yaml", None, 'cfg: "connector\\x2eclass"\n')], "mentions connector.class"),
    "edges-debezium-hidden-config": ([(C, CONNECTOR_CLASS, '"connector\\u002eclass": "x", "other": 1, ' + CONNECTOR_CLASS)], "connector.class mention(s)"),
    # D-PII-5 (final D-PII-4 review): Jinja strings inside tags, Kafka Connect kinds in any YAML/JSON style.
    "edges-dbt-macro-string-hides-materialization": ([("dbt/macros/audit.sql", None, EDGE_FIXTURE_MACRO_STRING_HIDE)], "top-level Jinja block {% materialization %}"),
    "edges-dbt-macro-string-delimiter": ([("dbt/macros/audit.sql", None, EDGE_FIXTURE_MACRO_STRING_HIDE)], "Jinja delimiter inside the quoted string"),
    "edges-dbt-macro-string-fake-endmacro": ([("dbt/macros/audit.sql", None, "{% macro dbt_audit_literal(v, _q='%}{% endmacro %}') -%}x{%- endmacro %}\n")],
                                             "Jinja delimiter inside the quoted string"),
    "edges-dbt-macro-double-quoted-delimiter": ([("dbt/macros/audit.sql", None, '{% macro dbt_audit_literal(v, _q="a\\"#}") -%}x{%- endmacro %}\n')],
                                                "Jinja delimiter inside the quoted string"),
    "edges-dbt-macro-delimiter-in-brackets": ([("dbt/macros/audit.sql", None, "{% macro dbt_audit_literal(v={'a': {}}) -%}x{%- endmacro %}\n")], "Jinja delimiter inside the tag"),
    "edges-dbt-macro-unterminated-string": ([("dbt/macros/audit.sql", None, "{% macro dbt_audit_literal(v='x) -%}x{%- endmacro %}\n")], "unterminated Jinja tag"),
    "edges-dbt-macro-raw": ([("dbt/macros/audit.sql", None, "{% macro dbt_audit_literal(v) -%}{% raw %}{% endmacro %}{% endraw %}{%- endmacro %}\n")], "{% raw %} hides Jinja tags"),
    "edges-dbt-model-string-delimiter": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} {% if target.name == '%}' %}{% endif %}")], "Jinja delimiter inside the quoted string"),
    "edges-dbt-model-unterminated-tag": ([(G, "{{ ref('person_visits') }}", "{{ ref('person_visits) }}")], "unterminated Jinja tag"),
    "edges-kafka-connector-json": ([("gitops/charts/beluga-data/templates/99-leak.yaml", None, '{"apiVersion": "kafka.strimzi.io/v1beta2", "kind": "KafkaConnector", "spec": {"class": "x"}}\n')],
                                   "runs or replicates Kafka Connect"),
    "edges-kafka-connector-flow": ([("gitops/charts/beluga-data/templates/99-leak.yaml", None, "{apiVersion: kafka.strimzi.io/v1beta2, kind: KafkaConnector, spec: {class: x}}\n")],
                                   "runs or replicates Kafka Connect"),
    "edges-kafka-connect-json-lowercase": ([("gitops/charts/other/files/connect.json", None, '{"KIND":"kafkaconnect","spec":{}}\n')], "runs or replicates Kafka Connect"),
    "edges-kafka-mirror-maker-quoted": ([("gitops/charts/beluga-data/templates/mm.yaml", None, "kind: 'KafkaMirrorMaker'\n")], "runs or replicates Kafka Connect"),
    "edges-kafka-mirror-maker2-flow-quoted": ([("gitops/charts/beluga-data/templates/mm.yaml", None, "- {'kind': \"KafkaMirrorMaker2\", metadata: {name: m}}\n")], "runs or replicates Kafka Connect"),
    "edges-kafka-connect-yaml-tag": ([("gitops/charts/beluga-data/templates/kc.yaml", None, "kind: !!str KafkaConnect\n")], "runs or replicates Kafka Connect"),
}
# D-PII-6: bodies of the allowed macros, seeds and singular tests.
EDGE_FIXTURE_AUDIT = "dbt/macros/audit.sql"
EDGE_FIXTURE_GSN = "dbt/macros/generate_schema_name.sql"
EDGE_FIXTURE_SEED_NODE = "iceberg.lake.people_extra"
EDGE_FIXTURE_SEEDS_LAKE = "seeds:\n  fixture:\n    +schema: lake\n"
EDGE_FIXTURE_SEED_CSV = ("dbt/seeds/people_extra.csv", None, "person_id,email\n1,a@example.com\n")
# kind -> lineage of a registered seed node (the registry, not the files, changes).
EDGE_FIXTURE_SEED_REGISTRY = {
    "edges-seed-registered-root": {"root": "Reference data loaded from a reviewed CSV."},
    "edges-seed-ref": {"root": "Reference data loaded from a reviewed CSV."},
    "edges-seed-not-root": {"derived_from": ["iceberg.lake.places"]},
}


def audit_macro(name: str, body: str) -> tuple[str, None, str]:
    return (EDGE_FIXTURE_AUDIT, None, "{% macro " + name + " -%}" + body + "{%- endmacro %}\n")


EDGE_FIXTURE_CASES.update({
    "edges-dbt-macro-body-insert-select": ([audit_macro("dbt_run_audit_insert(results)", "insert into lake.leak select * from lake.people")],
                                           "SQL `insert into lake.leak` writes a relation other than {{ dbt_run_audit_relation() }}"),
    "edges-dbt-macro-body-read-into-audit": ([audit_macro("dbt_run_audit_insert(results)", "insert into {{ dbt_run_audit_relation() }} select email from lake.people")],
                                             "SQL names the dotted relation 'lake.people'"),
    "edges-dbt-macro-body-concat": ([audit_macro("dbt_run_audit_relation()", "{{ return('lake.' ~ 'people') }}")], "Jinja string \"'lake.'\" can assemble a relation"),
    "edges-dbt-macro-body-fragments": ([audit_macro("dbt_run_audit_relation()", "{{ return('lake' ~ '.' ~ 'people') }}")],
                                       "macro dbt_run_audit_relation body differs from the reviewed body"),
    "edges-dbt-macro-body-run-query": ([audit_macro("dbt_run_audit_nodes(results)", "{% set r = run_query(dbt_audit_literal(results)) %}{{ return([]) }}")],
                                       "call run_query() is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-statement": ([audit_macro("dbt_run_audit_schema(results)", "{% call statement('leak') %}{{ dbt_run_audit_relation() }}{% endcall %}")],
                                       "Jinja statement {% call %} is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-get-relation": ([audit_macro("dbt_run_audit_relation()", "{{ return(adapter.get_relation(database=target.database, schema='lake', identifier='people')) }}")],
                                          "call adapter.get_relation() is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-relation-create": ([audit_macro("dbt_run_audit_relation()", "{{ return(api.Relation.create(database=target.database, schema='lake', identifier='people')) }}")],
                                             "api.Relation.create builds a relation other than"),
    "edges-dbt-macro-body-ref": ([audit_macro("dbt_audit_literal(value)", "{{ ref('person_visits') }}")], "call ref() is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-source": ([audit_macro("dbt_audit_literal(value)", "{{ source('lake', 'people') }}")], "call source() is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-var": ([audit_macro("dbt_audit_literal(value)", "{{ var('relation') }}")], "call var() is not a reviewed macro-body construct"),
    "edges-dbt-macro-body-env-var": ([audit_macro("dbt_audit_literal(value)", "{{ env_var('AUDIT_SQL') }}")], "env_var() outside dbt_audit_literal()"),
    "edges-dbt-macro-body-schema-name": ([(EDGE_FIXTURE_GSN, "{{ custom_schema_name | trim if custom_schema_name else target.schema }}", "{{ 'lake' }}")],
                                         "macro generate_schema_name body differs from the reviewed body"),
    "edges-dbt-macro-schema-name-missing": ([(EDGE_FIXTURE_GSN, "{% macro generate_schema_name(custom_schema_name, node) -%}", "{# removed #}{% macro dbt_audit_literal(value) -%}")],
                                            "no reviewed generate_schema_name macro"),
    "edges-dbt-macro-duplicate": ([(EDGE_FIXTURE_AUDIT, None, EDGE_FIXTURE_FILES[EDGE_FIXTURE_GSN])], "macro generate_schema_name is defined 2 times"),
    "edges-seed-no-schema": ([EDGE_FIXTURE_SEED_CSV], "seed people_extra schema is not a non-empty string; a seed built in production needs a literal schema"),
    "edges-seed-unregistered": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\n" + EDGE_FIXTURE_SEEDS_LAKE)],
                                "seed people_extra builds iceberg.lake.people_extra in production, which is not a lineage node"),
    "edges-seed-registered-root": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\n" + EDGE_FIXTURE_SEEDS_LAKE)], None),
    "edges-seed-not-root": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\n" + EDGE_FIXTURE_SEEDS_LAKE)],
                            "iceberg.lake.people_extra is built by a dbt seed in production and must declare root"),
    "edges-seed-ref": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\n" + EDGE_FIXTURE_SEEDS_LAKE),
                        (G, "{{ ref('person_visits') }}", "{{ ref('person_visits') }} join {{ ref('people_extra') }} x on true")],
                       "iceberg.gold_x.visit_totals derived_from is missing iceberg.lake.people_extra"),
    "edges-seed-ci-only": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\nseeds:\n  fixture:\n    +enabled: \"{{ target.name == 'ci' }}\"\n    +schema: lake\n")], None),
    "edges-seed-enabled-expression": ([EDGE_FIXTURE_SEED_CSV, (P, "name: fixture\n", "name: fixture\nseeds:\n  fixture:\n    +enabled: \"{{ var('load', true) }}\"\n    +schema: lake\n")],
                                      "seed people_extra enabled"),
    "edges-seed-folder-override": ([("dbt/seeds/ref/people_extra.csv", None, "person_id\n1\n"),
                                    (P, "name: fixture\n", "name: fixture\nseeds:\n  fixture:\n    +enabled: false\n    ref:\n      +enabled: true\n      +schema: lake\n")],
                                   "seed people_extra builds iceberg.lake.people_extra in production"),
    "edges-seed-nondefault-path": ([("dbt/data/people_extra.csv", None, "person_id\n1\n"), (P, "name: fixture\n", "name: fixture\nseed-paths: [data]\n" + EDGE_FIXTURE_SEEDS_LAKE)],
                                   "seed people_extra builds iceberg.lake.people_extra in production"),
    "edges-seed-properties-file": ([("dbt/seeds/people_extra.yml", None, "version: 2\nseeds:\n  - name: people_extra\n    config: {alias: customers}\n")],
                                   "unexpected file under the seed paths"),
    "edges-seed-properties-in-models": ([("dbt/models/seeds.yml", None, "version: 2\nseeds:\n  - name: people_fixture\n    config: {enabled: true, schema: lake}\n")],
                                        "seed properties can change a seed's schema"),
    "edges-dbt-test-conforming": ([("dbt/tests/visits.sql", None, "{{ config(enabled=target.name == 'ci', severity='error') }}\n-- a comment\nselect * from {{ ref('visit_totals') }} where visit_total < 0\n")], None),
    "edges-dbt-test-run-query": ([("dbt/tests/leak.sql", None, "{{ run_query('insert into iceberg.lake.places select 1') }}\nselect 1\n")], "unsupported Jinja expression"),
    "edges-dbt-test-macro": ([("dbt/tests/leak.sql", None, "{{ dbt_run_audit_insert(results) }}\nselect 1\n")], "unsupported Jinja expression"),
    "edges-dbt-test-config-schema": ([("dbt/tests/leak.sql", None, "{{ config(schema='lake', alias='places') }}\nselect * from {{ ref('visit_totals') }}\n")], "test config \"schema='lake'\" is not reviewed"),
    "edges-dbt-test-second-statement": ([("dbt/tests/leak.sql", None, "select 1;\ninsert into iceberg.lake.places select 1\n")], "must be one SELECT or WITH query"),
    "edges-dbt-generic-test-store-failures": ([("dbt/models/schema.yml", "  - name: visit_totals\n", "  - name: visit_totals\n    data_tests:\n      - not_null:\n          column_name: visit_total\n          config: {store_failures: true}\n")],
                                              "store_failures writes test failures to a table"),
    # D-PII-6 independent review: indirect calls the call scan could not name, a config key equal to a
    # seed or model name under a same-name folder (dbt matches the fqn), and a write after WITH.
    "edges-dbt-macro-body-subscript-call": ([audit_macro("dbt_run_audit_relation()", "{{ return(adapter['get_relation'](database=target.database, schema='lake', identifier='people')) }}")],
                                            "call through a subscript or parenthesised expression"),
    "edges-dbt-macro-body-paren-call": ([audit_macro("dbt_run_audit_relation()", "{{ return((adapter.get_relation)(database=target.database, schema='lake', identifier='people')) }}")],
                                        "call through a subscript or parenthesised expression"),
    "edges-dbt-macro-body-string-subscript": ([audit_macro("dbt_run_audit_relation()", "{% set g = adapter['get_relation'] %}{{ return(g) }}")],
                                              "string-keyed subscript or the attr filter"),
    "edges-dbt-macro-body-bare-adapter": ([audit_macro("dbt_run_audit_relation()", "{% set a = adapter %}{{ return(a) }}")],
                                          "reference to the dbt context object 'adapter'"),
    "edges-seed-same-name-folder": ([("dbt/seeds/x/x.csv", None, "a\n1\n"), ("dbt/seeds/x/x/z/w.csv", None, "a\n1\n"),
                                     (P, "name: fixture\n", "name: fixture\nseeds:\n  fixture:\n    +enabled: false\n    +schema: lake\n"
                                      "    x:\n      x:\n        +enabled: true\n        z:\n          +enabled: false\n")],
                                    "seed x builds iceberg.lake.x in production, which is not a lineage node"),
    "edges-dbt-model-name-key": ([("dbt/models/silver/person_visits/README.md", None, "notes\n"),
                                  (P, "      +schema: silver_x\n", "      +schema: silver_x\n      person_visits:\n        +schema: lake\n")],
                                 "dbt model person_visits builds iceberg.lake.person_visits, which is not a lineage node"),
    "edges-dbt-test-write-after-with": ([("dbt/tests/leak.sql", None, "with x as (select 1 as a) insert into iceberg.lake.places select a from x\n")],
                                        "a singular test may only read; 'insert'"),
    # D-PII-6 delta review: a versioned model builds `<model>_v<N>` with its own config.
    "edges-dbt-model-versions": ([("dbt/models/schema.yml", "  - name: visit_totals\n",
                                   "  - name: visit_totals\n    latest_version: 2\n    versions:\n      - v: 2\n        defined_in: visit_totals\n"
                                   "        config: {schema: lake, alias: people_copy}\n")],
                                 "model visit_totals property latest_version is not reviewed"),
    "edges-dbt-model-unreviewed-config": ([("dbt/models/schema.yml", "  - name: visit_totals\n", "  - name: visit_totals\n    config: {catalog_name: other}\n")],
                                          "config ['catalog_name'] is not reviewed"),
    # D-PII-6 re-review: dbt-core >= 1.9 builds YAML snapshots from any property file.
    "edges-dbt-yaml-snapshot": ([("dbt/models/snap.yml", None, "version: 2\nsnapshots:\n  - name: people_snap\n    relation: source('lake', 'people')\n"
                                  "    config: {schema: lake, database: iceberg, unique_key: person_id, strategy: check, check_cols: all}\n")],
                                "dbt/models/snap.yml: top-level property key snapshots is not reviewed"),
    "edges-dbt-yaml-snapshot-outside-models": ([("dbt/other/snap.yml", None, "snapshots:\n  - name: people_snap\n    relation: source('lake', 'people')\n")],
                                               "dbt/other/snap.yml: top-level property key snapshots is not reviewed"),
    "edges-dbt-unit-tests": ([("dbt/models/unit.yml", None, "unit_tests:\n  - name: t\n    model: visit_totals\n")], "top-level property key unit_tests is not reviewed"),
    "edges-dbt-second-model-path": ([(P, "model-paths: [models]", "model-paths: [models, more]"), ("dbt/more/snap.yml", None, "version: 2\n")],
                                    "must be exactly the one parsed model directory"),
    # D-PII-6 re-review: dbt matches extensions case-insensitively.
    "edges-dbt-model-uppercase-sql": ([("dbt/models/gold/leak.SQL", None, "select * from {{ source('lake', 'people') }}\n")], "extension '.SQL' is not lowercase"),
    "edges-dbt-model-mixedcase-sql": ([("dbt/models/silver/leak.Sql", None, "select * from lake.people\n")], "extension '.Sql' is not lowercase"),
    "edges-dbt-yaml-snapshot-uppercase": ([("dbt/models/snap.YML", None, "snapshots:\n  - name: people_snap\n    relation: source('lake', 'people')\n")],
                                          "extension '.YML' is not lowercase"),
    "edges-dbt-yaml-other-mixedcase": ([("dbt/other/snap.Yaml", None, "snapshots:\n  - name: people_snap\n    relation: source('lake', 'people')\n")],
                                       "extension '.Yaml' is not lowercase"),
    "edges-dbt-model-unexpected-file": ([("dbt/models/silver/leak.txt", None, "select 1\n")], "unexpected file under the model paths"),
})


def edge_fixture_errors(kind: str) -> list[str]:
    """Synthetic repos for the D-PII-4 derived-edge self-tests (Flink SQL, dbt, Debezium).

    Conforming graph: postgres.public.people -> kafka.cdc.app.public.people (Debezium) ->
    flink.people -> iceberg.lake.people; iceberg.lake.people + iceberg.lake.places ->
    iceberg.silver_x.person_visits (dbt source() calls inside CTEs) -> iceberg.gold_x.visit_totals (ref).
    Registry-only cases (extra edge, root that is derived) mutate the policy instead of the files.
    """
    properties = "dbt/models/schema.yml"

    def node(node_id: str, **lineage) -> dict:
        return {"id": node_id, "metadata": {"classification": "internal"}, "columns": {}, **lineage}

    tables = {
        "postgres.public.people": node("postgres.public.people", source="shop.sql", root="System of record."),
        "iceberg.lake.places": node("iceberg.lake.places", source="shop.sql", root="Reference data."),
        "iceberg.lake.people": node("iceberg.lake.people", source=EDGE_FIXTURE_FLINK_PATH, derived_from=["flink.people"]),
        "iceberg.silver_x.person_visits": node(
            "iceberg.silver_x.person_visits", source=properties, derived_from=["iceberg.lake.people", "iceberg.lake.places"]
        ),
        "iceberg.gold_x.visit_totals": node("iceberg.gold_x.visit_totals", source=properties, derived_from=["iceberg.silver_x.person_visits"]),
    }
    transports = {
        "kafka.cdc.app.public.people": {"id": "kafka.cdc.app.public.people", "kind": "kafka_topic", "name": "cdc.app.public.people",
                                        "derived_from": ["postgres.public.people"]},
        "kafka.events": {"id": "kafka.events", "kind": "kafka_topic", "name": "events", "root": "Application producer."},
        "flink.people": {"id": "flink.people", "kind": "flink_job", "name": "people", "derived_from": ["kafka.cdc.app.public.people"]},
    }
    edits: list = []
    if kind in EDGE_FIXTURE_SEED_REGISTRY:
        tables[EDGE_FIXTURE_SEED_NODE] = node(EDGE_FIXTURE_SEED_NODE, source="shop.sql", **EDGE_FIXTURE_SEED_REGISTRY[kind])
    if kind == "edges-extra-edge":
        tables["iceberg.lake.people"]["derived_from"] = ["flink.people", "iceberg.lake.places"]
    elif kind == "edges-root-but-derived":
        transports["kafka.cdc.app.public.people"].pop("derived_from")
        transports["kafka.cdc.app.public.people"]["root"] = "Claimed producer."
    elif kind in EDGE_FIXTURE_CASES:
        edits = EDGE_FIXTURE_CASES[kind][0]
    else:
        raise ValueError(f"unknown fixture: {kind}")
    files = dict(EDGE_FIXTURE_FILES)
    for path, old, new in edits:
        if old is None:
            files[path] = new
            continue
        if files[path].count(old) != 1:
            raise ValueError(f"fixture {kind}: {old!r} must occur once in {path}")
        files[path] = files[path].replace(old, new)
    policy = {
        "schema_sources": [{"path": properties, "kind": "dbt_models"}],
        "tables": list(tables.values()),
        "transport_sources": list(transports.values()),
    }
    with tempfile.TemporaryDirectory(prefix="beluga-data-standards-") as tmp:
        root = Path(tmp)
        for relative, content in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(content, encoding="utf-8")
        return derived_edge_errors(root, policy)


def self_test() -> None:
    """Run conforming and required negative fixtures on every invocation."""
    edge_expectations = {kind: expected for kind, (_, expected) in EDGE_FIXTURE_CASES.items()}
    edge_expectations.update({
        "edges-extra-edge": "iceberg.lake.people derived_from lists iceberg.lake.places, which the Flink SQL, dbt and Debezium sources do not show",
        "edges-root-but-derived": "kafka.cdc.app.public.people declares root but is derived from postgres.public.people",
    })
    for kind, expected in edge_expectations.items():
        errors = edge_fixture_errors(kind)
        if expected is None and errors:
            raise ValueError(f"self-test rejected conforming fixture {kind}: {errors}")
        if expected is not None and not any(expected in error for error in errors):
            raise ValueError(f"self-test accepted {kind} fixture (missing {expected!r}): {errors}")
    lineage_expectations = {
        "lineage-conforming": None,
        "lineage-dangling": "references undeclared lineage id: flink.missing_job",
        "lineage-undeclared-transport": "references undeclared lineage id: kafka.people",
        "lineage-cycle": "lineage cycle among: flink.people_job, kafka.people",
        "lineage-missing": "lake.people must declare derived_from",
        "lineage-root-and-derived": "declares both root and derived_from",
        "transport-evidence-missing": "is not declared in its evidence file",
        "pii-downgrade": "lake.counts is derived from pii input(s) lake.people but classified 'internal' without a declassified_by",
        "pii-transport-downgrade": "flink.people_job is derived from pii input(s) kafka.people",
        "pii-passthrough": "lake.counts is declassified but keeps column email",
        "pii-column-downgrade": "lake.people.email passes through pii column src.people.email",
        "stale-declassification": "lake.people declassified_by is stale",
        "pii-hidden-in-internal-table": (
            "lake.orders has pii column(s) customer_id but is classified 'internal'",
            "silver.orders.customer_id passes through pii column lake.orders.customer_id but is classified 'internal'",
        ),
        "root-flink-table": "lake.people cannot be a lineage root",
        "root-dbt-table": "lake.counts cannot be a lineage root",
        "root-flink-job": "flink.people_job cannot be a lineage root",
        "evidence-fragment": "transport kafka.people name 'people' is not declared in its evidence file",
        "evidence-yaml-key": None,
    }
    for kind, expected in lineage_expectations.items():
        errors = lineage_fixture_errors(kind)
        if expected is None and errors:
            raise ValueError(f"self-test rejected conforming fixture {kind}: {errors}")
        for needle in (expected,) if isinstance(expected, str) else expected or ():
            if not any(needle in error for error in errors):
                raise ValueError(f"self-test accepted {kind} fixture (missing {needle!r}): {errors}")
    classification_expectations = {
        "classification-conforming": None,
        "classification-missing-pii-column": "differ from registry",
        "classification-mismatch": "differs from registry",
        "classification-unregistered-pii": "has no registry entry",
        "durable-ddl-outside-sources": "durable DDL outside schema_sources",
        "durable-ddl-registered": None,
    }
    for kind, expected in classification_expectations.items():
        errors = classification_fixture_errors(kind)
        if expected is None and errors:
            raise ValueError(f"self-test rejected conforming fixture {kind}: {errors}")
        if expected is not None and not any(expected in error for error in errors):
            raise ValueError(f"self-test accepted {kind} fixture")
    expectations = {
        "conforming": None,
        "bad-name": "snake_case",
        "missing-metadata": "metadata missing",
        "low-completeness": "below 100%",
        "missing-steward": "metadata missing: table.steward",
        "dbt-model-registered": None,
        "unregistered-dbt-model": "unregistered representative DDL: dbt/models/schema.yml:new_model",
        "dbt-wrong-namespace": "does not match dbt model good_model built in schema silver_x",
        "dbt-config-in-sql": "sets config() in SQL; schema not determinable",
        "stale-baseline": "stale baseline",
        "bad-duration": "not an ISO-8601 duration",
        "unregistered-column-list": "unregistered representative DDL",
        "unregistered-ctas": "unregistered representative DDL",
        "stale-registry": "stale registry DDL entry",
        "commented-out-ddl": None,
        "dollar-quoted-literal": None,
        "unsupported-ddl": "unsupported DDL form",
    }
    for kind, expected in expectations.items():
        errors = fixture_errors(kind)
        if expected is None and errors:
            raise ValueError(f"self-test rejected conforming fixture: {errors}")
        if expected is not None and not any(expected in error for error in errors):
            raise ValueError(f"self-test accepted {kind} fixture")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY, help="data standards policy path")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root for schema paths")
    parser.add_argument("--resources", type=Path, default=DEFAULT_RESOURCES, help="enforcement policy (policies/resources.yaml)")
    parser.add_argument(
        "--fixture",
        choices=["bad-name", "missing-metadata", "low-completeness", "missing-steward", "unregistered-dbt-model", "dbt-wrong-namespace", "dbt-config-in-sql","stale-baseline", "bad-duration", "unregistered-column-list", "unregistered-ctas", "stale-registry", "commented-out-ddl", "dollar-quoted-literal", "unsupported-ddl"],
        help="run one synthetic fixture",
    )
    args = parser.parse_args()
    try:
        self_test()
        if args.fixture:
            errors = fixture_errors(args.fixture)
            print("=== Data standards synthetic fixture ===")
            print("\n".join(f"FAIL: {error}" for error in errors))
            return 1 if errors else 0
        policy = load_policy(args.policy.resolve())
        errors, scores = validate(args.root.resolve(), policy)
        errors += coverage_errors(args.root.resolve(), policy)
        resources_path = args.resources.resolve()
        try:
            resources = yaml.safe_load(resources_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise ValueError(f"cannot load resources policy {resources_path}: {exc}") from exc
        errors += classification_errors(policy, resources)
        errors += mask_type_errors(args.root.resolve(), policy, resources)
        errors += lineage_errors(args.root.resolve(), policy)
        errors += derived_edge_errors(args.root.resolve(), policy)
        errors += run_metadata_errors(args.root.resolve(), policy)
    except (OSError, ValueError) as exc:
        print(f"data standards check FAIL: {exc}", file=sys.stderr)
        return 1
    print("=== Data standards check ===")
    print("\n".join(scores))
    if errors:
        print("\n".join(f"FAIL: {error}" for error in errors))
        return 1
    print(f"PASS: {len(scores)} representative tables conform; metadata completeness meets policy threshold.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
