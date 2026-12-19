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

  it('actually detects a violation (guards against a vacuous pass)', async () => {
    expect(await violationsFor('<img src="x.png">')).not.toEqual([]);
  });
});
