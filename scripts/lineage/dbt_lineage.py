"""Offline column lineage for dbt models: no dbt, no Jinja engine, no execution (#19, #88).

Only the Jinja forms the project uses are resolved, always for the production (`trino`)
target: comments, `{% if target.name == 'ci' %}...{% endif %}` (dropped), literal `ref()`
and `source()`, `dbt.type_string()`, and the `... if target.name == 'ci' else 'literal'`
form in sources.yml. CTEs are flattened onto their inputs. Anything else yields an
`unknown` transformation (or column) with a reason; project-wide settings that this
module cannot interpret raise ValueError. Nothing is skipped silently.
"""

import re

from sql_lineage import IDENT, closing, extract, identifier, name, sources, split, tokens

PROJECT = 'dbt/dbt_project.yml'
PROFILES = 'dbt/profiles.yml'
SCHEMA_MACRO = 'dbt/macros/generate_schema_name.sql'
# Flink calls warehouse `lake` catalog `lakekeeper`; Trino calls the same warehouse
# `iceberg`. The report uses the writer's name so dbt inputs join the Flink outputs.
CATALOG_ALIASES = {'iceberg': 'lakekeeper'}
JINJA = re.compile(r'\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}', re.DOTALL)
CI_IF = re.compile(r"\{%-?\s*if\s+target\.name\s*==\s*'ci'\s*-?%\}")
ENDIF = re.compile(r'\{%-?\s*endif\s*-?%\}')
CI_ELSE = re.compile(r"\{\{\s*(.*?)\s*if target\.name == 'ci' else '([^']*)'\s*\}\}", re.DOTALL)
SCHEMA_BODY = ('{% macro generate_schema_name(custom_schema_name, node) -%} '
               '{{ custom_schema_name | trim if custom_schema_name else target.schema }} {%- endmacro %}')
PROJECT_KEYS = {'+materialized', '+schema'}
# Any other top-level setting (dispatch, quoting, vars, snapshot-paths, ...) is uninterpreted.
TOP_KEYS = set('name version config-version require-dbt-version profile model-paths seed-paths test-paths '
               'macro-paths clean-targets on-run-end flags models seeds data_tests'.split())
# The only definitions this project may have. An allow-list, because a macro, adapter dispatch
# or materialization of any other name can override how dbt names or builds a model.
MACROS = {'generate_schema_name', 'dbt_run_audit_nodes', 'dbt_run_audit_relation', 'dbt_audit_literal',
          'dbt_run_audit_schema', 'dbt_run_audit_table', 'dbt_run_audit_insert',
          'dbt_run_audit_retention_days', 'dbt_run_audit_purge'}
DEFINITION = re.compile(r'\{%-?\s*(?:macro|materialization|test|data_test|snapshot)\s+(\w+)')
MODEL_KEYS = {'name', 'description', 'columns', 'config', 'data_tests', 'tests'}
CONFIG_KEYS = {'contract', 'materialized', 'tags', 'meta'}


def literal(value):
    """A sources.yml scalar as the trino target sees it."""
    if not isinstance(value, str):
        raise ValueError('expected a string')
    if '{' not in value:
        return value
    match = CI_ELSE.fullmatch(value.strip())
    if match:
        head = match.group(1)
        # The guarded value must be one operand, or Jinja would bind the condition elsewhere.
        atom = re.fullmatch(r"[\w.]+|'[^']*'", head)
        if atom or head.startswith('(') and closing(list(head), 0) == len(head) - 1:
            return match.group(2)
    raise ValueError('unresolved Jinja: ' + value)


def relation(*parts):
    parts = [CATALOG_ALIASES.get(parts[0], parts[0]), *parts[1:]]
    if not all(IDENT.fullmatch(part) for part in parts):
        raise ValueError('unsupported relation name: ' + '.'.join(parts))
    return '.'.join(parts)


def render(text, ref, source):
    """Replace supported Jinja; raise ValueError on anything else."""
    out, position, skipping = [], 0, False
    for match in JINJA.finditer(text):
        tag = match.group()
        if not skipping:
            out.append(text[position:match.start()])
        position = match.end()
        if tag.startswith('{#'):
            continue
        if skipping:
            if ENDIF.fullmatch(tag):
                skipping = False
            elif tag.startswith('{%'):
                raise ValueError('unresolved Jinja: ' + tag)
            continue
        if CI_IF.fullmatch(tag):
            skipping = True
            continue
        body = tag[2:-2].strip('- \t\r\n')
        call = re.fullmatch(r"(ref|source)\(\s*'([^']+)'\s*(?:,\s*'([^']+)'\s*)?\)", body)
        if tag.startswith('{{') and call and call[1] == 'ref' and call[3] is None:
            out.append(ref(call[2]))
        elif tag.startswith('{{') and call and call[1] == 'source' and call[3] is not None:
            out.append(source(call[2], call[3]))
        elif tag.startswith('{{') and body == 'dbt.type_string()':
            out.append('varchar')
        else:
            raise ValueError('unresolved Jinja: ' + tag)
    if skipping:
        raise ValueError('unresolved Jinja: unterminated if block')
    out.append(text[position:])
    result = ''.join(out)
    if '{{' in result or '{%' in result or '{#' in result:
        raise ValueError('unresolved Jinja: unbalanced delimiter')
    return result


def select(query, ctes, externals):
    """One flat SELECT -> [column]; sources of CTE columns are inlined."""
    if query[:1] != ['select']:
        raise ValueError('unsupported query (requires SELECT)')
    depth, from_pos = 0, None
    for i, token in enumerate(query):
        depth += (token == '(') - (token == ')')
        if token == 'from' and depth == 0:
            from_pos = i
            break
    if from_pos is None:
        raise ValueError('missing FROM')
    end = next((i for i in range(from_pos + 1, len(query)) if query[i] in {'where', 'group', 'having', 'order', 'limit'}), len(query))
    relations = sources(query[from_pos + 1:end])
    schemas = {}
    for table in relations.values():
        if table in ctes:
            if isinstance(ctes[table], str):
                raise ValueError(ctes[table])
            schemas[table] = list(ctes[table])
        elif table in externals:
            schemas[table] = externals[table][0]
        else:
            raise ValueError('relation is not a ref(), source() or CTE: ' + table)
    head, projections, windows = query[1:from_pos], [], {}
    distinct = head[:1] == ['distinct']
    for projection in split(head[1:] if distinct else head):
        if projection == ['*']:
            table = next(iter(relations.values()))
            if len(relations) != 1 or table not in ctes and not externals[table][1]:
                # Source columns in sources.yml may be a partial list.
                raise ValueError('wildcard requires expansion')
            projections += [[column] for column in schemas[table]]
        elif 'over' in projection:
            if len(projection) < 3 or projection[-2] != 'as' or not identifier(projection[-1]):
                raise ValueError('window expression requires an AS alias')
            windows[len(projections)] = 'unsupported window expression: ' + name(projection[-1])
            projections.append(['null', 'as', projection[-1]])
        else:
            projections.append(projection)
    body = ['select'] + (['distinct'] if distinct else [])
    for index, projection in enumerate(projections):
        body += ([','] if index else []) + projection
    result = extract(['create', 'view', '__model', 'as'] + body + query[from_pos:], schemas)
    if result['reasons']:
        raise ValueError('; '.join(result['reasons']))
    names = [c['target_column'] for c in result['columns']]
    if None in names or len(set(names)) != len(names):
        raise ValueError('missing or duplicate output column name')
    for index, column in enumerate(result['columns']):
        reasons = list(column['reasons'])
        if index in windows:
            reasons.append(windows[index])
        refs = set()
        for item in column['sources']:
            upstream = ctes.get(item['dataset'])
            if upstream is None:
                refs.add((item['dataset'], item['column']))
                continue
            inner = upstream[item['column']]
            reasons += inner['reasons']
            refs.update((s['dataset'], s['column']) for s in inner['sources'])
        column['reasons'] = sorted(set(reasons))
        column['status'] = 'unknown' if reasons else 'resolved'
        column['sources'] = [] if reasons else [{'dataset': d, 'column': c} for d, c in sorted(refs)]
    return result['columns']


def flatten(sql, externals):
    """[WITH name AS (...), ...] SELECT -> output columns."""
    statements = split(tokens(sql), ';')
    if len(statements) != 1:
        raise ValueError('a model must be exactly one statement')
    items, ctes, i = statements[0], {}, 0
    if items[:1] == ['with']:
        i = 1
        while True:
            if i + 2 >= len(items) or not identifier(items[i]) or items[i + 1:i + 3] != ['as', '(']:
                raise ValueError('unsupported WITH clause')
            end = closing(items, i + 2)
            cte = name(items[i])
            try:
                ctes[cte] = {c['target_column']: c for c in select(items[i + 3:end], ctes, externals)}
            except (ValueError, IndexError) as exc:
                # Recorded, not raised: it only matters if something reads this CTE.
                ctes[cte] = str(exc) or 'incomplete SQL'
            i = end + 1
            if items[i:i + 1] != [',']:
                break
            i += 1
    return select(items[i:], ctes, externals)


def mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'{label}: expected a mapping')
    return value


def analyze(root):
    """Return (input paths, transformations) for the dbt project under root."""
    try:
        import yaml
    except ImportError as exc:
        raise ValueError('PyYAML is required to read the dbt project (requirements-ci.txt)') from exc
    used = []

    def read(path):
        used.append(path)
        try:
            return path.read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise ValueError(f'cannot read {path}: {exc}') from exc

    def read_yaml(path):
        try:
            return mapping(yaml.safe_load(read(path)), path)
        except yaml.YAMLError as exc:
            raise ValueError(f'cannot parse {path}: {exc}') from exc

    project = read_yaml(root / PROJECT)
    if set(project) - TOP_KEYS:
        raise ValueError(f'{PROJECT}: unsupported settings: {sorted(map(str, set(project) - TOP_KEYS))}')
    for extra in ('packages.yml', 'dependencies.yml'):
        if (root / 'dbt' / extra).exists():
            raise ValueError(f'dbt/{extra}: package macros cannot be resolved offline')
    if any(p.suffix in ('.sql', '.yml', '.yaml') for p in (root / 'dbt/snapshots').rglob('*')):
        raise ValueError('dbt snapshots are not supported')
    profile = read_yaml(root / PROFILES)
    try:
        output = profile[project['profile']]['outputs']['trino']
        database, default_schema = output['database'], output['schema']
        all_models = mapping(project.get('models') or {}, PROJECT)
        model_config = mapping(all_models.get(project['name']) or {}, PROJECT)
    except (KeyError, TypeError) as exc:
        raise ValueError(f'dbt project/profile lacks {exc}') from exc
    if set(all_models) - {project['name']}:
        raise ValueError(f'{PROJECT}: unsupported settings under models: {sorted(set(all_models) - {project["name"]})}')
    macro_error = None
    if not (root / SCHEMA_MACRO).is_file() or SCHEMA_BODY != ' '.join(
            re.sub(r'\{#.*?#\}', '', read(root / SCHEMA_MACRO), flags=re.DOTALL).split()):
        macro_error = 'unsupported generate_schema_name macro (model schema names unknown)'
    folders = [root / 'dbt' / p for p in project.get('macro-paths') or ['macros']]
    folders += [root / 'dbt' / p / 'generic' for p in project.get('test-paths') or ['tests']]
    defined = []
    for path in sorted({p for folder in folders for p in folder.rglob('*.sql')}):
        text = re.sub(r'\{#.*?#\}', '', read(path), flags=re.DOTALL)
        for found in DEFINITION.findall(text):
            if found not in MACROS or found in defined:
                macro_error = f'unsupported macro definition: {found}'
            defined.append(found)

    def schema_for(folders, config):
        schema = default_schema
        for folder in [None, *folders]:
            if folder is not None:
                config = mapping(config.get(folder) or {}, PROJECT)
            for key, value in config.items():
                if key.startswith('+') and key not in PROJECT_KEYS or not key.startswith('+') and not isinstance(value, dict):
                    raise ValueError(f'{PROJECT}: unsupported model config {key}')
            schema = config.get('+schema', schema)
        return schema

    schema_for([], model_config)
    models, declared, overrides = {}, {}, {}
    for model_path in project.get('model-paths') or ['models']:
        base = root / 'dbt' / model_path
        if not base.is_dir():
            raise ValueError(f'dbt model path missing: {base}')
        for path in sorted(p for p in base.rglob('*') if p.is_file()):
            if path.suffix == '.sql':
                if path.stem in models:
                    raise ValueError(f'duplicate dbt model name: {path.stem}')
                models[path.stem] = (path, schema_for(path.relative_to(base).parts[:-1], model_config))
            elif path.suffix in ('.yml', '.yaml'):
                data = read_yaml(path)
                # exposures name consumers of models/sources; they never change what a model reads.
                unknown = set(data) - {'version', 'models', 'sources', 'exposures'}
                if unknown:
                    raise ValueError(f'{path}: unsupported properties: {sorted(unknown)}')
                for entry in data.get('models') or []:
                    config = mapping(entry.get('config') or {}, path)
                    bad = (set(entry) - MODEL_KEYS) | (set(config) - CONFIG_KEYS)
                    if bad:
                        overrides[entry['name']] = f'unsupported model config: {sorted(bad)}'
                for entry in data.get('sources') or []:
                    for table in entry.get('tables') or []:
                        declared[(entry['name'], table['name'])] = (entry, table)
            elif path.suffix != '.md':
                raise ValueError(f'unsupported dbt model file: {path}')

    def source(group, table_name):
        if (group, table_name) not in declared:
            raise ValueError(f'unresolved source: {group}.{table_name}')
        entry, table = declared[(group, table_name)]
        full = relation(literal(entry.get('database', database)), literal(entry.get('schema', group)),
                        literal(table.get('identifier', table_name)))
        return full, [c['name'].lower() for c in table.get('columns') or []]

    done = {}

    def build(model, stack=()):
        if model in done:
            return done[model]
        path, schema = models[model]
        text = read(path)
        entry = {'target': relation(database, schema, model), 'status': 'unknown', 'columns': [], 'reasons': []}

        # Per model, and behind a marker: only this model's ref()/source() calls are relations.
        externals, markers = {}, {}

        def declare(full, columns, expandable):
            marker = f"__beluga{len(markers)}.{full.rsplit('.', 1)[1]}"
            markers[marker] = full
            externals[marker] = (columns, expandable)
            return marker

        def ref(upstream):
            if upstream not in models or upstream in stack + (model,):
                raise ValueError(f'unresolved or cyclic ref: {upstream}')
            result = build(upstream, stack + (model,))
            if result['reasons']:
                raise ValueError(f'upstream model unresolved: {upstream}')
            return declare(result['target'], [c['target_column'] for c in result['columns']], True)

        def source_ref(group, table_name):
            return declare(*source(group, table_name), False)

        try:
            if macro_error or model in overrides:
                raise ValueError(macro_error or overrides[model])
            if '__beluga' in text:
                raise ValueError('reserved identifier prefix: __beluga')
            columns = flatten(render(text, ref, source_ref), externals)
            for column in columns:
                for item in column['sources']:
                    item['dataset'] = markers[item['dataset']]
                column['sources'].sort(key=lambda s: (s['dataset'], s['column']))
            # A ref'd column that is itself unknown must not look resolved downstream.
            for column in columns:
                for item in column['sources']:
                    upstream = next((m for m in done.values() if m['target'] == item['dataset']), None)
                    if upstream and any(c['target_column'] == item['column'] and c['status'] != 'resolved'
                                        for c in upstream['columns']):
                        column.update(status='unknown', sources=[], reasons=[
                            f"upstream column unresolved: {item['dataset']}.{item['column']}"])
                        break
            entry['columns'] = columns
            entry['status'] = 'unknown' if any(c['status'] != 'resolved' for c in columns) else 'resolved'
        except (ValueError, IndexError) as exc:
            entry['reasons'] = [str(exc) or 'incomplete SQL']
        entry['statement'] = 1
        entry['path'] = path.relative_to(root).as_posix()
        done[model] = entry
        return entry

    for model in sorted(models):
        build(model)
    return used, sorted(done.values(), key=lambda t: t['path'])
