import React from 'react';
import type { DataAssetQuality } from '@beluga-manager/domain-api/schema';
import { formatDateTime, formatNumber } from '../i18n/format';
import type { Locale, Translations } from '../i18n/translations';

interface AssetQualityPanelProps {
  quality: DataAssetQuality;
  t: Translations;
  locale: Locale;
}

type State = DataAssetQuality['state'] | 'not_run';

const TONES: Record<State, string> = {
  pass: 'bg-emerald-50 dark:bg-emerald-950/80 text-emerald-800 dark:text-emerald-300 border-emerald-200 dark:border-emerald-700',
  fail: 'bg-rose-50 dark:bg-rose-950/80 text-rose-800 dark:text-rose-300 border-rose-200 dark:border-rose-700',
  unknown: 'bg-amber-50 dark:bg-amber-950/80 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-700',
  not_run: 'bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700',
};
const CELL = 'px-3 py-2 align-top';

export const AssetQualityPanel: React.FC<AssetQualityPanelProps> = ({ quality, t, locale }) => {
  const labels: Record<State, string> = {
    pass: t.catalog.qualityPass,
    fail: t.catalog.qualityFail,
    unknown: t.catalog.qualityUnknown,
    not_run: t.catalog.qualityNotRun,
  };
  const reasons: Record<NonNullable<DataAssetQuality['reason']>, string> = {
    no_tests: t.catalog.qualityReasonNoTests,
    no_run: t.catalog.qualityReasonNoRun,
    stale_run: t.catalog.qualityReasonStaleRun,
    future_run: t.catalog.qualityReasonFutureRun,
    tests_not_run: t.catalog.qualityReasonTestsNotRun,
    unexpected_tests: t.catalog.qualityReasonUnexpectedTests,
    source_unavailable: t.catalog.qualityReasonSourceUnavailable,
  };
  const badge = (state: State) => (
    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold whitespace-nowrap ${TONES[state]}`}>{labels[state]}</span>
  );
  const passed = quality.tests.filter((test) => test.state === 'pass').length;
  const facts: Array<[string, string]> = [];
  if (quality.runStartedAt) facts.push([t.catalog.qualityLastRun, formatDateTime(quality.runStartedAt, locale)]);
  if (quality.tests.length > 0) {
    facts.push([t.catalog.qualityPassedTests, `${formatNumber(passed, locale)} / ${formatNumber(quality.tests.length, locale)}`]);
  }
  if (quality.revision) facts.push([t.catalog.qualityRevision, quality.revision.slice(0, 12)]);

  return (
    <section className="mt-5" aria-label={t.catalog.quality}>
      <div className="flex items-center gap-2">
        <h3 className="text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-300">{t.catalog.quality}</h3>
        {badge(quality.state)}
      </div>
      <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
        {t.catalog.qualityBasis} <code className="font-mono">{quality.source}</code>
      </p>
      {quality.reason && (
        <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">{reasons[quality.reason]}</p>
      )}
      {facts.length > 0 && (
        <dl className="mt-3 grid grid-cols-2 sm:grid-cols-3 gap-3">
          {facts.map(([label, value]) => (
            <div key={label}>
              <dt className="text-xs text-slate-500 dark:text-slate-400">{label}</dt>
              <dd className="mt-0.5 text-sm font-bold text-slate-900 dark:text-white">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {quality.tests.length > 0 && (
        <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 dark:bg-slate-950 text-slate-600 dark:text-slate-300">
              <tr>
                <th scope="col" className={CELL}>{t.catalog.qualityTest}</th>
                <th scope="col" className={CELL}>{t.catalog.qualityResult}</th>
                <th scope="col" className={CELL}>{t.catalog.qualityFailedRows}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
              {quality.tests.map((test) => (
                <tr key={test.name}>
                  <th scope="row" className={`${CELL} font-mono font-bold break-all text-slate-900 dark:text-white`}>{test.name}</th>
                  <td className={CELL}>{badge(test.state)}</td>
                  <td className={`${CELL} text-slate-600 dark:text-slate-300`}>
                    {test.failures === undefined ? '–' : formatNumber(test.failures, locale)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
