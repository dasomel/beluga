import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { DataAssetQuality } from '@beluga-manager/domain-api/schema';
import { getTranslations } from '../i18n/getTranslations';
import { AssetQualityPanel } from './AssetQualityPanel';

const base: DataAssetQuality = {
  basis: 'measured', source: 'gold_shop.dbt_run_audit', state: 'fail',
  runStartedAt: '2026-12-25T00:00:02.884Z', revision: '0123456789abcdef0123',
  tests: [{ name: 'check_a', state: 'pass', failures: 0 }, { name: 'check_b', state: 'fail', failures: 1234 }, { name: 'check_c', state: 'not_run' }],
};

describe('AssetQualityPanel', () => {
  for (const locale of ['ko-KR', 'en-US'] as const) {
    const t = getTranslations(locale);
    const render = (quality: DataAssetQuality) => renderToStaticMarkup(<AssetQualityPanel quality={quality} t={t} locale={locale} />);

    it(`shows the state, the run and each test (${locale})`, () => {
      const html = render(base);
      for (const text of [t.catalog.qualityFail, t.catalog.qualityNotRun, 'check_a', 'check_b', 'check_c', '1,234', '1 / 3',
        '0123456789ab<', 'gold_shop.dbt_run_audit']) expect(html).toContain(text);
    });

    it(`says why a state is unknown and never shows it as passed (${locale})`, () => {
      for (const [reason, text] of [['no_tests', t.catalog.qualityReasonNoTests], ['no_run', t.catalog.qualityReasonNoRun],
        ['stale_run', t.catalog.qualityReasonStaleRun], ['tests_not_run', t.catalog.qualityReasonTestsNotRun],
        ['future_run', t.catalog.qualityReasonFutureRun], ['unexpected_tests', t.catalog.qualityReasonUnexpectedTests],
        ['source_unavailable', t.catalog.qualityReasonSourceUnavailable]] as const) {
        const html = render({ basis: 'measured', source: base.source, state: 'unknown', reason, tests: [] });
        expect(html).toContain(text);
        expect(html).toContain(t.catalog.qualityUnknown);
        expect(html).not.toContain(`>${t.catalog.qualityPass}<`);
      }
    });
  }
});
