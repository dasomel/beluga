import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { DataAsset, QueryContext, QueryHistoryEntry } from '@beluga-manager/domain-api/schema';
import { getTranslations } from '../i18n/getTranslations';
import { QueryWorkspaceView, copyToClipboard } from './QueryWorkspaceView';

const mocks = vi.hoisted(() => ({
  assets: [] as DataAsset[],
  assetsLoading: false,
  assetsError: false,
  context: undefined as QueryContext | undefined,
  contexts: {} as Record<string, QueryContext>,
  contextLoading: false,
  contextError: false,
  requestedId: undefined as string | null | undefined,
  requestedKind: undefined as string | undefined,
  historyEntries: [] as QueryHistoryEntry[],
  historyLoading: false,
  historyError: false,
  historyErrorObj: null as unknown,
  historyTotal: 0,
}));

vi.mock('../api/hooks', () => ({
  // Mirrors GET /api/v1/data-assets: without kind (and parentId) the Lakekeeper source lists catalog
  // roots only; kind=table traverses the hierarchy.
  useDataAssets: (kind?: string) => {
    mocks.requestedKind = kind;
    const items = kind ? mocks.assets.filter((a) => a.kind === kind) : mocks.assets.filter((a) => !a.parentId);
    return {
      data: mocks.assetsError ? undefined : { data: items, meta: { total: items.length, page: 1, pageSize: 100 } },
      isLoading: mocks.assetsLoading,
      isError: mocks.assetsError,
      error: mocks.assetsError ? new Error('assets down') : null,
    };
  },
  useQueryContext: (id: string | null | undefined) => {
    mocks.requestedId = id;
    return {
      data: mocks.contextError ? undefined : ((id && mocks.contexts[id]) || mocks.context),
      isLoading: mocks.contextLoading,
      isError: mocks.contextError,
      error: mocks.contextError ? new Error('context 404') : null,
    };
  },
  useQueryHistory: (page: number, pageSize: number) => ({
    data: mocks.historyError ? undefined : {
      data: mocks.historyEntries,
      meta: { total: mocks.historyTotal, page, pageSize },
      warnings: [],
    },
    isLoading: mocks.historyLoading,
    isError: mocks.historyError,
    error: mocks.historyErrorObj ?? (mocks.historyError ? new Error('history failed') : null),
  }),
}));

// renderToStaticMarkup escapes text content (e.g. ' becomes &#x27;).
const esc = (text: string) =>
  text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#x27;');
const tEn = getTranslations('en-US');
const tKo = getTranslations('ko-KR');

const asset = (id: string, name: string, kind: DataAsset['kind'] = 'table'): DataAsset => ({
  id,
  name,
  kind,
  serviceId: 'svc-iceberg',
  status: 'healthy',
});

const ordersContext: QueryContext = {
  assetId: 'asset-table-orders',
  catalog: 'beluga_lake',
  schema: 'analytics',
  table: 'orders',
  trinoServiceId: 'svc-trino',
  trinoUiUrl: 'https://trino.local.beluga.internal',
  sqlEditorUrl: null,
  sqlHistoryUrl: null,
  sampleSql: 'SELECT * FROM "beluga_lake"."analytics"."orders" LIMIT 20',
  readOnly: true,
  rowLimit: 20,
};

describe('QueryWorkspaceView', () => {
  beforeEach(() => {
    mocks.assets = [asset('asset-topic-x', 'orders.events', 'topic'), asset('asset-table-orders', 'analytics.orders')];
    mocks.assetsLoading = false;
    mocks.assetsError = false;
    mocks.context = ordersContext;
    mocks.contexts = {};
    mocks.contextLoading = false;
    mocks.contextError = false;
    mocks.requestedId = undefined;
    mocks.requestedKind = undefined;
    mocks.historyEntries = [];
    mocks.historyLoading = false;
    mocks.historyError = false;
    mocks.historyErrorObj = null;
    mocks.historyTotal = 0;
  });

  it('success: shows the Trino target, starter SQL, copy button and the Trino status UI link', () => {
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain('beluga_lake.analytics.orders');
    expect(html).toContain('SELECT * FROM &quot;beluga_lake&quot;.&quot;analytics&quot;.&quot;orders&quot; LIMIT 20');
    expect(html).toContain(tEn.query.copySql);
    expect(html).toContain(tEn.query.openTrinoStatus);
    expect(html).toContain('href="https://trino.local.beluga.internal/"');
    // No SQL editor configured: no SQL Lab action, and the note points at a Trino client.
    expect(html).not.toContain(tEn.query.openInSqlEditor);
    expect(html).toContain(tEn.query.readOnlyNote);
    expect(html).toContain(tEn.query.readOnlyBadge);
    // Defaults to the first *table* asset (topics are not queryable).
    expect(mocks.requestedId).toBe('asset-table-orders');
    expect(html).not.toContain('asset-topic-x');
  });

  it('requests kind=table so tables nested under a catalog are listed (Lakekeeper roots-only default)', () => {
    mocks.assets = [
      asset('catalog-iceberg', 'iceberg', 'catalog'),
      { ...asset('schema-lake', 'lake', 'schema'), parentId: 'catalog-iceberg' },
      { ...asset('asset-table-orders', 'orders'), parentId: 'schema-lake' },
    ];
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(mocks.requestedKind).toBe('table');
    expect(mocks.requestedId).toBe('asset-table-orders');
    expect(html).not.toContain(tEn.query.emptyState);
  });

  it('does not pretend to execute queries: no Run button or mock results', () => {
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).not.toContain('Run Query');
    expect(html).not.toContain('<textarea');
    expect(html).not.toContain('Query Succeeded');
    expect(html).toContain(tEn.query.readOnlyNote);
  });

  it('requests the handed-off initialAssetId from the catalog', () => {
    mocks.assets = [asset('asset-table-a', 'a.a'), asset('asset-table-b', 'b.b')];
    renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} initialAssetId="asset-table-b" />);
    expect(mocks.requestedId).toBe('asset-table-b');
  });

  it('omits the Trino status link when the URL is not a safe http(s) URL', () => {
    mocks.context = { ...ordersContext, trinoUiUrl: 'javascript:alert(1)' };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).not.toContain(tEn.query.openTrinoStatus);
    expect(html).not.toContain('javascript:');
  });

  it('D-MSQL-1: with sqlEditorUrl, the primary action opens SQL Lab in a new tab and the note says it does not auto-run', () => {
    const sqlEditorUrl =
      'https://superset.local.beluga.internal/sqllab/?dbid=1&catalog=beluga_lake&schema=analytics&sql=SELECT+*+FROM+%22beluga_lake%22.%22analytics%22.%22orders%22+LIMIT+20&new=true';
    mocks.context = { ...ordersContext, sqlEditorUrl };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.query.openInSqlEditor);
    expect(html).toContain(`href="${sqlEditorUrl.replaceAll('&', '&amp;')}" target="_blank" rel="noreferrer"`);
    expect(html).not.toContain('autorun');
    expect(html).toContain(tEn.query.readOnlyNoteSqlEditor);
    // The Trino UI stays available as a secondary status link.
    expect(html).toContain(tEn.query.openTrinoStatus);
    expect(html.indexOf(tEn.query.openTrinoStatus)).toBeLessThan(html.indexOf(tEn.query.openInSqlEditor));
  });

  it('omits the SQL Lab action when sqlEditorUrl is not a safe http(s) URL', () => {
    mocks.context = { ...ordersContext, sqlEditorUrl: 'javascript:alert(1)' };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).not.toContain(tEn.query.openInSqlEditor);
    expect(html).not.toContain('javascript:');
    expect(html).toContain(tEn.query.readOnlyNote);
  });

  it('loading: shows the loading state while the asset list loads', () => {
    mocks.assetsLoading = true;
    mocks.assets = [];
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.common.loading);
  });

  it('loading: shows the loading state while the query context loads', () => {
    mocks.contextLoading = true;
    mocks.context = undefined;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.common.loading);
  });

  it('error: shows the load error when the asset list fails', () => {
    mocks.assetsError = true;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.common.loadError);
    expect(html).toContain('assets down');
  });

  it('error: shows the load error when the query context fails', () => {
    mocks.contextError = true;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.common.loadError);
    expect(html).toContain('context 404');
  });

  it('empty: shows the empty state when there are no table assets', () => {
    mocks.assets = [asset('asset-topic-x', 'orders.events', 'topic')];
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.query.emptyState);
    expect(html).not.toContain(tEn.query.assetLabel);
  });

  it('renders Korean translations', () => {
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tKo} locale="ko-KR" />);
    expect(html).toContain(tKo.query.title);
    expect(html).toContain(tKo.query.openTrinoStatus);
    expect(html).toContain(tKo.query.copySql);
    expect(html).toContain(tKo.query.readOnlyBadge);
    expect(html).toContain(tKo.query.historyTitle);
  });

  it('shows the context of the asset named by initialAssetId (distinct data per id)', () => {
    mocks.assets = [asset('asset-table-orders', 'analytics.orders'), asset('asset-table-users', 'analytics.users')];
    mocks.contexts = { 'asset-table-users': { ...ordersContext, assetId: 'asset-table-users', table: 'users' } };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} initialAssetId="asset-table-users" />);
    expect(html).toContain('beluga_lake.analytics.users');
    expect(html).toContain('<option value="asset-table-users" selected');
  });

  it('falls back to the first table when initialAssetId is not a listed table asset', () => {
    renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} initialAssetId="asset-topic-x" />);
    expect(mocks.requestedId).toBe('asset-table-orders');
  });

  it('renders query history table with Query ID, SQL, and State columns when history is available', () => {
    mocks.historyEntries = [
      { id: 'query-101', sql: 'SELECT * FROM analytics.orders', state: 'FINISHED' },
      { id: 'query-102', sql: 'SELECT count(*) FROM analytics.users', state: 'FAILED' },
    ];
    mocks.historyTotal = 2;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);

    expect(html).toContain(tEn.query.historyTitle);
    expect(html).toContain(tEn.query.historyColumns.id);
    expect(html).toContain(tEn.query.historyColumns.sql);
    expect(html).toContain(tEn.query.historyColumns.state);
    expect(html).toContain('query-101');
    expect(html).toContain('SELECT * FROM analytics.orders');
    expect(html).toContain('FINISHED');
    expect(html).toContain('query-102');
    expect(html).toContain('FAILED');
  });

  it('renders graceful notice when query history adapter returns 503 (no adapter wired)', () => {
    mocks.historyError = true;
    mocks.historyErrorObj = Object.assign(new Error('503 Service Unavailable'), { status: 503 });
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);

    expect(html).toContain(tEn.query.historyTitle);
    expect(html).toContain(tEn.query.historyUnavailable);
    expect(html).not.toContain(tEn.common.loadError);
  });

  it('passes the app theme to the SQL editor', () => {
    expect(renderToStaticMarkup(<QueryWorkspaceView theme="dark" t={tEn} />)).toContain('data-theme="dark"');
    expect(renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />)).toContain('data-theme="light"');
  });

  it('warns that history may show other users\' queries and literals, in en-US and ko-KR', () => {
    mocks.historyEntries = [{ id: 'q1', sql: "SELECT 'secret-literal'", state: 'FINISHED' } as QueryHistoryEntry];
    mocks.historyTotal = 1;
    const en = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(en).toContain(esc(tEn.query.historyPrivacyNotice));
    expect(en).toContain('secret-literal'); // shown (masking is not guaranteed by the UI) ...
    expect(en).not.toMatch(/title="[^"]*secret-literal/); // ... but never copied into a title/tooltip
    const ko = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tKo} locale="ko-KR" />);
    expect(ko).toContain(esc(tKo.query.historyPrivacyNotice));
  });

  it('renders empty notice when query history is empty', () => {
    mocks.historyEntries = [];
    mocks.historyTotal = 0;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);

    expect(html).toContain(tEn.query.historyTitle);
    expect(html).toContain(tEn.query.historyEmpty);
    // D-MQH-4: without an editor there is no SQL Lab link, but the own-identity explanation is shown.
    expect(html).toContain(esc(tEn.query.historyOwnIdentityNote));
    expect(html).not.toContain(tEn.query.openSqlHistory);
    expect(html).not.toContain(esc(tEn.query.historyOwnIdentitySqlLab));
    expect(html).not.toContain(esc(tEn.query.historyEmptySqlHistory));
  });

  const sqlHistoryUrl = 'https://superset.local.beluga.internal/sqllab/history/';

  it('D-MQH-4: with sqlHistoryUrl, the history panel links to the user\'s own SQL Lab history and the empty state points to it', () => {
    mocks.context = { ...ordersContext, sqlHistoryUrl };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(esc(tEn.query.historyOwnIdentityNote));
    expect(html).toContain(esc(tEn.query.historyOwnIdentitySqlLab));
    expect(html).toContain(`href="${sqlHistoryUrl}" target="_blank" rel="noopener noreferrer"`);
    expect(html).toContain(tEn.query.openSqlHistory);
    expect(html).toContain(esc(tEn.query.historyEmptySqlHistory));
    expect(html).not.toContain(`>${tEn.query.historyEmpty}<`);
    // The explanation and link sit inside the history section, before the table.
    expect(html.indexOf(tEn.query.historyTitle)).toBeLessThan(html.indexOf(tEn.query.openSqlHistory));
    const ko = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tKo} locale="ko-KR" />);
    expect(ko).toContain(tKo.query.openSqlHistory);
    expect(ko).toContain(esc(tKo.query.historyOwnIdentityNote));
  });

  it('D-MQH-4: keeps rendering history rows (and the privacy notice) when the identity does report queries', () => {
    mocks.context = { ...ordersContext, sqlHistoryUrl };
    mocks.historyEntries = [{ id: 'query-201', sql: 'SELECT 1', state: 'FINISHED' }];
    mocks.historyTotal = 1;
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain('query-201');
    expect(html).toContain(esc(tEn.query.historyPrivacyNotice));
    expect(html).toContain(tEn.query.openSqlHistory);
    expect(html).not.toContain(esc(tEn.query.historyEmptySqlHistory));
  });

  it('D-MQH-4: shows the SQL Lab history link even when the Trino history adapter is unavailable (503)', () => {
    mocks.context = { ...ordersContext, sqlHistoryUrl };
    mocks.historyError = true;
    mocks.historyErrorObj = Object.assign(new Error('503 Service Unavailable'), { status: 503 });
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).toContain(tEn.query.historyUnavailable);
    expect(html).toContain(tEn.query.openSqlHistory);
  });

  it('D-MQH-4: omits the SQL Lab history link when sqlHistoryUrl is not a safe http(s) URL', () => {
    mocks.context = { ...ordersContext, sqlHistoryUrl: 'javascript:alert(1)' };
    const html = renderToStaticMarkup(<QueryWorkspaceView theme="light" t={tEn} />);
    expect(html).not.toContain(tEn.query.openSqlHistory);
    expect(html).not.toContain('javascript:');
    expect(html).toContain(tEn.query.historyEmpty);
  });
});

describe('copyToClipboard', () => {
  it('resolves true when writeText succeeds', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    await expect(copyToClipboard('SELECT 1', { writeText })).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledExactlyOnceWith('SELECT 1');
  });

  it('resolves false when writeText rejects', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('denied'));
    await expect(copyToClipboard('SELECT 1', { writeText })).resolves.toBe(false);
  });

  it('resolves false when the Clipboard API is unavailable (insecure origin)', async () => {
    vi.stubGlobal('navigator', {});
    try {
      await expect(copyToClipboard('SELECT 1')).resolves.toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
