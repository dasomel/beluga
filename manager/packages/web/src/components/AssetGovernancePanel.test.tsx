import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { DataAssetGovernance } from '@beluga-manager/domain-api/schema';
import { getTranslations } from '../i18n/getTranslations';
import { AssetGovernancePanel, lineageSteps } from './AssetGovernancePanel';

const node = (id: string, distance: number, kind: 'table' | 'kafka_topic' | 'flink_job' = 'table') => ({
  id, name: id, kind, classification: 'internal', distance,
});
const governance: DataAssetGovernance = {
  basis: 'declared', sourceFile: 'policies/data-standards.yaml', owner: 'team-a', steward: 'team-b',
  classification: 'pii', description: 'Daily totals.', retention: 'P365D', freshnessTarget: 'PT5M',
  columns: [{ name: 'email', description: 'Address.', classification: 'pii' }],
  upstream: [node('near', 1), node('left', 2, 'flink_job'), node('right', 2, 'kafka_topic')],
  downstream: [node('report', 1)],
};

describe('AssetGovernancePanel', () => {
  for (const locale of ['ko-KR', 'en-US'] as const) {
    it(`shows declared facts, labelled as declared (${locale})`, () => {
      const t = getTranslations(locale);
      const html = renderToStaticMarkup(<AssetGovernancePanel assetName="me" governance={governance} t={t} locale={locale} />);
      for (const text of [t.catalog.governanceBasis, governance.sourceFile, 'team-a', 'team-b', 'Daily totals.', 'email',
        'Address.', t.catalog.classificationPii, t.catalog.lineageJob, t.catalog.lineageTopic,
        locale === 'ko-KR' ? '365일' : '365 days', locale === 'ko-KR' ? '5분' : '5 minutes']) expect(html).toContain(text);
      const order = ['left', 'near', '>me<', 'report'].map((text) => html.indexOf(text));
      expect(order).toEqual([...order].sort((a, b) => a - b));
      expect(order).not.toContain(-1);
    });

    it(`says when nothing is declared (${locale})`, () => {
      const t = getTranslations(locale);
      expect(renderToStaticMarkup(<AssetGovernancePanel assetName="me" governance={undefined} t={t} locale={locale} />))
        .toContain(t.catalog.governanceMissing);
    });
  }

  it('groups nodes of the same distance and puts the farthest upstream first', () => {
    expect(lineageSteps(governance.upstream, 'upstream').map((step) => step.map((item) => item.id)))
      .toEqual([['left', 'right'], ['near']]);
    expect(lineageSteps([], 'downstream')).toEqual([]);
  });
});
