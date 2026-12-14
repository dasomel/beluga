#!/usr/bin/env python3
"""Column-level sensitivity propagation over the static lineage report (Issue #88).

Joins docs/generated/column-lineage.json with the column classifications in
policies/data-standards.yaml (via policies/column-lineage-sources.yaml for
connector-local source datasets). Fails closed when:
  - a sensitive source column flows into a downstream column declared with a
    lower or absent classification (sensitivity-downgrade / target-undeclared);
  - a source column, or its dataset, has no resolvable classification
    (source-unclassified);
  - an edge is unresolved (unknown) and its target may carry sensitive data or
    cannot be classified (unresolved-sensitive / unresolved-unclassified-target).
Offline and static: it proves declared metadata is consistent with the static
report, not that runtime data is masked. Names are matched exactly.
"""

import argparse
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

REPORT = Path('docs/generated/column-lineage.json')
POLICY = Path('policies/data-standards.yaml')
SOURCES = Path('policies/column-lineage-sources.yaml')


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


def check(report, policy, mapping):
    """Return (violations, notes), both sorted lists of strings."""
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

    lowest = min(ranks.values())
    for t in report['transformations']:
        where = f"{t.get('path', '?')} statement {t.get('statement', '?')} -> {t['target']}"
        target_table = table_for_ddl(t.get('path'), t['target'])
        if t['status'] != 'resolved' or any(c['status'] != 'resolved' for c in t['columns']):
            bad = [None] if t['status'] != 'resolved' else [c['target_column'] for c in t['columns'] if c['status'] != 'resolved']
            for col in bad:
                label = f'{where}.{col}' if col else where
                if target_table is None:
                    violations.append(f'[unresolved-unclassified-target] {label}: unresolved lineage into a target with no registry entry; cannot rule out sensitive data')
                    continue
                cols = target_table.get('columns') or {}
                considered = [cols.get(col)] if col and col in cols else list(cols.values())
                sensitive = [c for c in considered if rank((c or {}).get('classification')) is None
                             or rank(c['classification']) > lowest]
                table_class = rank((target_table.get('metadata') or {}).get('classification'))
                if sensitive or table_class is None or table_class > lowest:
                    violations.append(f'[unresolved-sensitive] {label}: unresolved lineage (cannot rule out impact) into sensitive registry table {target_table["id"]}')
                else:
                    notes.append(f'unresolved, non-sensitive target {target_table["id"]}: {label}')
        if t['status'] != 'resolved':
            continue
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
    return sorted(set(violations)), sorted(set(notes))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--sources', type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        report = load_report(args.report or root / REPORT)
        policy = load_yaml(args.policy or root / POLICY)
        mapping = load_yaml(args.sources or root / SOURCES)
        violations, notes = check(report, policy, mapping)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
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
          f'({len(notes)} unresolved, non-sensitive)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
