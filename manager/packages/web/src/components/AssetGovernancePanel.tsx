import React from 'react';
import { ChevronRight } from 'lucide-react';
import type { DataAssetGovernance } from '@beluga-manager/domain-api/schema';
import { formatDuration } from '../i18n/format';
import type { Locale, Translations } from '../i18n/translations';

type LineageNode = DataAssetGovernance['upstream'][number];

interface AssetGovernancePanelProps {
  assetName: string;
  governance: DataAssetGovernance | undefined;
  t: Translations;
  locale: Locale;
}

// One step per distance: nodes at the same distance sit in the same step, so a branch is not drawn as a chain.
export function lineageSteps(nodes: readonly LineageNode[], direction: 'upstream' | 'downstream'): LineageNode[][] {
  const distances = [...new Set(nodes.map((node) => node.distance))].sort((a, b) => a - b);
  if (direction === 'upstream') distances.reverse();
  return distances.map((distance) => nodes.filter((node) => node.distance === distance));
}

const HEADING = 'text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-300';
const CELL = 'px-3 py-2 align-top';

const Classification: React.FC<{ value: string; t: Translations }> = ({ value, t }) => (
  <span
    className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${
      value === 'pii'
        ? 'bg-amber-50 dark:bg-amber-950/80 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-700'
        : 'bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700'
    }`}
  >
    {value === 'pii' ? t.catalog.classificationPii : value === 'internal' ? t.catalog.classificationInternal : value}
  </span>
);

export const AssetGovernancePanel: React.FC<AssetGovernancePanelProps> = ({ assetName, governance, t, locale }) => {
  if (!governance) {
    return (
      <p className="mt-5 text-sm text-slate-500 dark:text-slate-400 font-medium">{t.catalog.governanceMissing}</p>
    );
  }
  const kinds: Record<LineageNode['kind'], string> = {
    table: t.catalog.lineageTable,
    kafka_topic: t.catalog.lineageTopic,
    flink_job: t.catalog.lineageJob,
  };
  const facts: Array<[string, React.ReactNode]> = [
    [t.catalog.owner, governance.owner],
    [t.catalog.steward, governance.steward],
    [t.catalog.classification, <Classification key="c" value={governance.classification} t={t} />],
    [t.catalog.freshnessTarget, formatDuration(governance.freshnessTarget, locale)],
    [t.catalog.retention, formatDuration(governance.retention, locale)],
  ];
  const steps: Array<LineageNode[] | null> = [
    ...lineageSteps(governance.upstream, 'upstream'),
    null,
    ...lineageSteps(governance.downstream, 'downstream'),
  ];

  return (
    <section className="mt-5 space-y-5" aria-label={t.catalog.governance}>
      <div>
        <h3 className={HEADING}>{t.catalog.governance}</h3>
        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
          {t.catalog.governanceBasis} <code className="font-mono">{governance.sourceFile}</code>
        </p>
        <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">{governance.description}</p>
        <dl className="mt-3 grid grid-cols-2 sm:grid-cols-5 gap-3">
          {facts.map(([label, value]) => (
            <div key={label}>
              <dt className="text-xs text-slate-500 dark:text-slate-400">{label}</dt>
              <dd className="mt-0.5 text-sm font-bold text-slate-900 dark:text-white">{value}</dd>
            </div>
          ))}
        </dl>
      </div>

      <div>
        <h3 className={HEADING}>{t.catalog.lineage}</h3>
        <ol className="mt-2 flex flex-wrap items-center gap-2 text-xs">
          {steps.map((step, index) => (
            <li key={step?.[0]?.id ?? 'self'} className="flex items-center gap-2">
              {index > 0 && <ChevronRight className="h-3.5 w-3.5 text-slate-500 dark:text-slate-400" aria-hidden="true" />}
              {step === null ? (
                <span
                  aria-current="true"
                  className="rounded-lg border border-cyan-300 dark:border-cyan-500/60 bg-cyan-50 dark:bg-cyan-950/80 px-2.5 py-1.5 font-mono font-bold text-cyan-800 dark:text-cyan-200"
                >
                  {assetName}
                </span>
              ) : (
                <ul className="space-y-1">
                  {step.map((node) => (
                    <li
                      key={node.id}
                      className="rounded-lg border border-slate-200 dark:border-slate-700 px-2.5 py-1.5 text-slate-700 dark:text-slate-200"
                    >
                      <span className="block text-[10px] text-slate-500 dark:text-slate-400">{kinds[node.kind]}</span>
                      <span className="font-mono font-bold break-all">{node.name}</span>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ol>
      </div>

      <div>
        <h3 className={HEADING}>{t.catalog.declaredColumns}</h3>
        <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 dark:bg-slate-950 text-slate-600 dark:text-slate-300">
              <tr>
                <th scope="col" className={CELL}>{t.catalog.columnName}</th>
                <th scope="col" className={CELL}>{t.catalog.description}</th>
                <th scope="col" className={CELL}>{t.catalog.classification}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
              {governance.columns.map((column) => (
                <tr key={column.name}>
                  <th scope="row" className={`${CELL} font-mono font-bold text-slate-900 dark:text-white`}>{column.name}</th>
                  <td className={`${CELL} text-slate-600 dark:text-slate-300`}>{column.description}</td>
                  <td className={CELL}><Classification value={column.classification} t={t} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
};
