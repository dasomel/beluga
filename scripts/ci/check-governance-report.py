#!/usr/bin/env python3
"""Generate/check the static governance report from the data-standards registry (Issue #19, task 2).

Every value comes from policies/data-standards.yaml and contracts/*.json; nothing is hand-kept.
Per registry table and transport: owner, steward, classification, retention, the declared
freshness target (never a measurement: `freshness_status` is always `not-measured`), column
count, declared lineage (direct `derived_from`, transitive upstream and roots, direct
downstreams) and the data contracts that name the entry through `beluga.registry`.

Fails closed: the registry lineage checks of check-data-standards.py (unknown `derived_from`
id, cycle, missing root/derived_from, transport evidence) must pass, and every contract must
link to an existing registry table. Evidence grade: static (declared metadata, not runtime).
"""

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path('docs/generated/governance-report.json')
REGISTRY = Path('policies/data-standards.yaml')
CONTRACTS_DIR = Path('contracts')
FRESHNESS_STATUS = 'not-measured'


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts/ci' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


standards = _load('governance_data_standards', 'check-data-standards.py')
contracts_gate = _load('governance_data_contracts', 'check-data-contracts.py')


def _entries(policy):
    """Registry nodes keyed by id: tables first-class, transports as carriers."""
    entries = {}
    for table in policy['tables']:
        if not isinstance(table, dict) or not isinstance(table.get('id'), str):
            raise ValueError('registry tables require an id')
        if table['id'] in entries:
            raise ValueError(f"duplicate registry table id: {table['id']}")
        metadata = table.get('metadata') if isinstance(table.get('metadata'), dict) else {}
        columns = table.get('columns') if isinstance(table.get('columns'), dict) else {}
        entries[table['id']] = {
            'id': table['id'],
            'kind': 'table',
            'owner': metadata.get('owner'),
            'steward': metadata.get('steward'),
            'classification': metadata.get('classification'),
            'retention': metadata.get('retention'),
            'freshness_target': metadata.get('freshness'),
            'column_count': len(columns),
            'root': table.get('root'),
            'derived_from': list(table.get('derived_from') or []),
        }
    for transport in policy['transport_sources']:
        # lineage_errors already rejected malformed transports before this runs.
        entries[transport['id']] = {
            'id': transport['id'],
            'kind': transport.get('kind'),
            'owner': None,
            'steward': None,
            'classification': transport.get('classification'),
            'retention': None,
            'freshness_target': None,
            'column_count': None,
            'root': transport.get('root'),
            'derived_from': list(transport.get('derived_from') or []),
        }
    return entries


def _contracts(root, entries):
    paths = sorted(root / rel for rel in contracts_gate.contract_tree.files(root)
                   if Path(rel).parent == CONTRACTS_DIR and rel.endswith('.json'))
    found, errors = [], []
    for path in paths:
        rel = path.relative_to(root).as_posix()
        try:
            contract = contracts_gate.load_contract(path)
        except (OSError, ValueError) as exc:
            errors.append(f'{rel}: cannot load contract: {exc}')
            continue
        if not isinstance(contract, dict):
            errors.append(f'{rel}: contract must be a JSON object')
            continue
        if not isinstance(contract.get('customProperties', []), list):
            errors.append(f'{rel}: customProperties must be a list')
            continue
        registry_id = contracts_gate.contract_registry_id(contract)
        if registry_id is None:
            errors.append(f"{rel}: no registry link (customProperties beluga.registry '{REGISTRY.as_posix()}#<table id>')")
            continue
        if registry_id not in entries:
            errors.append(f'{rel}: beluga.registry references unknown registry id {registry_id}')
            continue
        if entries[registry_id]['kind'] != 'table':
            errors.append(f'{rel}: beluga.registry references {registry_id}, a transport, not a registry table')
            continue
        found.append({'path': rel, 'registry_id': registry_id, 'id': contract.get('id'),
                      'name': contract.get('name'), 'version': contract.get('version'),
                      'status': contract.get('status')})
    return found, errors, paths


def generate(root):
    registry_path = root / REGISTRY
    policy = standards.load_policy(registry_path)
    errors = standards.lineage_errors(root, policy)
    if errors:
        raise ValueError('registry lineage is invalid: ' + '; '.join(errors))
    entries = _entries(policy)
    contracts, contract_errors, contract_paths = _contracts(root, entries)
    if contract_errors:
        raise ValueError('; '.join(contract_errors))

    downstream = {node: [] for node in entries}
    for node, entry in entries.items():
        for parent in entry['derived_from']:
            downstream[parent].append(node)
    upstream_cache = {}

    def upstream(node):
        # lineage_errors proved the graph acyclic and every reference declared.
        if node not in upstream_cache:
            seen = set()
            for parent in entries[node]['derived_from']:
                seen.add(parent)
                seen |= upstream(parent)
            upstream_cache[node] = seen
        return upstream_cache[node]

    report_entries = []
    for node in sorted(entries):
        entry = entries[node]
        ancestors = upstream(node)
        report_entries.append({
            'id': node,
            'kind': entry['kind'],
            'owner': entry['owner'],
            'steward': entry['steward'],
            'classification': entry['classification'],
            'retention': entry['retention'],
            'freshness_target': entry['freshness_target'],
            'freshness_status': FRESHNESS_STATUS,
            'column_count': entry['column_count'],
            'lineage': {
                'root': entry['root'],
                'derived_from': sorted(entry['derived_from']),
                'upstream': sorted(ancestors),
                'upstream_roots': sorted(a for a in ancestors if not entries[a]['derived_from']),
                'downstream': sorted(downstream[node]),
            },
            'contracts': sorted(
                ({k: c[k] for k in ('id', 'name', 'path', 'status', 'version')} for c in contracts if c['registry_id'] == node),
                key=lambda c: (c['path'], str(c['id']))),
        })

    inputs = [{'path': p.relative_to(root).as_posix(), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
              for p in [registry_path, *contract_paths]]
    return {
        'version': 1,
        'source': 'static',
        'evidence': 'declared registry and contracts; not runtime lineage, not measured freshness, no consumers',
        'inputs': sorted(inputs, key=lambda item: item['path']),
        'entries': report_entries,
    }


def render(report):
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, help='write JSON (default: stdout)')
    parser.add_argument('--check', action='store_true', help='compare against the committed report')
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        report = generate(root)
        text = render(report)
        if args.check:
            expected = args.output or root / REPORT
            try:
                current = expected.read_text(encoding='utf-8')
            except FileNotFoundError:
                raise ValueError(f'missing report: {expected}; generate it with '
                                 f'scripts/ci/check-governance-report.py --output {REPORT}') from None
            if current != text:
                raise ValueError(f'stale or tampered report: {expected}; regenerate it with '
                                 f'scripts/ci/check-governance-report.py --output {REPORT}')
            with_contract = sum(1 for entry in report['entries'] if entry['contracts'])
            print(f"PASS: governance report matches {len(report['entries'])} registry entries "
                  f"({with_contract} with a contract); freshness is a declared target, not measured")
        elif args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding='utf-8')
        else:
            print(text, end='')
        return 0
    except (OSError, ValueError) as exc:
        print(f'governance report FAIL: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
