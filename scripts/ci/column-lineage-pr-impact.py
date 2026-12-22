#!/usr/bin/env python3
"""Job summary: downstream impact of the columns a pull request changes (#19, over #88).

Compares the committed lineage report and its SQL inputs at merge-base(BASE_SHA,
HEAD_SHA) and at HEAD_SHA, reading both from git objects, then walks the
downstream edges with column_lineage_impact.impact(). Informational: it always
exits 0. Anything that cannot be analysed is reported as "cannot determine",
never as "no impact". Pull-request content is untrusted: git is run without a
shell, commit ids must be hex, and every name is entity-encoded in the output.
"""

import argparse
import hashlib
import os
import re
import secrets
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/lineage'))
from column_lineage_impact import build_edges, impact, load_report, unresolved_items  # noqa: E402
from dbt_lineage import PROFILES, literal, relation  # noqa: E402
from sql_lineage import closing, identifier, name, schema, split, tokens  # noqa: E402

REPORT = 'docs/generated/column-lineage.json'
SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
MAX_ROWS = 200
REF = re.compile(r'\b(ref|source)\s*\(([^()]*)\)')
DOC_KEYS = {'description', 'data_tests', 'tests', 'meta'}
PROJECT_WIDE = ('dbt/dbt_project.yml', 'dbt/profiles.yml', 'dbt/packages.yml', 'dbt/dependencies.yml',
                'dbt/macros/', 'dbt/seeds/', 'dbt/snapshots/')


class Incomplete(Exception):
    """The comparison cannot be made at all; the message is our own text."""


def esc(value):
    """Untrusted text -> inert markdown: everything but letters, digits and spaces is an entity."""
    text = str(value)[:300]
    return ''.join(c if c.isalnum() or c == ' ' else f'&#{ord(c)};' if c.isprintable() else ' ' for c in text)


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True).stdout


def tree(repo, commit):
    return set(git(repo, 'ls-tree', '-r', '-z', '--name-only', commit).decode('utf-8', 'replace').split('\0')) - {''}


def blob(repo, commit, path):
    return git(repo, 'cat-file', 'blob', f'{commit}:{path}')


def relevant(path):
    """Changed files that can change columns and therefore must be covered by the report."""
    if path.startswith('dbt/models/'):
        return not path.endswith('.md')
    return path.endswith('.sql') and not path.startswith('dbt/tests/') or path.startswith(PROJECT_WIDE)


def is_transform(statement):
    return (statement[:2] == ['insert', 'into'] and 'select' in statement) \
        or statement[:2] == ['create', 'view'] or statement[:4] == ['create', 'or', 'replace', 'view']


def shape(statement):
    """The part of a statement that affects every output column (FROM, JOIN, WHERE, GROUP BY, DISTINCT)."""
    depth = 0
    start = statement.index('select') if 'select' in statement else 0
    for i in range(start, len(statement)):
        depth += (statement[i] == '(') - (statement[i] == ')')
        if statement[i] == 'from' and depth == 0:
            return ' '.join((['distinct'] if statement[start + 1:start + 2] == ['distinct'] else []) + statement[i:])
    return ' '.join(statement)


def relations_read(statement):
    """Names after FROM: a superset of the tables a statement reads, including filter and join only ones."""
    found = set()
    if 'from' in statement:
        parts = []
        for token in statement[statement.index('from') + 1:] + [';']:
            if identifier(token) and (not parts or parts[-1] == '.'):
                parts.append(name(token))
            elif token == '.' and parts and parts[-1] != '.':
                parts.append('.')
            else:
                if parts:
                    found.add(''.join(parts))
                parts = [name(token)] if identifier(token) else []
    return found


def dependency(call):
    """A REF match -> (kind, quoted arguments), or None when it has no literal argument."""
    quoted = re.findall(r'''['"]([^'"]+)['"]''', re.sub(r'\b(?:v|version)\s*=.*', '', call.group(2)))
    return (call.group(1), tuple(quoted)) if quoted else None


def named(dep, side):
    """Datasets a ref()/source() dependency names in one snapshot."""
    if dep is None:
        return set()
    kind, args = dep
    found = side['sources'].get(args) if kind == 'source' else side['model_targets'].get(args[-1].lower())
    return {found} - {None}


def is_model(path):
    return path.startswith('dbt/models/') and path.endswith('.sql')


def is_properties(path):
    return path.startswith('dbt/models/') and path.endswith(('.yml', '.yaml'))


def without(mapping, *keys):
    return {k: v for k, v in mapping.items() if k not in DOC_KEYS and k not in keys}


def dbt_properties(repo, commit, path, database, snap):
    """Declared source columns (the dbt side of source DDL) and model contracts of one YAML file."""
    import yaml
    data = yaml.safe_load(blob(repo, commit, path).decode('utf-8')) or {}
    for entry in data.get('sources') or []:
        for item in entry.get('tables') or []:
            dataset = relation(literal(entry.get('database', database)), literal(entry.get('schema', entry['name'])),
                               literal(item.get('identifier', item['name'])))
            snap['sources'][(entry['name'], item['name'])] = dataset
            snap['file_datasets'].setdefault(path, set()).add(dataset)
            snap['tables'].setdefault(dataset, []).append(
                repr((without(entry, 'tables'), without(item, 'columns'))))
            for column in item.get('columns') or []:
                key = (dataset, str(column['name']).lower())
                snap['ddl'].setdefault(key, []).append(repr(without(column, 'name')))
    for model in data.get('models') or []:
        columns = {str(c['name']).lower(): repr(without(c, 'name')) for c in model.get('columns') or []}
        snap['models'][str(model['name'])] = (repr(without(model, 'name', 'columns')), columns)


def snapshot(repo, commit, label, notes):
    """Lineage report plus comparable DDL, transformation and leftover-statement maps of one commit."""
    files = tree(repo, commit)
    if REPORT not in files:
        raise Incomplete(f'the {label} commit has no lineage report')
    with tempfile.NamedTemporaryFile(suffix='.json') as handle:
        handle.write(blob(repo, commit, REPORT))
        handle.flush()
        report = load_report(handle.name)
    snap = {'report': report, 'files': files, 'ddl': {}, 'tables': {}, 'sources': {}, 'models': {},
            'file_datasets': {}, 'model_targets': {}, 'generated': set(), 'reads': {}}
    calls = {}  # dbt model target -> ref()/source() calls in its SQL
    targets, other, statements, inputs, properties = {}, [], {}, set(), []
    for entry in report['inputs']:
        path = entry['path']
        data = blob(repo, commit, path) if path in files else None
        if data is None or hashlib.sha256(data).hexdigest() != entry['sha256']:
            notes.add(f'the {label} lineage report is stale for {esc(path)}')
        if data is None:
            continue
        inputs.add(path)
        if is_properties(path):
            properties.append(path)
        elif not path.startswith('dbt/') or is_model(path):
            text = data.decode('utf-8', 'replace')
            statements[path] = split(tokens(text), ';')
            if is_model(path):
                calls[path] = [dependency(c) for c in REF.finditer(text)]
    database = None
    if PROFILES in files:
        try:
            import yaml
            profiles = yaml.safe_load(blob(repo, commit, PROFILES).decode('utf-8'))
            database = next(iter(profiles.values()))['outputs']['trino']['database']
        except Exception as exc:  # untrusted YAML
            notes.add(f'cannot read {esc(PROFILES)} at the {label} commit ({esc(type(exc).__name__)})')
    for path in properties:
        try:
            dbt_properties(repo, commit, path, database, snap)
        except Exception as exc:  # untrusted YAML: any failure means "unknown", never "unchanged"
            notes.add(f'cannot read {esc(path)} at the {label} commit ({esc(type(exc).__name__)})')
    mapped = {}
    for t in report['transformations']:
        path, number = str(t.get('path', '')), t.get('statement')
        raw = statements.get(path, [])
        statement = raw[number - 1] if isinstance(number, int) and 0 < number <= len(raw) else None
        if is_model(path):
            # Templated SQL: any change to the tokens can affect every output column.
            signature = ' ; '.join(' '.join(s) for s in raw)
            snap['generated'].add(t['target'])
            snap['model_targets'][Path(path).stem.lower()] = t['target']
            snap['file_datasets'].setdefault(path, set()).add(t['target'])
            read = set()
        elif statement and is_transform(statement):
            mapped.setdefault(path, set()).add(number)
            signature = shape(statement) if t['status'] == 'resolved' else ' '.join(statement)
            read = relations_read(statement)
        else:
            raise Incomplete(f'a transformation in the {label} report does not match its SQL statement')
        target = targets.setdefault(t['target'], {'statements': [], 'columns': {}, 'unknown': False})
        target['unknown'] |= t['status'] != 'resolved'
        outputs = []
        for c in t['columns']:
            sources = sorted((s['dataset'], s['column']) for s in c['sources'])
            read |= {dataset for dataset, _ in sources}
            value = repr((c.get('expression'), sources, c['status']))
            outputs.append((c['target_column'], value))
            target['columns'].setdefault(c['target_column'], []).append((value, signature))
            target['unknown'] |= c['status'] != 'resolved'
        # One entry per statement keeps each filter paired with the expressions it selects.
        target['statements'].append((signature, sorted(outputs)))
        snap['reads'].setdefault(t['target'], set()).update(read)
    for path, deps in calls.items():
        for target in snap['file_datasets'].get(path, ()):
            for dep in deps:
                snap['reads'][target] |= named(dep, snap)
    for path, raw in statements.items():
        if is_model(path):
            continue
        for number, statement in enumerate(raw, 1):
            entry = schema(statement)
            if entry:
                table = entry[0]
                start = statement.index('(')
                end = closing(statement, start)
                rest = statement[end + 1:]
                for field in split(statement[start + 1:end]):
                    if identifier(field[0]) and name(field[0]) in entry[1]:
                        snap['ddl'].setdefault((table, name(field[0])), []).append(' '.join(field))
                    else:
                        rest = rest + [','] + field
                snap['tables'].setdefault(table, []).append(' '.join(rest))
            elif not (is_transform(statement) and number in mapped.get(path, set())) \
                    and statement[0] not in ('grant', 'revoke') \
                    and not (statement[:2] == ['insert', 'into'] and 'select' not in statement):
                other.append((path, ' '.join(statement)))
    for target in targets.values():
        target['statements'].sort()
        for values in target['columns'].values():
            values.sort()
    for key in ('ddl', 'tables'):
        snap[key] = {k: sorted(v) for k, v in snap[key].items()}
    return {**snap, 'inputs': inputs, 'other': sorted(other), 'targets': targets}


def changed_columns(base, head, notes):
    changed = {}

    def mark(node, before, after, why):
        kind = 'added' if not before else 'removed' if not after else why
        changed.setdefault(node, set()).add(kind)

    for node in set(base['ddl']) | set(head['ddl']):
        before, after = base['ddl'].get(node), head['ddl'].get(node)
        if before != after:
            mark(node, before, after, 'definition changed')
        elif base['tables'].get(node[0]) != head['tables'].get(node[0]):
            mark(node, before, after, 'table options or constraints changed')
    empty = {'statements': [], 'columns': {}, 'unknown': False}
    for target in set(base['targets']) | set(head['targets']):
        old, new = base['targets'].get(target, empty), head['targets'].get(target, empty)
        if old == new:
            continue
        if old['unknown'] or new['unknown']:
            notes.add(f'a changed transformation into {esc(target)} is unresolved')
        columns = set(old['columns']) | set(new['columns'])
        differing = {c for c in columns if old['columns'].get(c) != new['columns'].get(c)}
        # Columns re-paired across statements leave every per-column list equal: mark them all.
        for column in differing or columns:
            before, after = old['columns'].get(column), new['columns'].get(column)
            if [v for v, _ in before or []] != [v for v, _ in after or []]:
                why = 'expression or sources changed'
            elif target in base['generated'] | head['generated']:
                why = 'model SQL changed'
            else:
                why = 'filter join or grouping changed'
            mark((target, column), before, after, why)
    for model in set(base['models']) | set(head['models']):
        old, new = base['models'].get(model, (None, {})), head['models'].get(model, (None, {}))
        target = head['model_targets'].get(model.lower()) or base['model_targets'].get(model.lower())
        if old == new or target is None:
            continue
        outputs = set(base['targets'].get(target, empty)['columns']) | set(head['targets'].get(target, empty)['columns'])
        for column in outputs | set(old[1]) | set(new[1]):
            # A declaration that only adds or drops documentation compares equal to "not declared".
            before, after = old[1].get(column, '{}'), new[1].get(column, '{}')
            config_changed = old[0] is not None and new[0] is not None and old[0] != new[0]
            if before != after or config_changed:
                mark((target, column), True, True, 'model contract or config changed')
    return changed


def underived(base, head, paths, changed, notes):
    """A changed dbt input that yields no changed column is unknown, not harmless."""
    datasets = {d for d, _ in changed}
    for path in sorted(paths):
        if path.startswith(PROJECT_WIDE):
            notes.add(f'{esc(path)} is a project-wide dbt setting; its column effects are not derived')
            continue
        declared = base['file_datasets'].get(path, set()) | head['file_datasets'].get(path, set())
        if (is_model(path) or declared and is_properties(path)) and not declared & datasets:
            notes.add(f'no column change could be derived from the changed file {esc(path)}')


def unrulable(base, head, changed, notes):
    """Filter, join and grouping uses have no lineage edge: a changed column without one is not harmless."""
    edges = set(build_edges(base['report'])[0]) | set(build_edges(head['report'])[0])
    readers = {}
    for side in (base, head):
        for target, datasets in side['reads'].items():
            for dataset in datasets:
                readers.setdefault(dataset, set()).add(target)
    for (dataset, column), kinds in changed.items():
        if kinds != {'added'} and (dataset, column) not in edges and readers.get(dataset, set()) - {dataset}:
            notes.add(f'{esc(dataset + "." + column)} has no value edge but its table is read, so filter'
                      ' join or grouping use cannot be ruled out')


def downstream_columns(base, head, changed, notes):
    found = {}
    for side in (head, base):
        _, nodes = build_edges(side['report'])
        for dataset, column in sorted(set(changed) & nodes):
            if '.' in column:
                notes.add(f'column {esc(column)} contains a dot and cannot be traced')
                continue
            for item in impact(side['report'], f'{dataset}.{column}')['downstream']:
                best = found.get(item['column'])
                if best is None or item['depth'] < best['depth']:
                    found[item['column']] = item
    return sorted(found.values(), key=lambda d: (d['depth'], d['column']))


def exposures(repo, commit, files):
    """(declared [(name, [(kind, args) or None])], problems) from dbt/models/**.y*ml at head."""
    declared, problems = [], []
    for path in sorted(p for p in files if is_properties(p)):
        try:
            import yaml
            data = yaml.safe_load(blob(repo, commit, path).decode('utf-8'))
            for item in (data or {}).get('exposures') or []:
                deps = []
                for ref in item.get('depends_on') or []:
                    call = REF.search(str(ref))
                    deps.append(dependency(call) if call else None)
                declared.append((str(item['name']), deps))
        except Exception as exc:  # untrusted YAML: any failure means "unknown", never "none"
            problems.append(f'cannot read {esc(path)} ({esc(type(exc).__name__)})')
    return declared, problems


def resolve(dep, base, head, known):
    """Datasets one depends_on entry names; empty when the lineage report does not cover it."""
    if dep is None:
        return set()
    kind, args = dep
    if kind == 'source':
        found = {side['sources'].get(args) for side in (base, head)}
        return found & known
    model = args[-1].lower()
    found = {side['model_targets'].get(model) for side in (base, head)} - {None}
    return found or {d for d in known if d.rsplit('.', 1)[-1].lower() == model}


def exposure_lines(repo, head_sha, head, base, changed, downstream, incomplete):
    declared, problems = exposures(repo, head_sha, head['files'])
    lines = [f'- Cannot determine: {p}' for p in problems]
    if not declared:
        return lines or ['No dbt exposures: none declared under dbt/models.']
    affected = {d for d, _ in changed} | {i['column'].rsplit('.', 1)[0] for i in downstream}
    known = set()
    for side in (base, head):
        known |= {d for d, _ in build_edges(side['report'])[1]} | set(side['targets'])
    for title, deps in declared[:MAX_ROWS]:
        hits, missing = set(), set()
        for dep in deps:
            label = '.'.join(dep[1]) if dep else '(unreadable ref)'
            datasets = resolve(dep, base, head, known)
            if datasets & affected:
                hits.add(label)
            elif not datasets:
                missing.add(label)
        if hits:
            lines.append(f"- Affected: {esc(title)} (depends on {', '.join(map(esc, sorted(hits)))})")
        if missing:
            lines.append(f"- Cannot determine: {esc(title)} depends on {', '.join(map(esc, sorted(missing)))},"
                         ' not covered by the lineage report')
        elif not deps:
            lines.append(f'- Cannot determine: {esc(title)} declares no depends_on')
    if len(declared) > MAX_ROWS:
        lines.append(f'- Cannot determine: {len(declared) - MAX_ROWS} more exposures not shown')
    if not lines:
        lines = ['Cannot determine: analysis is incomplete.' if incomplete
                 else 'No declared exposure is downstream of a detected change.']
    elif incomplete:
        lines.append('- Cannot determine: analysis is incomplete, so exposures not listed may be affected.')
    return lines


def table(header, rows):
    if not rows:
        return []
    lines = [header, '|---' * (header.count('|') - 1) + '|'] + rows[:MAX_ROWS]
    if len(rows) > MAX_ROWS:
        lines += ['', f'{len(rows) - MAX_ROWS} more rows not shown.']
    return lines


def summarize(repo, base_sha, head_sha):
    if not SHA.fullmatch(base_sha) or not SHA.fullmatch(head_sha):
        raise Incomplete('base or head commit id is unavailable')
    try:
        merge_base = git(repo, 'merge-base', base_sha, head_sha).decode('ascii').strip()
    except subprocess.CalledProcessError as exc:
        raise Incomplete('the base commit is not available in this checkout') from exc
    notes = set()
    base = snapshot(repo, merge_base, 'base', notes)
    head = snapshot(repo, head_sha, 'head', notes)
    diff = git(repo, 'diff', '--name-only', '--no-renames', '-z', merge_base, head_sha)
    paths = [p for p in diff.decode('utf-8', 'replace').split('\0') if p]
    for path in paths:
        covered = path in head['inputs'] if path in head['files'] else path in base['inputs']
        if relevant(path) and not covered:
            notes.add(f'changed file {esc(path)} is not covered by the lineage report')
    for path, _ in sorted(set(base['other']) ^ set(head['other'])):
        notes.add(f'a changed statement in {esc(path)} is not analysed')
    changed = changed_columns(base, head, notes)
    underived(base, head, [p for p in paths if relevant(p)], changed, notes)
    unrulable(base, head, changed, notes)
    downstream = downstream_columns(base, head, changed, notes)
    unresolved = unresolved_items(head['report']) if changed or notes else []
    incomplete = bool(notes or unresolved)

    if incomplete:
        verdict = '**Cannot determine complete impact: unresolved analysis.** The lists below are a lower bound.'
    elif not changed:
        verdict = 'No column changes detected between the merge base and the head.'
    else:
        verdict = f'{len(changed)} changed columns, {len(downstream)} downstream columns (static analysis).'
    lines = ['## Column lineage impact (informational)', '', verdict]
    if notes:
        lines += [''] + [f'- {n}' for n in sorted(notes)[:MAX_ROWS]]
    lines += ['', '### Changed columns', '']
    lines += table('| Column | Change |', [f"| {esc(d + '.' + c)} | {', '.join(sorted(changed[(d, c)]))} |"
                                          for d, c in sorted(changed)]) or ['None detected.']
    lines += ['', '### Affected downstream columns', '',
              'Value lineage only: row-set effects of filters, joins or deduplication on downstream'
              ' aggregates such as count are not traced.', '']
    lines += table('| Depth | Column | Path |',
                   [f"| {d['depth']} | {esc(d['column'])} | {' to '.join(map(esc, d['path']))} |"
                    for d in downstream]) \
        or ['Cannot determine.' if incomplete else 'No resolved downstream columns.']
    if unresolved:
        lines += ['', '### Unresolved in the head report', '']
        lines += table('| Target | Column | File | Reasons |',
                       [f"| {esc(u['target'])} | {esc(u['column'] or '(whole statement)')} | {esc(u['path'])}"
                        f" | {esc('; '.join(map(str, u['reasons'])))} |" for u in unresolved])
    lines += ['', '### Exposures', '']
    lines += exposure_lines(repo, head_sha, head, base, changed, downstream, incomplete)
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        text = summarize(args.repo, os.environ.get('BASE_SHA', ''), os.environ.get('HEAD_SHA', ''))
    except Exception as exc:  # informational step: report the gap instead of failing the job
        reason = str(exc) if isinstance(exc, Incomplete) else f'analysis error ({type(exc).__name__})'
        if not isinstance(exc, Incomplete):
            # The traceback may quote pull-request text, so workflow commands are disabled around it.
            token = secrets.token_hex(16)
            sys.stderr.write(f'::stop-commands::{token}\n{traceback.format_exc()}::{token}::\n')
            sys.stderr.flush()
            print('::warning::Column lineage impact analysis crashed; see the step log.', flush=True)
        text = ('## Column lineage impact (informational)\n\n'
                f'**Cannot determine impact: unresolved.** {esc(reason)}.\n')
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as handle:
            handle.write(text)
        print('column lineage impact written to the job summary')
    else:
        print(text, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
