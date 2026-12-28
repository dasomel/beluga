// @vitest-environment jsdom
// Automated accessibility smoke (issue #28, ADR-0003 WCAG 2.2 AA target).
// axe-core is a devDependency only (MPL-2.0, unmodified, never bundled or redistributed).
// jsdom has no layout engine, so color-contrast cannot be evaluated here; that stays a manual
// pass (RELEASING.md). Everything else in the default axe rule set runs.
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import axe from 'axe-core';
import { afterEach, describe, expect, it } from 'vitest';
import { getTranslations } from './i18n/getTranslations';
import { DataTable, DataTableColumnDef } from './components/DataTable';
import { StatusBadge } from './components/StatusBadge';
import { TopologyGraph } from './components/graph';

interface Row {
  id: string;
  name: string;
}

const columns: DataTableColumnDef<Row>[] = [
  { accessorKey: 'id', header: 'ID', cell: (info) => info.getValue() },
  { accessorKey: 'name', header: 'Name', cell: (info) => info.getValue() },
];
const data: Row[] = [
  { id: '1', name: 'Alpha' },
  { id: '2', name: 'Beta' },
];

async function violationsFor(html: string): Promise<string[]> {
  document.body.innerHTML = `<main>${html}</main>`;
  const result = await axe.run(document.body, { rules: { 'color-contrast': { enabled: false } } });
  return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
}

afterEach(() => {
  document.body.innerHTML = '';
});

describe('axe-core accessibility smoke', () => {
  for (const locale of ['en-US', 'ko-KR'] as const) {
    const t = getTranslations(locale);

    it(`DataTable has no violations (${locale})`, async () => {
      const html = renderToStaticMarkup(
        <DataTable data={data} columns={columns} t={t} locale={locale} ariaLabel="Test Data Grid" />,
      );
      expect(await violationsFor(html)).toEqual([]);
    });

    it(`StatusBadge has no violations for every status (${locale})`, async () => {
      const html = renderToStaticMarkup(
        <div>
          {(['healthy', 'degraded', 'stale', 'unknown', 'unavailable'] as const).map((s) => (
            <StatusBadge key={s} status={s} t={t} />
          ))}
        </div>,
      );
      expect(await violationsFor(html)).toEqual([]);
    });
  }

  it('graph nodes are named by their visible text (WCAG 2.5.3)', () => {
    const nodes = [{ id: 'a', title: 'Kafka', badge: 'streaming', subtitle: 'orders', status: 'healthy' as const, position: { x: 0, y: 0 } }];
    document.body.innerHTML = renderToStaticMarkup(
      <TopologyGraph nodes={nodes} edges={[]} t={getTranslations('en-US')} theme="light" onSelectNode={() => undefined} />,
    );
    // axe skips label-content-name-mismatch on this static markup, so compare the text directly.
    const node = document.querySelector('[data-topology-node]')!;
    const spoken = node.getAttribute('aria-label')!.replace(/[,:]/g, '');
    const visible = [...node.querySelectorAll('span, div')].filter((el) => el.childElementCount === 0 && el.textContent);
    expect(visible.map((el) => el.textContent)).toEqual(['Kafka', 'streaming', 'orders']);
    expect(spoken).toBe('Kafka streaming orders Healthy');
    expect(node.textContent).toBe(spoken.replaceAll(' ', ''));
  });

  // slate-400 on white is 2.6:1 and slate-500 on the dark panels is 3.7:1; jsdom cannot measure contrast.
  it('grey text names a readable shade for both themes', () => {
    const files = import.meta.glob('./**/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
    const bad = Object.entries(files)
      .filter(([file]) => !file.includes('.test.'))
      .flatMap(([file, text]) => [...text.matchAll(/"[^"\n]*"|'[^'\n]*'/g)]
        .map(([literal]) => literal.slice(1, -1).split(/\s+/))
        .filter((words) => words.includes('text-slate-400')
          || (words.includes('text-slate-500') && !words.some((word) => word.startsWith('dark:text-'))))
        .map((words) => `${file}: ${words.join(' ')}`));
    expect(Object.keys(files).length).toBeGreaterThan(10);
    expect(bad).toEqual([]);
  });

  it('actually detects a violation (guards against a vacuous pass)', async () => {
    expect(await violationsFor('<img src="x.png">')).not.toEqual([]);
  });
});
