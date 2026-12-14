#!/usr/bin/env python3
"""Downstream impact report over the static column-lineage report (Issue #88).

Reads docs/generated/column-lineage.json (offline, no cluster, no SQL execution)
and lists every column that transitively depends on a changed source column.
Edges the extractor could not resolve are reported explicitly as unresolved:
they are never dropped, because the report blanks the sources of an unknown
output, so "no edge found" does not prove "no impact". Output is deterministic
(sorted, no timestamps).
"""

import argparse
import json
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / 'docs/generated/column-lineage.json'
UNRESOLVED_TEXT = 'unresolved - cannot rule out impact'


def load_report(path):
    """Load and structurally validate the lineage report; raise ValueError."""
    try:
        report = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'cannot read lineage report {path}: {exc}') from exc
    if not isinstance(report, dict) or report.get('version') != 1:
        raise ValueError('unsupported lineage report: expected version 1')
    transformations = report.get('transformations')
    if not isinstance(transformations, list):
        raise ValueError('malformed lineage report: transformations must be a list')
    for t in transformations:
        if not isinstance(t, dict) or not isinstance(t.get('target'), str) \
                or t.get('status') not in ('resolved', 'unknown') \
                or not isinstance(t.get('columns'), list):
            raise ValueError('malformed lineage report: bad transformation entry')
        for c in t['columns']:
            if not isinstance(c, dict) or not isinstance(c.get('target_column'), str) \
                    or c.get('status') not in ('resolved', 'unknown') \
                    or not isinstance(c.get('sources'), list):
                raise ValueError('malformed lineage report: bad column entry')
            for s in c['sources']:
                if not isinstance(s, dict) or not isinstance(s.get('dataset'), str) \
                        or not isinstance(s.get('column'), str):
                    raise ValueError('malformed lineage report: bad source entry')
    return report


def split_column(text):
    """'dataset.column' -> (dataset, column); the dataset itself may contain dots."""
    if not isinstance(text, str) or '.' not in text:
        raise ValueError(f'expected <dataset>.<column>, got {text!r}')
    dataset, column = text.rsplit('.', 1)
    if not dataset or not column:
        raise ValueError(f'expected <dataset>.<column>, got {text!r}')
    return dataset, column


def unresolved_items(report):
    """Every unknown transformation or column, sorted; sources are blank for these."""
    items = []
    for t in report['transformations']:
        base = {'path': t.get('path', ''), 'statement': t.get('statement', 0), 'target': t['target']}
        if t['status'] != 'resolved':
            items.append({**base, 'column': None, 'reasons': sorted(t.get('reasons') or []) or ['no reason recorded'],
                          'status': 'unknown', 'impact': UNRESOLVED_TEXT})
        for c in t['columns']:
            if c['status'] != 'resolved' and t['status'] == 'resolved':
                items.append({**base, 'column': c['target_column'],
                              'reasons': sorted(c.get('reasons') or []) or ['no reason recorded'],
                              'status': 'unknown', 'impact': UNRESOLVED_TEXT})
    items.sort(key=lambda i: (i['path'], i['statement'], i['target'], i['column'] or ''))
    return items


def build_edges(report):
    """Resolved edges: (src_dataset, src_col) -> sorted list of edge dicts."""
    edges = {}
    nodes = set()
    for t in report['transformations']:
        for c in t['columns']:
            to = (t['target'], c['target_column'])
            nodes.add(to)
            if c['status'] != 'resolved' or t['status'] != 'resolved':
                continue
            for s in c['sources']:
                frm = (s['dataset'], s['column'])
                nodes.add(frm)
                edges.setdefault(frm, []).append({
                    'to': to, 'path': t.get('path', ''), 'statement': t.get('statement', 0),
                    'expression': c.get('expression', '')})
    for frm in edges:
        edges[frm].sort(key=lambda e: (e['to'], e['path'], e['statement']))
    return edges, nodes


def load_aliases(path):
    """Registry id -> report dataset names, from policies/column-lineage-sources.yaml."""
    try:
        import yaml
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    except ImportError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f'cannot read {path}: {exc}') from exc
    aliases = {}
    datasets = (data or {}).get('datasets') if isinstance(data, dict) else None
    for name, spec in sorted((datasets or {}).items()):
        if isinstance(spec, dict):
            rid = spec.get('table') or spec.get('transport')
            if isinstance(rid, str):
                aliases.setdefault(rid, []).append(name)
    return aliases


def impact(report, column, rename=None, new_type=None, aliases=None):
    """Transitive downstream impact of changing `column` ('dataset.column')."""
    if rename is not None and new_type is not None:
        raise ValueError('--rename and --type are mutually exclusive')
    for label, value in (('rename', rename), ('type', new_type)):
        if value is not None and not value.strip():
            raise ValueError(f'--{label} must not be empty')
    start = split_column(column)
    edges, nodes = build_edges(report)
    starts = [start] if start in nodes else [(d, start[1]) for d in (aliases or {}).get(start[0], [])
                                              if (d, start[1]) in nodes]
    if not starts:
        raise ValueError(f'{column} does not appear in the lineage report (names are the report dataset names, '
                         'or registry ids listed in policies/column-lineage-sources.yaml)')
    kind = 'rename' if rename is not None else 'type-change' if new_type is not None else 'change'
    seen = {st: (0, [st], None) for st in starts}
    queue = deque(starts)
    while queue:
        node = queue.popleft()
        depth, path, _ = seen[node]
        for edge in edges.get(node, []):
            if edge['to'] not in seen:
                seen[edge['to']] = (depth + 1, path + [edge['to']], edge)
                queue.append(edge['to'])
    downstream = []
    for node, (depth, path, edge) in seen.items():
        if node in starts:
            continue
        if depth == 1:
            how = {'rename': 'direct reference: expression must use the new name',
                   'type-change': 'direct reference: expression is evaluated on the new type',
                   'change': 'direct reference: expression reads the changed column'}[kind]
        else:
            how = 'transitive: affected only through the upstream output above'
        downstream.append({
            'column': f'{node[0]}.{node[1]}', 'depth': depth,
            'path': [f'{n[0]}.{n[1]}' for n in path],
            'status': 'known', 'expression': edge['expression'],
            'file': edge['path'], 'statement': edge['statement'], 'impact': how})
    downstream.sort(key=lambda d: (d['depth'], d['column']))
    result = {'change': {'column': column, 'kind': kind}, 'downstream': downstream,
              'unresolved': unresolved_items(report),
              'unresolved_note': ('The extractor blanks the sources of unknown outputs, so each unresolved '
                                  'entry may read the changed column; none can be ruled out.')}
    if starts != [start]:
        result['change']['resolved_as'] = [f'{d}.{c}' for d, c in starts]
    if rename is not None:
        result['change']['new_name'] = rename
    if new_type is not None:
        result['change']['new_type'] = new_type
    return result


def to_json(result):
    return json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + '\n'


def to_markdown(result):
    change = result['change']
    head = f"# Column impact: `{change['column']}` ({change['kind']}"
    if 'new_name' in change:
        head += f", new name `{change['new_name']}`"
    if 'new_type' in change:
        head += f", new type `{change['new_type']}`"
    lines = [head + ')', '', '## Downstream (resolved)', '']
    if result['downstream']:
        lines += ['| Depth | Column | Path | Impact |', '|---|---|---|---|']
        for d in result['downstream']:
            lines.append(f"| {d['depth']} | `{d['column']}` | {' -> '.join(f'`{p}`' for p in d['path'])}"
                         f" | {d['impact']} (`{d['file']}` statement {d['statement']}) |")
    else:
        lines.append('No resolved downstream columns.')
    lines += ['', '## Unresolved - cannot rule out impact', '']
    if result['unresolved']:
        lines += [result['unresolved_note'], '', '| Target | Column | Source file | Reasons | Status |', '|---|---|---|---|---|']
        for u in result['unresolved']:
            col = f"`{u['column']}`" if u['column'] else '(whole statement)'
            lines.append(f"| `{u['target']}` | {col} | `{u['path']}` statement {u['statement']}"
                         f" | {'; '.join(u['reasons'])} | {u['impact']} |")
    else:
        lines.append('None in the report.')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=DEFAULT_REPORT)
    parser.add_argument('--sources', type=Path, default=ROOT / 'policies/column-lineage-sources.yaml')
    parser.add_argument('--column', required=True, help='changed source column as <dataset>.<column>')
    parser.add_argument('--rename', help='new column name')
    parser.add_argument('--type', dest='new_type', help='new column type')
    parser.add_argument('--format', choices=('json', 'markdown'), default='json')
    args = parser.parse_args(argv)
    try:
        result = impact(load_report(args.report), args.column, args.rename, args.new_type,
                        load_aliases(args.sources) if args.sources.exists() else {})
    except ValueError as exc:
        print(f'column lineage impact FAIL: {exc}', file=sys.stderr)
        return 2
    print(to_json(result) if args.format == 'json' else to_markdown(result), end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
