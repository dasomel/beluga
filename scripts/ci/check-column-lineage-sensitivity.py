#!/usr/bin/env python3
"""Column-level sensitivity propagation over the static lineage report (Issue #88).

Joins docs/generated/column-lineage.json with the column classifications in
policies/data-standards.yaml (via policies/column-lineage-sources.yaml for
connector-local source datasets). Fails closed when:
  - a sensitive source column flows into a downstream column declared with a
    lower or absent classification (sensitivity-downgrade / target-undeclared);
  - a source column, or its dataset, has no resolvable classification
    (source-unclassified);
  - an edge is unresolved (unknown) and not on the reviewed allowlist in
    policies/column-lineage-sources.yaml (unresolved-unreviewed), or an
    allowlisted one targets a sensitive table (unresolved-sensitive); an
    allowlist entry matching no unresolved edge fails (allowlist-stale).
Each allowlist entry is pinned to the exact reviewed statement by `statement_sha256`
(sha256 of the normalised statement text, see scripts/lineage/sql_lineage.py
statement_hash); an edited statement, or an additional unknown statement under the
same path/target, no longer matches. An exact duplicate of a reviewed statement
has the same hash and is covered by its entry. `--print-hashes` lists the hash a reviewer pastes.
The report must also be fresh (regenerated from the SQL files) and non-empty.
Offline and static: it proves declared metadata is consistent with the static
report, not that runtime data is masked. Names are matched exactly.
"""

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print('error: install requirements-ci.txt with --require-hashes for PyYAML', file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from column_lineage_impact import load_report  # noqa: E402
sys.path.insert(0, str(ROOT / 'scripts/lineage'))
from sql_lineage import statement_hashes  # noqa: E402

REPORT = Path('docs/generated/column-lineage.json')
POLICY = Path('policies/data-standards.yaml')
SOURCES = Path('policies/column-lineage-sources.yaml')
SHA256 = re.compile(r'[0-9a-f]{64}')


def file_statement_hash(root):
    """Provider (path, statement index) -> hash, read from the SQL file by path.

    A dbt model is pinned by its raw bytes (Jinja inside a SQL comment still renders) plus the
    files that decide what it reads: project, profile and model properties (sources.yml).
    """
    cache = {}

    def lookup(path, index):
        if path not in cache:
            try:
                if path.startswith('dbt/'):
                    dbt = Path(root) / 'dbt'
                    files = [Path(root) / path, dbt / 'dbt_project.yml', dbt / 'profiles.yml',
                             *sorted((dbt / 'models').rglob('*.yml')), *sorted((dbt / 'models').rglob('*.yaml'))]
                    digest = hashlib.sha256()
                    for file in files:
                        data = file.read_bytes()
                        digest.update(f'{file.relative_to(root).as_posix()}\0{len(data)}\0'.encode() + data)
                    cache[path] = {1: digest.hexdigest()}
                else:
                    cache[path] = statement_hashes((Path(root) / path).read_text(encoding='utf-8'))
            except (OSError, UnicodeError, TypeError):
                cache[path] = {}
        return cache[path].get(index)
    return lookup


def load_yaml(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f'cannot read {path}: {exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected a mapping')
    return data


def classification_ranks(policy):
    order = (policy.get('metadata') or {}).get('classifications')
    if not isinstance(order, list) or len(order) < 2 or not all(isinstance(c, str) for c in order):
        raise ValueError('data-standards metadata.classifications must list at least two ordered classes')
    return {name: index for index, name in enumerate(order)}


def check(report, policy, mapping, statement_hash=None):
    """Return (violations, notes), both sorted lists of strings.

    statement_hash(path, index) -> sha256 of the normalised statement or None; without it
    no allowlist entry can match (fail closed).
    """
    statement_hash = statement_hash or (lambda path, index: None)
    ranks = classification_ranks(policy)
    tables = {t['id']: t for t in policy.get('tables') or []}
    transports = {t['id']: t for t in policy.get('transport_sources') or []}
    datasets = mapping.get('datasets') or {}
    if not isinstance(datasets, dict):
        raise ValueError('column-lineage-sources datasets must be a mapping')
    violations, notes = [], []

    def rank(name):
        return ranks.get(name)

    for name, spec in sorted(datasets.items()):
        ok = isinstance(spec, dict) and (('table' in spec) != ('transport' in spec))
        if not ok or (spec.get('table') not in tables if 'table' in spec else spec.get('transport') not in transports):
            violations.append(f'[source-map-invalid] dataset {name}: must name exactly one existing registry table or transport')

    def table_for_ddl(path, ddl):
        spec = datasets.get(ddl)
        if isinstance(spec, dict) and spec.get('table') in tables:
            return tables[spec['table']]
        exact = [t for t in tables.values() if t.get('ddl_object') == ddl and t.get('source') == path]
        if len(exact) == 1:
            return exact[0]
        loose = [t for t in tables.values() if t.get('ddl_object') == ddl]
        return loose[0] if len(loose) == 1 else None

    def source_class(dataset, column):
        spec = datasets.get(dataset)
        if isinstance(spec, dict) and 'transport' in spec:
            return (transports.get(spec['transport']) or {}).get('classification')
        table = tables.get(spec['table']) if isinstance(spec, dict) and 'table' in spec else None
        if table is None:
            matches = [t for t in tables.values() if t.get('ddl_object') == dataset]
            table = matches[0] if len(matches) == 1 else None
        if table is None:
            return None
        return ((table.get('columns') or {}).get(column) or {}).get('classification')

    allow, used = {}, set()
    for entry in mapping.get('unresolved_allowlist') or []:
        ok = isinstance(entry, dict) and isinstance(entry.get('path'), str) and isinstance(entry.get('target'), str) \
            and entry.get('reviewed') is True and isinstance(entry.get('reason'), str) and entry['reason'].strip() \
            and isinstance(entry.get('statement_sha256'), str) and SHA256.fullmatch(entry['statement_sha256']) is not None
        if not ok:
            violations.append(f'[allowlist-invalid] {entry!r}: needs path, target, optional column, reviewed: true, a non-empty reason and statement_sha256 (64 lowercase hex; run check-column-lineage-sensitivity.py --print-hashes)')
            continue
        allow[(entry['path'], entry['target'], entry.get('column'), entry['statement_sha256'])] = entry
    lowest = min(ranks.values())
    if not report['transformations']:
        raise ValueError('lineage report has no transformations; refusing to pass on an empty report')
    for t in report['transformations']:
        where = f"{t.get('path', '?')} statement {t.get('statement', '?')} -> {t['target']}"
        target_table = table_for_ddl(t.get('path'), t['target'])
        if t['status'] != 'resolved' or any(c['status'] != 'resolved' for c in t['columns']):
            bad = [None] if t['status'] != 'resolved' else [c['target_column'] for c in t['columns'] if c['status'] != 'resolved']
            for col in bad:
                label = f'{where}.{col}' if col else where
                digest = statement_hash(t.get('path'), t.get('statement'))
                key = (t.get('path'), t['target'], col, digest)
                entry = allow.get(key)
                if entry is None:
                    violations.append(f'[unresolved-unreviewed] {label}: unresolved lineage (cannot rule out impact) with no reviewed allowlist entry '
                                      f'pinned to this statement (statement_sha256 {digest}) in policies/column-lineage-sources.yaml')
                    continue
                used.add(key)
                if target_table is not None:
                    cols = target_table.get('columns') or {}
                    considered = [cols.get(col)] if col and col in cols else list(cols.values())
                    table_class = rank((target_table.get('metadata') or {}).get('classification'))
                    if any(rank((c or {}).get('classification')) is None or rank(c['classification']) > lowest for c in considered) \
                            or table_class is None or table_class > lowest:
                        violations.append(f'[unresolved-sensitive] {label}: allowlisted unresolved lineage targets sensitive registry table {target_table["id"]}')
                        continue
                notes.append(f'unresolved, reviewed allowlist ({entry["reason"]}): {label}')
        # A partly unknown transformation still propagates each column that did resolve.
        for c in t['columns']:
            if c['status'] != 'resolved':
                continue
            target_cols = (target_table.get('columns') or {}) if target_table else {}
            target_class = (target_cols.get(c['target_column']) or {}).get('classification')
            for s in c['sources']:
                label = f"{where}.{c['target_column']} <- {s['dataset']}.{s['column']}"
                src = source_class(s['dataset'], s['column'])
                if rank(src) is None:
                    violations.append(f'[source-unclassified] {label}: source column has no declared classification; cannot rule out sensitivity')
                    continue
                if rank(src) <= lowest:
                    continue
                if target_table is None or c['target_column'] not in target_cols:
                    violations.append(f'[target-undeclared] {label}: {src} source flows into a column with no declared classification')
                elif rank(target_class) is None or rank(target_class) < rank(src):
                    violations.append(f'[sensitivity-downgrade] {label}: {src} source flows into a column declared {target_class}')
    for key in sorted(set(allow) - used, key=str):
        violations.append(f'[allowlist-stale] {key[0]} -> {key[1]}{"." + key[2] if key[2] else ""} (statement_sha256 {key[3]}): '
                          'allowlist entry matches no unresolved edge with that exact statement text in the report')
    return sorted(set(violations)), sorted(set(notes))


def check_fresh(root, report_path):
    """Same comparison as check-column-lineage.py --check: committed == regenerated."""
    spec = importlib.util.spec_from_file_location('column_lineage_gen', ROOT / 'scripts/ci/check-column-lineage.py')
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    text = json.dumps(gen.generate(root), ensure_ascii=False, indent=2) + '\n'
    if Path(report_path).read_text(encoding='utf-8') != text:
        raise ValueError(f'stale or tampered report: {report_path}; regenerate it with check-column-lineage.py')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--sources', type=Path)
    parser.add_argument('--print-hashes', action='store_true',
                        help='list path/statement/target/statement_sha256 of every unresolved edge (for allowlist review) and exit')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        report_path = args.report or root / REPORT
        report = load_report(report_path)
        check_fresh(root, report_path)
        lookup = file_statement_hash(root)
        if args.print_hashes:
            for t in report['transformations']:
                if t['status'] != 'resolved' or any(c['status'] != 'resolved' for c in t['columns']):
                    cols = [None] if t['status'] != 'resolved' else [c['target_column'] for c in t['columns'] if c['status'] != 'resolved']
                    for col in cols:
                        print(f"{t.get('path')} statement {t.get('statement')} target {t['target']}"
                              f"{' column ' + col if col else ''} statement_sha256 {lookup(t.get('path'), t.get('statement'))}")
            return 0
        policy = load_yaml(args.policy or root / POLICY)
        mapping = load_yaml(args.sources or root / SOURCES)
        violations, notes = check(report, policy, mapping, lookup)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f'column lineage sensitivity FAIL: {exc}', file=sys.stderr)
        return 1
    if violations:
        for v in violations:
            print(f'column lineage sensitivity FAIL: {v}', file=sys.stderr)
        return 1
    for n in notes:
        print(f'note: {n}')
    edges = sum(len(c['sources']) for t in report['transformations'] for c in t['columns'])
    print(f'PASS: column sensitivity propagation holds over {edges} resolved column edges '
          f'({len(notes)} unresolved, reviewed allowlist)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
