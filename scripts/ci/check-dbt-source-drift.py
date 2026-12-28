#!/usr/bin/env python3
"""Fail when dbt source columns/types drift from the committed definitions that produce them.

Chain per source table (Issue #71, #91): dbt/models sources.yml -> Flink Iceberg sink DDL ->
the sink's INSERT -> its Debezium Kafka source -> PostgreSQL DDL. Only the SQL files that
14-flink-jobs.yaml ships are read. Check only: it never writes sources.yml. Anything on this
chain that it cannot parse or map fails.

Not checked (static, committed text only):
- the live Trino/Iceberg schema, including a table that predates the DDL (IF NOT EXISTS);
- writers of the table outside the shipped Flink SQL (Trino, dbt, DAGs, manual SQL) and SQL
  that alters the PostgreSQL table outside shop-schema.sql;
- the Debezium wire encoding (e.g. decimal.handling.mode) behind the STRING source columns;
- nullability, keys and constraints;
- the option text the chart and the submit Job substitute for the __...__ placeholders.
"""

import argparse
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: install requirements-ci.txt with --require-hashes for PyYAML", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lineage"))
from sql_lineage import TOKEN, closing, name, object_name, parse, split, tokens  # noqa: E402

SOURCES = Path("dbt/models/sources.yml")
FLINK_SQL = Path("gitops/charts/beluga-data/files/flink-sql")
FLINK_JOBS = Path("gitops/charts/beluga-data/templates/14-flink-jobs.yaml")
# The ConfigMap loop that decides which SQL files are shipped. The whole Files.Get pipeline is
# pinned so no new transformation of the SQL goes unnoticed; any other shape fails.
SHIP_LIST = re.compile(
    r'\{\{- range \$file := list ((?:"[a-z0-9_]+" )+)\}\}\n  \{\{ \$file \}\}\.sql: \|-\n'
    r'\{\{ \$\.Files\.Get \(printf "files/flink-sql/%s\.sql" \$file\) '
    r'\| replace "__LK_AUTH_OPTIONS__" \$lkAuthOptions \| replace "__KAFKA_CLIENT_OPTIONS__" \$kafkaOptions '
    r'\| indent 4 \}\}\n\{\{- end \}\}')
SUBMIT = re.compile(r"^\s*submit /work/flink-sql/([a-z0-9_]+)\.sql\s*$", re.M)
SET_KEYS = {"'execution.checkpointing.interval'", "'pipeline.name'"}
SHOP_SCHEMA = Path("gitops/charts/beluga-data/files/shop-schema.sql")
# D1: Trino catalog `iceberg` and Flink catalog `lakekeeper` are the same Lakekeeper warehouse
# `lake` (06-trino.yaml). Cost: a second warehouse needs an explicit entry here.
CATALOGS = {"iceberg": ("lakekeeper", "lake")}
CDC_TOPIC = re.compile(r"cdc\.shop\.public\.([a-z_][a-z0-9_]*)")
# D2: declared types are compared with the Flink DDL types under their dbt spelling, not with
# what Trino reports (Iceberg timestamps have microseconds). Cost: live types are unverified.
SINK_TYPES = {"int": "integer", "bigint": "bigint", "string": "varchar", "timestamp(3)": "timestamp(3)"}
# PostgreSQL type -> the Flink sink type the CDC mirror must declare for it.
POSTGRES_TYPES = {"serial": "integer", "int": "integer", "integer": "integer", "bigserial": "bigint",
                  "bigint": "bigint", "text": "varchar", "timestamp with time zone": "timestamp(3)"}
COLUMN_KEYS = {"name", "data_type", "description", "data_tests", "tests", "meta", "tags"}
TABLE_KEYS = {"name", "identifier", "description", "columns"}
SOURCE_KEYS = {"name", "description", "database", "schema", "tables"}
# D3: only the non-CI branch of `X if target.name == 'ci' else 'literal'` is read. X must be
# one literal, target.database or a parenthesised group, so no earlier conditional can change
# which value production gets. Cost: other Jinja fails until taught here.
CI_SWITCH = re.compile(
    r"\{\{\s*(?:'[^']*'|target\.database|\((?:[^()]|\([^()]*\))*\))\s+if\s+target\.name\s*==\s*'ci'"
    r"\s+else\s+'([a-z_][a-z0-9_]*)'\s*\}\}")
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    require(len(keys) == len(set(map(str, keys))), f"duplicate YAML key in {keys}")
    return yaml.SafeLoader.construct_mapping(loader, node, deep=True)


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def load_yaml(path):
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"cannot parse {path.name}: {exc}") from exc


def keys_within(value, allowed, where):
    require(isinstance(value, dict), f"{where}: expected a mapping")
    require(set(value) <= allowed, f"{where}: unsupported keys {sorted(map(str, set(value) - allowed))}")


def resolved(value, where):
    """The production value of a sources.yml name, literal or CI switch."""
    require(isinstance(value, str), f"{where}: expected a string")
    match = CI_SWITCH.fullmatch(value)
    if match:
        return match.group(1)
    require(IDENTIFIER.fullmatch(value), f"{where}: unsupported name or Jinja: {value}")
    return value


def declared_sources(root):
    """{(database, schema, identifier): {column: type}} for every declared source table."""
    for path in sorted((root / SOURCES.parent).rglob("*")):
        if path.suffix in (".yml", ".yaml") and path != root / SOURCES:
            document = load_yaml(path)
            require(not (isinstance(document, dict) and "sources" in document),
                    f"{path.relative_to(root)}: declare sources only in {SOURCES} (sources.yml)")
    document = load_yaml(root / SOURCES)
    keys_within(document, {"version", "sources"}, "sources.yml")
    require(isinstance(document.get("sources"), list) and document["sources"], "sources.yml: no sources")
    result = {}
    for source in document["sources"]:
        keys_within(source, SOURCE_KEYS, "sources.yml source")
        where = f"source {source.get('name')}"
        database = resolved(source.get("database"), f"{where}.database")
        schema = resolved(source.get("schema", source.get("name")), f"{where}.schema")
        require(isinstance(source.get("tables"), list) and source["tables"], f"{where}: no tables")
        for table in source["tables"]:
            keys_within(table, TABLE_KEYS, f"{where} table")
            identifier = resolved(table.get("identifier", table.get("name")), f"{where}.identifier")
            label = f"{database}.{schema}.{identifier}"
            require(isinstance(table.get("columns"), list) and table["columns"],
                    f"{label}: unsupported: columns must be declared")
            columns = {}
            for column in table["columns"]:
                keys_within(column, COLUMN_KEYS, f"{label} column")
                column_name, data_type = column.get("name"), column.get("data_type")
                require(isinstance(column_name, str) and IDENTIFIER.fullmatch(column_name),
                        f"{label}: unsupported column name {column_name!r}")
                require(isinstance(data_type, str) and data_type.strip(),
                        f"{label}.{column_name}: data_type required")
                require(column_name not in columns, f"{label}: duplicate column {column_name}")
                columns[column_name] = re.sub(r"\s+", "", data_type).lower()
            require((database, schema, identifier) not in result, f"duplicate source table {label}")
            result[(database, schema, identifier)] = columns
    return result


def statements(path):
    text = path.read_text(encoding="utf-8")
    found = tokens(text)
    require(not {"'", '"', "`", "$"} & set(found), f"{path.name}: unterminated or unsupported quoting")
    return text, split(found, ";")


def shipped_files(root):
    template = (root / FLINK_JOBS).read_text(encoding="utf-8")
    loops = SHIP_LIST.findall(template)
    require(len(loops) == 1, f"{FLINK_JOBS.name}: cannot read the shipped Flink SQL file list")
    stems = re.findall(r'"([a-z0-9_]+)"', loops[0])
    require(sorted(SUBMIT.findall(template)) == sorted(stems),
            f"{FLINK_JOBS.name}: each shipped file must be submitted exactly once")
    return [root / FLINK_SQL / f"{stem}.sql" for stem in stems]


def require_lower_case(text, identifiers, label):
    """tokens() lower-cases, but Flink identifiers are case sensitive: compare the raw text.

    A column named like a type keyword written in capitals would also fail (closed).
    """
    mixed = sorted({word for word in (match.group() for match in TOKEN.finditer(text))
                    if word != word.lower() and word.strip("`").lower() in identifiers
                    and not word.startswith(("'", "-", "/"))})
    require(not mixed, f"{label}: identifiers must be lower-case: {mixed}")


def create_table(statement):
    """(table, column definitions, tail) for `CREATE TABLE [IF NOT EXISTS] t (...)`, else None."""
    if statement[:2] != ["create", "table"]:
        return None
    start = 5 if statement[2:5] == ["if", "not", "exists"] else 2
    table, start = object_name(statement, start)
    require(statement[start:start + 1] == ["("], f"unsupported CREATE TABLE form: {table}")
    end = closing(statement, start)
    return table, split(statement[start + 1:end]), statement[end + 1:]


def type_name(definition):
    """Canonical spelling of the leading type tokens and the remaining tokens."""
    head, rest = definition[0], definition[1:]
    if rest[:1] == ["("]:
        end = closing(rest, 0)
        return head + "".join(rest[:end + 1]), rest[end + 1:]
    if definition[:4] == ["timestamp", "with", "time", "zone"]:
        return " ".join(definition[:4]), definition[4:]
    return head, rest


def flink_columns(definitions, table):
    columns = {}
    for part in definitions:
        if part[:2] == ["primary", "key"] and part[-2:] == ["not", "enforced"]:
            continue
        if part[0] == "watermark":
            continue
        require(len(part) >= 2 and IDENTIFIER.fullmatch(name(part[0])), f"{table}: unsupported column")
        column, (physical, rest) = name(part[0]), type_name(part[1:])
        decimal = re.fullmatch(r"decimal\((\d+),(\d+)\)", physical)
        require(not rest and (decimal or physical in SINK_TYPES),
                f"{table}.{column}: unsupported column type or option: {' '.join(part[1:])}")
        require(column not in columns, f"{table}: duplicate column {column}")
        columns[column] = physical if decimal else SINK_TYPES[physical]
    require(columns, f"{table}: no columns")
    return columns


def after_constraint(rest, label):
    """The tokens after one known column constraint; anything else fails."""
    for words in (["not", "null"], ["primary", "key"], ["null"], ["unique"]):
        if rest[:len(words)] == words:
            return rest[len(words):]
    if rest[0] == "default" and rest[1:] and (
            rest[1] == "current_timestamp" or rest[1].isdigit() or rest[1].startswith("'")):
        return rest[2:]
    if rest[0] == "check" and rest[1:2] == ["("]:
        return rest[closing(rest, 1) + 1:]
    if rest[0] == "references" and rest[1:]:
        _, end = object_name(rest, 1)
        return rest[closing(rest, end) + 1:] if rest[end:end + 1] == ["("] else rest[end:]
    raise ValueError(f"{label}: unsupported PostgreSQL type or constraint: {' '.join(rest)}")


def postgres_columns(definitions, table):
    columns = {}
    for part in definitions:
        require(len(part) >= 2 and IDENTIFIER.fullmatch(part[0])
                and part[0] not in {"primary", "constraint", "foreign", "unique", "check", "like"},
                f"{table}: unsupported table constraint")
        column, (physical, rest) = part[0], type_name(part[1:])
        # Anything left over could change the type (`[]`, ARRAY, COLLATE ...).
        while rest:
            rest = after_constraint(rest, f"{table}.{column}")
        if re.fullmatch(r"decimal\(\d+,\d+\)", physical):
            mapped = physical
        elif re.fullmatch(r"varchar\(\d+\)", physical):
            mapped = "varchar"
        else:
            require(physical in POSTGRES_TYPES, f"{table}.{column}: unsupported PostgreSQL type {physical}")
            mapped = POSTGRES_TYPES[physical]
        require(column not in columns, f"{table}: duplicate column {column}")
        columns[column] = mapped
    return columns


def shop_table(root, table):
    text, parsed = statements(root / SHOP_SCHEMA)
    words = [match.group() for match in TOKEN.finditer(text)]
    # \' inside E'...' does not end the literal in PostgreSQL but does for this tokenizer.
    require(not any(a.lower() == "e" and b.startswith("'") for a, b in zip(words, words[1:])),
            f"{SHOP_SCHEMA.name}: unsupported escape string (E'...')")
    # PostgreSQL nests block comments and this tokenizer does not.
    require("/*" not in text, f"{SHOP_SCHEMA.name}: unsupported block comment (use --)")
    matches = []
    for statement in parsed:
        created = create_table(statement)
        if created:
            # INHERITS, PARTITION BY and the like change the columns.
            require(not created[2], f"{SHOP_SCHEMA.name}: unsupported CREATE TABLE form: {created[0]}")
            if created[0] in (table, f"public.{table}"):
                matches.append(created[1])
        elif statement[:1] not in (["insert"], ["grant"]):
            replica = statement[:2] == ["alter", "table"] and statement[3:] == ["replica", "identity", "full"]
            require(replica, f"{SHOP_SCHEMA.name}: unsupported statement: {' '.join(statement[:6])}")
    require(len(matches) == 1, f"{SHOP_SCHEMA.name}: expected exactly one CREATE TABLE {table}")
    return postgres_columns(matches[0], f"public.{table}")


def option(words, key):
    values = [words[i + 2] for i in range(len(words) - 2)
              if words[i] == f"'{key}'" and words[i + 1] == "="]
    require(len(values) == 1 and values[0].startswith("'"), f"expected exactly one '{key}' option")
    return values[0][1:-1]


def with_options_only(tail):
    return tail[:2] == ["with", "("] and closing(tail, 1) == len(tail) - 1


def allowed_statement(statement):
    """The statement kinds the shipped files use; CREATE TABLE is checked by the caller."""
    if statement[:1] == ["set"]:
        return len(statement) == 4 and statement[1] in SET_KEYS and statement[2] == "="
    if statement[:3] == ["create", "catalog", "lakekeeper"]:
        return with_options_only(statement[3:])
    if statement[:5] == ["create", "database", "if", "not", "exists"]:
        name_, end = object_name(statement, 5)
        return end == len(statement) and name_.startswith("lakekeeper.")
    return statement[:2] == ["insert", "into"]


def producing_file(root, sink):
    """The one Flink SQL file that creates and fills `sink`; any other use of it fails."""
    creates, inserts = [], []
    for path in shipped_files(root):
        text, parsed = statements(path)
        defined = set()
        for statement in parsed:
            created = create_table(statement)
            if not created:
                require(allowed_statement(statement),
                        f"{path.name}: unsupported statement: {' '.join(statement[:6])}")
                if statement[:2] == ["insert", "into"] and object_name(statement, 2)[0] == sink:
                    inserts.append(path)
                continue
            table, definitions, tail = created
            parts = table.split(".")
            # A bare name is a session source; anything else must be a full Iceberg path.
            require(len(parts) == 1 or (len(parts) == 3 and parts[0] == "lakekeeper"),
                    f"{path.name}: unsupported statement: CREATE TABLE {table}")
            require(table not in defined, f"{path.name}: {table} is defined twice")
            defined.add(table)
            if table == sink:
                creates.append((path, text, parsed, definitions, tail))
            else:
                require(with_options_only(tail), f"{path.name}: unsupported CREATE TABLE form: {table}")
    require(len(creates) == 1, f"{sink}: expected exactly one CREATE TABLE in {FLINK_SQL}, found {len(creates)}")
    require(inserts == [creates[0][0]], f"{sink}: expected exactly one INSERT, in the file that creates it")
    path, text, parsed, definitions, tail = creates[0]
    require(with_options_only(tail),
            f"{path.name}: unsupported CREATE TABLE form: {sink}")
    return path, text, parsed, definitions


def compare(left, right, left_label, right_label):
    require(left == right, "drift: " + "; ".join(
        f"{column}: {left_label}={left.get(column, 'absent')}, {right_label}={right.get(column, 'absent')}"
        for column in sorted(set(left) | set(right)) if left.get(column) != right.get(column)))


def check_insert(statement, edges, origin, read, produced, label):
    """Each projection is the bare column, a CAST to the sink type, or the ISO-8601 REPLACE form."""
    require(statement[-2:] == ["from", origin], f"{label}: unsupported INSERT: nothing may follow FROM")
    require("distinct" not in statement, f"{label}: unsupported INSERT: DISTINCT")
    for edge in edges:
        column, expression = edge["target_column"], edge["expression"]
        target = produced[column]
        allowed = []
        if read[column] == target:
            allowed.append(column)
        if target.startswith("decimal("):
            precision, scale = target[len("decimal("):-1].split(",")
            allowed.append(f"cast ( {column} as decimal ( {precision} , {scale} ) )")
        if target == "timestamp(3)":
            allowed.append(f"cast ( replace ( replace ( {column} , 'T' , ' ' ) , 'Z' , '' )"
                           " as timestamp ( 3 ) )")
        require(expression in allowed, f"{label}: unsupported INSERT expression for {column}: {expression}")


def check_table(root, key, declared):
    database, schema, identifier = key
    require(database in CATALOGS, f"cannot map dbt database {database!r} to a Flink catalog")
    catalog, warehouse = CATALOGS[database]
    sink = f"{catalog}.{schema}.{identifier}"
    path, text, parsed, definitions = producing_file(root, sink)
    catalogs = [s for s in parsed if s[:3] == ["create", "catalog", catalog]]
    require(len(catalogs) == 1 and option(catalogs[0], "warehouse") == warehouse,
            f"{path.name}: catalog {catalog} must be declared once with warehouse '{warehouse}'")
    produced = flink_columns(definitions, sink)
    compare(declared, produced, "sources.yml", path.name)

    transforms = [t for t in parse(text) if t["target"] == sink]
    require(len(transforms) == 1 and transforms[0]["status"] == "resolved",
            f"{path.name}: unresolved INSERT lineage for {sink}")
    edges = transforms[0]["columns"]
    require(all(len(e["sources"]) == 1 and e["sources"][0]["column"] == e["target_column"] for e in edges)
            and len({e["sources"][0]["dataset"] for e in edges}) == 1
            and {e["target_column"] for e in edges} == set(produced),
            f"{path.name}: unsupported INSERT lineage: each column must come from its namesake in one source")
    origin = edges[0]["sources"][0]["dataset"]
    origins = [c for c in map(create_table, parsed) if c and c[0] == origin]
    require(len(origins) == 1, f"{path.name}: expected one source table {origin}")
    _, origin_definitions, options = origins[0]
    require(option(options, "connector") == "kafka", f"{origin}: only a Kafka CDC source can be traced")
    topic = CDC_TOPIC.fullmatch(option(options, "topic"))
    require(topic, f"{origin}: not a shop CDC topic, cannot trace upstream")
    upstream = shop_table(root, topic.group(1))
    require(option(options, "format") == "debezium-json", f"{origin}: format must be debezium-json")
    read = flink_columns(origin_definitions, origin)
    compare(dict.fromkeys(read, "present"), dict.fromkeys(upstream, "present"), origin, "PostgreSQL")
    compare(upstream, produced, f"PostgreSQL public.{topic.group(1)}", path.name)
    for column, kind in read.items():
        # The CDC source may read DECIMAL and timestamps as STRING; other types must match.
        textual = upstream[column].startswith(("decimal(", "timestamp(")) and kind == "varchar"
        require(kind == upstream[column] or textual,
                f"{origin}.{column}: unsupported CDC source type {kind} for PostgreSQL {upstream[column]}")
    require_lower_case(text, set(produced) | set(sink.split(".")) | {origin}, path.name)
    inserts = [s for s in split(tokens(text), ";")
               if s[:2] == ["insert", "into"] and object_name(s, 2)[0] == sink]
    check_insert(inserts[0], edges, origin, read, produced, path.name)


def check(root):
    tables = declared_sources(root)
    errors = []
    for key, declared in sorted(tables.items()):
        try:
            check_table(root, key, declared)
        except (ValueError, IndexError) as exc:
            errors.append(f"{'.'.join(key)}: {exc or 'incomplete SQL'}")
    require(not errors, "\n".join(errors))
    return len(tables)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        count = check(args.root)
    except (OSError, UnicodeError, ValueError, TypeError, IndexError) as exc:
        print(f"FAIL dbt source drift: {exc}", file=sys.stderr)
        return 1
    print(f"PASS dbt source drift: {count} source table(s) match the Flink sink DDL and "
          "PostgreSQL origin (static only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
