import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Alert, AlertHeartbeat } from '@beluga-manager/domain-api/schema';
import { getTranslations } from '../i18n/getTranslations';
import { ApiError } from '../api/client';
import { AlertsView } from './AlertsView';

const mocks = vi.hoisted(() => ({
  alerts: [] as Alert[],
  loading: false,
  error: null as unknown,
  heartbeat: undefined as AlertHeartbeat | undefined,
  calls: [] as unknown[][],
}));

vi.mock('../api/hooks', () => ({
  useAlerts: (...args: unknown[]) => {
    mocks.calls.push(args);
    return {
      data: mocks.error ? undefined : { data: mocks.alerts, meta: { total: mocks.alerts.length, page: 1, pageSize: 100 } },
      isLoading: mocks.loading,
      isError: mocks.error !== null,
      error: mocks.error,
    };
  },
  useAlertHeartbeat: () => ({ data: mocks.heartbeat, isLoading: false, isError: false }),
}));

const tEn = getTranslations('en-US');
const tKo = getTranslations('ko-KR');

const firing: Alert = {
  id: '1',
  fingerprint: '0123456789abcdef',
  alertname: 'FlinkJobMissing',
  severity: 'critical',
  status: 'firing',
  summary: 'A Flink SQL job is missing',
  description: 'beluga_cdc_orders has no checkpoint metric',
  runbookUrl: 'https://github.com/dasomel/beluga/blob/main/docs/runbooks/flink-ha-broken-checkpoint.md',
  labels: { alertname: 'FlinkJobMissing', severity: 'critical', namespace: 'streaming' },
  startsAt: '2026-12-03T01:00:00.000Z',
  endsAt: null,
  lastReceivedAt: '2026-12-03T01:05:00.000Z',
  stale: true,
};

const resolved: Alert = {
  ...firing,
  id: '2',
  fingerprint: 'fedcba9876543210',
  alertname: 'DataFilesystemLow',
  severity: 'warning',
  status: 'resolved',
  runbookUrl: null,
  endsAt: '2026-12-03T01:30:00.000Z',
  stale: false,
};

describe('AlertsView', () => {
  beforeEach(() => {
    mocks.alerts = [firing, resolved];
    mocks.loading = false;
    mocks.error = null;
    mocks.heartbeat = { state: 'ok', lastReceivedAt: '2026-12-03T01:59:00.000Z', staleAfterSeconds: 1800 };
    mocks.calls = [];
  });

  it('shows firing and resolved alerts with severity labels, summary, runbook and stale note', () => {
    const html = renderToStaticMarkup(<AlertsView t={tEn} />);
    expect(html).toContain('FlinkJobMissing');
    expect(html).toContain('DataFilesystemLow');
    expect(html).toContain(tEn.alerts.severityNames.critical);
    expect(html).toContain(tEn.alerts.severityNames.warning);
    expect(html).toContain(tEn.alerts.statusFiring);
    expect(html).toContain(tEn.alerts.statusResolved);
    expect(html).toContain('A Flink SQL job is missing');
    expect(html).toContain('href="https://github.com/dasomel/beluga/blob/main/docs/runbooks/flink-ha-broken-checkpoint.md"');
    expect(html).toContain('rel="noopener noreferrer"');
    expect(html).toContain(tEn.alerts.staleLabel);
    expect(html).toContain(`${tEn.alerts.heartbeatTitle}: ${tEn.alerts.heartbeatOk}`);
    expect(mocks.calls[0]).toEqual(['all', undefined]);
  });

  it('renders in Korean', () => {
    const html = renderToStaticMarkup(<AlertsView t={tKo} locale="ko-KR" />);
    expect(html).toContain(tKo.alerts.title);
    expect(html).toContain(tKo.alerts.severityNames.critical);
  });

  it('explains an unavailable store instead of a generic error, and shows the empty state', () => {
    mocks.error = new ApiError(503, '/api/v1/alerts responded with 503', 'ALERT_STORE_UNAVAILABLE');
    expect(renderToStaticMarkup(<AlertsView t={tEn} />)).toContain(tEn.alerts.unavailable);
    mocks.error = null;
    mocks.alerts = [];
    expect(renderToStaticMarkup(<AlertsView t={tEn} />)).toContain(tEn.alerts.emptyState);
  });

  it('flags a late or missing heartbeat', () => {
    mocks.heartbeat = { state: 'never', lastReceivedAt: null, staleAfterSeconds: 1800 };
    expect(renderToStaticMarkup(<AlertsView t={tEn} />)).toContain(tEn.alerts.heartbeatNever);
    mocks.heartbeat = { state: 'stale', lastReceivedAt: '2026-12-03T00:00:00.000Z', staleAfterSeconds: 1800 };
    expect(renderToStaticMarkup(<AlertsView t={tEn} />)).toContain(tEn.alerts.heartbeatStale);
  });
});
