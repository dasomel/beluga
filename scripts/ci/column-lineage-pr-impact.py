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
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/lineage'))
from column_lineage_impact import build_edges, impact, load_report, unresolved_items  # noqa: E402
from sql_lineage import closing, identifier, name, schema, split, tokens  # noqa: E402

REPORT = 'docs/generated/column-lineage.json'
SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
MAX_ROWS = 200
REF = re.compile(r'\b(?:ref|source)\s*\(([^()]*)\)')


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
    if path.startswith('dbt/tests/'):
        return False
    return path.endswith('.sql') or path == 'dbt/dbt_project.yml' or path.startswith(('dbt/macros/', 'dbt/seeds/'))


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


def snapshot(repo, commit, label, notes):
    """Lineage report plus comparable DDL, transformation and leftover-statement maps of one commit."""
    files = tree(repo, commit)
    if REPORT not in files:
        raise Incomplete(f'the {label} commit has no lineage report')
    with tempfile.NamedTemporaryFile(suffix='.json') as handle:
        handle.write(blob(repo, commit, REPORT))
        handle.flush()
        report = load_report(handle.name)
    ddl, tables, targets, other, statements, digests = {}, {}, {}, [], {}, {}
    for entry in report['inputs']:
        path = entry['path']
        data = blob(repo, commit, path) if path in files else None
        if data is None or hashlib.sha256(data).hexdigest() != entry['sha256']:
            notes.add(f'the {label} lineage report is stale for {esc(path)}')
        if data is None:
            continue
        digests[path] = hashlib.sha256(data).hexdigest()
        statements[path] = split(tokens(data.decode('utf-8', 'replace')), ';')
    mapped = {}
    for t in report['transformations']:
        path, number = t.get('path'), t.get('statement')
        raw = statements.get(path, [])
        statement = raw[number - 1] if isinstance(number, int) and 0 < number <= len(raw) else None
        if statement and is_transform(statement):
            mapped.setdefault(path, set()).add(number)
            signature = shape(statement) if t['status'] == 'resolved' else ' '.join(statement)
        else:
            # Generated SQL (for example a templated model): compare the whole input file.
            mapped.setdefault(path, set()).add(None)
            signature = digests.get(path, '')
        target = targets.setdefault(t['target'], {'shapes': [], 'columns': {}, 'unknown': False})
        target['shapes'].append(signature)
        target['unknown'] |= t['status'] != 'resolved'
        for c in t['columns']:
            sources = sorted((s['dataset'], s['column']) for s in c['sources'])
            target['columns'].setdefault(c['target_column'], []).append(
                repr((c.get('expression'), sources, c['status'])))
            target['unknown'] |= c['status'] != 'resolved'
    for path, raw in statements.items():
        if None in mapped.get(path, set()):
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
                        ddl.setdefault((table, name(field[0])), []).append(' '.join(field))
                    else:
                        rest = rest + [','] + field
                tables.setdefault(table, []).append(' '.join(rest))
            elif not (is_transform(statement) and number in mapped.get(path, set())) \
                    and statement[0] not in ('grant', 'revoke') \
                    and not (statement[:2] == ['insert', 'into'] and 'select' not in statement):
                other.append((path, ' '.join(statement)))
    for target in targets.values():
        target['shapes'].sort()
        for values in target['columns'].values():
            values.sort()
    return {'report': report, 'files': files, 'inputs': set(digests), 'other': sorted(other), 'targets': targets,
            'ddl': {k: sorted(v) for k, v in ddl.items()}, 'tables': {k: sorted(v) for k, v in tables.items()}}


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
    empty = {'shapes': [], 'columns': {}, 'unknown': False}
    for target in set(base['targets']) | set(head['targets']):
        old, new = base['targets'].get(target, empty), head['targets'].get(target, empty)
        if old == new:
            continue
        if old['unknown'] or new['unknown']:
            notes.add(f'a changed transformation into {esc(target)} is unresolved')
        for column in set(old['columns']) | set(new['columns']):
            before, after = old['columns'].get(column), new['columns'].get(column)
            if before != after:
                mark((target, column), before, after, 'expression or sources changed')
            elif old['shapes'] != new['shapes']:
                mark((target, column), before, after, 'filter join or grouping changed')
    return changed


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
    """(declared [(name, [dependency names])], problems) from dbt/models/**.y*ml at head."""
    declared, problems = [], []
    paths = sorted(p for p in files if p.startswith('dbt/models/') and p.endswith(('.yml', '.yaml')))
    for path in paths:
        try:
            import yaml
            data = yaml.safe_load(blob(repo, commit, path).decode('utf-8'))
            for item in (data or {}).get('exposures') or []:
                deps = []
                for ref in item.get('depends_on') or []:
                    call = REF.search(str(ref))
                    quoted = re.findall(r'''['"]([^'"]+)['"]''',
                                        re.sub(r'\b(?:v|version)\s*=.*', '', call.group(1))) if call else []
                    deps.append(quoted[-1] if quoted else None)
                declared.append((str(item['name']), deps))
        except Exception as exc:  # untrusted YAML: any failure means "unknown", never "none"
            problems.append(f'cannot read {esc(path)} ({esc(type(exc).__name__)})')
    return declared, problems


def exposure_lines(repo, head_sha, head, base, changed, downstream, incomplete):
    declared, problems = exposures(repo, head_sha, head['files'])
    lines = [f'- Cannot determine: {p}' for p in problems]
    if not declared:
        return lines or ['No dbt exposures: none declared under dbt/models.']

    def last(dataset):
        return dataset.rsplit('.', 1)[-1].lower()

    affected = {last(d) for d, _ in changed} | {last(i['column'].rsplit('.', 1)[0]) for i in downstream}
    known = set()
    for side in (base, head):
        known |= {last(d) for d, _ in build_edges(side['report'])[1]} | {last(t) for t in side['targets']}
    for title, deps in declared[:MAX_ROWS]:
        hits = sorted({d for d in deps if d and d.lower() in affected})
        missing = sorted({d or '(unreadable ref)' for d in deps if not d or d.lower() not in known})
        if hits:
            lines.append(f"- Affected: {esc(title)} (depends on {', '.join(map(esc, hits))})")
        if missing:
            lines.append(f"- Cannot determine: {esc(title)} depends on {', '.join(map(esc, missing))},"
                         ' not covered by the lineage report')
        elif not deps:
            lines.append(f'- Cannot determine: {esc(title)} declares no depends_on')
    if len(declared) > MAX_ROWS:
        lines.append(f'- Cannot determine: {len(declared) - MAX_ROWS} more exposures not shown')
    if not lines:
        lines = ['Cannot determine: analysis is incomplete.' if incomplete
                 else 'No declared exposure directly depends on a dataset with a detected change.']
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
    for path in diff.decode('utf-8', 'replace').split('\0'):
        covered = path in head['inputs'] if path in head['files'] else path in base['inputs']
        if path and relevant(path) and not covered:
            notes.add(f'changed file {esc(path)} is not covered by the lineage report')
    for path, _ in sorted(set(base['other']) ^ set(head['other'])):
        notes.add(f'a changed statement in {esc(path)} is not analysed')
    changed = changed_columns(base, head, notes)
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
    lines += ['', '### Affected downstream columns', '']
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
