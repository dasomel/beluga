import React, { useState } from 'react';
import { AlertOctagon, AlertTriangle, BellRing, CheckCircle2, ExternalLink, HeartPulse, Info, HelpCircle, type LucideIcon } from 'lucide-react';
import type { Alert, AlertSeverity } from '@beluga-manager/domain-api/schema';
import { Translations, type Locale } from '../i18n/translations';
import { formatDateTime } from '../i18n/format';
import { useAlertHeartbeat, useAlerts } from '../api/hooks';
import { ApiError } from '../api/client';
import { LoadingState, ErrorState } from '../components/QueryState';
import { getSafeExternalUrl } from './safeExternalUrl';

// D-MALERT-4: read-only view of what Alertmanager delivered to the portal. Alertmanager stays the authority (silences,
// inhibition, routing); this view never acts on alerts. Severity always carries an icon and a label (ADR-0003).
type AlertState = 'active' | 'resolved' | 'all';

const SEVERITIES: AlertSeverity[] = ['critical', 'warning', 'info', 'unknown'];

const SEVERITY_ICON: Record<AlertSeverity, LucideIcon> = {
  critical: AlertOctagon,
  warning: AlertTriangle,
  info: Info,
  unknown: HelpCircle,
};

const SEVERITY_CLASSNAME: Record<AlertSeverity, string> = {
  critical: 'bg-red-50 dark:bg-red-500/20 text-red-800 dark:text-red-300 border-red-200 dark:border-red-500/40',
  warning: 'bg-amber-50 dark:bg-amber-500/20 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-500/40',
  info: 'bg-sky-50 dark:bg-sky-500/20 text-sky-800 dark:text-sky-300 border-sky-200 dark:border-sky-500/40',
  unknown: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700',
};

export function AlertSeverityBadge({ severity, t }: { severity: AlertSeverity; t: Translations }) {
  const Icon = SEVERITY_ICON[severity];
  const label = t.alerts.severityNames[severity];
  return (
    <span role="status" aria-label={label} className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-bold border whitespace-nowrap ${SEVERITY_CLASSNAME[severity]}`}>
      <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      {label}
    </span>
  );
}

function isUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.status === 503;
}

export function AlertCard({ alert, t, locale }: { alert: Alert; t: Translations; locale: Locale }) {
  const runbook = getSafeExternalUrl(alert.runbookUrl ?? undefined);
  const firing = alert.status === 'firing';
  return (
    <li className="p-5 flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <AlertSeverityBadge severity={alert.severity} t={t} />
        <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-bold border ${firing ? 'border-red-300 text-red-800 dark:border-red-700 dark:text-red-300' : 'border-emerald-300 text-emerald-800 dark:border-emerald-700 dark:text-emerald-300'}`}>
          {firing ? <BellRing className="h-3 w-3" aria-hidden="true" /> : <CheckCircle2 className="h-3 w-3" aria-hidden="true" />}
          {firing ? t.alerts.statusFiring : t.alerts.statusResolved}
        </span>
        <span className="font-mono text-sm font-bold text-slate-900 dark:text-white">{alert.alertname}</span>
        {alert.labels['namespace'] && <span className="font-mono text-xs text-slate-500 dark:text-slate-400">{alert.labels['namespace']}</span>}
      </div>
      {alert.summary && <p className="text-sm font-semibold text-slate-900 dark:text-white">{alert.summary}</p>}
      {alert.description && <p className="text-sm text-slate-600 dark:text-slate-300 break-words">{alert.description}</p>}
      {alert.stale && <p role="note" className="text-xs font-semibold text-amber-800 dark:text-amber-200">{t.alerts.staleLabel}</p>}
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
        <div><dt className="inline font-semibold">{t.alerts.startedLabel}: </dt><dd className="inline font-mono">{formatDateTime(alert.startsAt, locale)}</dd></div>
        {alert.endsAt && <div><dt className="inline font-semibold">{t.alerts.endedLabel}: </dt><dd className="inline font-mono">{formatDateTime(alert.endsAt, locale)}</dd></div>}
        <div><dt className="inline font-semibold">{t.alerts.lastReceivedLabel}: </dt><dd className="inline font-mono">{formatDateTime(alert.lastReceivedAt, locale)}</dd></div>
      </dl>
      {runbook && (
        <a href={runbook} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1 text-xs font-semibold text-cyan-700 dark:text-cyan-300">
          {t.alerts.runbookLink}
          <ExternalLink className="h-3 w-3" aria-hidden="true" />
        </a>
      )}
    </li>
  );
}

function HeartbeatPanel({ t, locale }: { t: Translations; locale: Locale }) {
  const heartbeat = useAlertHeartbeat();
  if (heartbeat.isLoading || heartbeat.isError || !heartbeat.data) return null;
  const { state, lastReceivedAt } = heartbeat.data;
  const label = state === 'ok' ? t.alerts.heartbeatOk : state === 'stale' ? t.alerts.heartbeatStale : t.alerts.heartbeatNever;
  const tone = state === 'ok'
    ? 'border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200'
    : 'border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200';
  return (
    <div role="status" className={`flex flex-wrap items-center gap-2 rounded-xl border px-4 py-3 text-sm font-semibold ${tone}`}>
      <HeartPulse className="h-4 w-4" aria-hidden="true" />
      <span>{t.alerts.heartbeatTitle}: {label}</span>
      {lastReceivedAt && <span className="font-mono text-xs font-medium">({t.alerts.heartbeatLastSeen} {formatDateTime(lastReceivedAt, locale)})</span>}
    </div>
  );
}

export const AlertsView: React.FC<{ t: Translations; locale?: Locale }> = ({ t, locale = 'en-US' }) => {
  const [state, setState] = useState<AlertState>('all');
  const [severity, setSeverity] = useState<AlertSeverity | ''>('');
  const alertsQuery = useAlerts(state, severity || undefined);
  const alerts = alertsQuery.data?.data ?? [];
  const states: [AlertState, string][] = [['all', t.alerts.stateAll], ['active', t.alerts.stateActive], ['resolved', t.alerts.stateResolved]];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">{t.alerts.title}</h1>
        <p className="mt-1 text-sm text-slate-500 dark:text-slate-300 font-medium">{t.alerts.subtitle}</p>
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">{t.alerts.authorityNotice}</p>
      </div>
      <HeartbeatPanel t={t} locale={locale} />
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label={t.alerts.stateLabel} className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-1.5 shadow-xs">
          {states.map(([value, label]) => (
            <button key={value} type="button" aria-pressed={state === value} onClick={() => setState(value)} className={`px-3 py-2 rounded-lg text-xs font-bold ${state === value ? 'bg-cyan-50 dark:bg-cyan-950/60 text-cyan-900 dark:text-cyan-200' : 'text-slate-500 dark:text-slate-400'}`}>{label}</button>
          ))}
        </div>
        <label className="flex items-center gap-2 text-xs font-semibold text-slate-600 dark:text-slate-300">{t.alerts.severityFilterLabel}
          <select value={severity} onChange={(e) => setSeverity(e.target.value as AlertSeverity | '')} className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs dark:border-slate-700 dark:bg-slate-900">
            <option value="">{t.alerts.allSeverities}</option>
            {SEVERITIES.map((value) => <option key={value} value={value}>{t.alerts.severityNames[value]}</option>)}
          </select>
        </label>
      </div>
      {alertsQuery.isLoading && <LoadingState t={t} />}
      {!alertsQuery.isLoading && alertsQuery.isError && (isUnavailable(alertsQuery.error)
        ? <p role="status" className="rounded-xl border border-slate-200 dark:border-slate-800 p-6 text-sm text-slate-600 dark:text-slate-300">{t.alerts.unavailable}</p>
        : <ErrorState t={t} error={alertsQuery.error} />)}
      {!alertsQuery.isLoading && !alertsQuery.isError && (
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-xs overflow-hidden">
          {alerts.length === 0
            ? <p className="p-8 text-center text-sm text-slate-500 dark:text-slate-400">{t.alerts.emptyState}</p>
            : <ul className="divide-y divide-slate-200 dark:divide-slate-800/80">{alerts.map((alert) => <AlertCard key={alert.id} alert={alert} t={t} locale={locale} />)}</ul>}
        </div>
      )}
    </div>
  );
};
