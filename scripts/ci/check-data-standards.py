#!/usr/bin/env python3
"""Check representative database schemas against policies/data-standards.yaml."""

import argparse
import fnmatch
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


def load_policy(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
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
    schema = config.get("+schema") if isinstance(config, dict) else None
    for part in candidates[0].relative_to(models_dir).parent.parts:
        config = config.get(part) if isinstance(config, dict) else None
        if isinstance(config, dict) and "+schema" in config:
            schema = config["+schema"]
    if not isinstance(schema, str) or not schema:
        return None, f"no +schema configured for {model}; schema not determinable"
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
    Cost: names are the only column-lineage signal (a renamed pass-through is not caught, L4/#88),
    and declared edges are not compared with the SQL or dbt graph (a wrong existing edge passes).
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


def self_test() -> None:
    """Run conforming and required negative fixtures on every invocation."""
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
        errors += lineage_errors(args.root.resolve(), policy)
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
