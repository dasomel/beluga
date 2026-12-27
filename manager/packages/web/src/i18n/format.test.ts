import { describe, expect, it } from 'vitest';
import { formatDateTime, formatDuration, formatNumber, formatPercent } from './format';

describe('formatDateTime', () => {
  const timestamp = '2026-09-23T10:18:00.000Z';
  const date = new Date(timestamp);

  // The exact separators come from the runtime's ICU/CLDR data and change between
  // versions (ko-KR numeric y/M/d is "2026. 9. 23." on Node 22 (CI) but
  // "2026/9/23" on Node 26 / ICU 79.1 / CLDR 49), so compare against Intl computed on the
  // same runtime and assert only the locale properties CLDR keeps stable: resolved locale
  // and field order (ko: year-month-day, en-US: month-day-year).
  const fieldOrder = (locale: string) =>
    new Intl.DateTimeFormat(locale, { timeZone: 'UTC' })
      .formatToParts(date)
      .filter((part) => part.type === 'year' || part.type === 'month' || part.type === 'day')
      .map((part) => `${part.type}=${part.value}`);

  it('formats dates with locale-specific patterns', () => {
    const formattedEn = formatDateTime(date, 'en-US', { timeZone: 'UTC' });
    const formattedKo = formatDateTime(date, 'ko-KR', { timeZone: 'UTC' });

    expect(new Intl.DateTimeFormat('ko-KR').resolvedOptions().locale).toMatch(/^ko\b/);
    expect(formattedEn).toBe(new Intl.DateTimeFormat('en-US', { timeZone: 'UTC' }).format(date));
    expect(formattedKo).toBe(new Intl.DateTimeFormat('ko-KR', { timeZone: 'UTC' }).format(date));
    expect(formattedKo).not.toBe(formattedEn);

    expect(fieldOrder('en-US')).toEqual(['month=9', 'day=23', 'year=2026']);
    expect(fieldOrder('ko-KR')).toEqual(['year=2026', 'month=9', 'day=23']);
    expect(formattedEn.indexOf('9')).toBeLessThan(formattedEn.indexOf('2026'));
    expect(formattedKo.indexOf('2026')).toBeLessThan(formattedKo.indexOf('23'));
  });

  it('accepts string timestamp or epoch number', () => {
    const formattedStr = formatDateTime(timestamp, 'en-US', { timeZone: 'UTC' });
    const formattedNum = formatDateTime(date.getTime(), 'en-US', { timeZone: 'UTC' });

    expect(formattedStr).toBe(formattedNum);
  });

  it('falls back to string representation on invalid date input', () => {
    expect(formatDateTime('invalid-date', 'en-US')).toBe('invalid-date');
  });
});

describe('formatNumber', () => {
  it('formats integers and decimals according to locale', () => {
    expect(formatNumber(1234567, 'en-US')).toBe('1,234,567');
    expect(formatNumber(1234567, 'ko-KR')).toBe('1,234,567');
  });

  it('respects custom NumberFormatOptions', () => {
    expect(formatNumber(1234.56, 'en-US', { maximumFractionDigits: 1 })).toBe('1,234.6');
  });

  it('falls back to String(value) for non-numbers or NaN', () => {
    expect(formatNumber(NaN, 'en-US')).toBe('NaN');
  });
});

describe('formatPercent', () => {
  it('formats decimals into percent strings', () => {
    expect(formatPercent(0.95, 'en-US')).toBe('95%');
    expect(formatPercent(0.95, 'ko-KR')).toBe('95%');
  });
});

describe('formatDuration', () => {
  it('formats the ISO-8601 subset and leaves other text unchanged', () => {
    expect(formatDuration('P1D', 'en-US')).toBe('1 day');
    expect(formatDuration('PT5M', 'ko-KR')).toBe('5분');
    expect(formatDuration('P1DT12H', 'en-US')).toBe('1 day 12 hours');
    for (const text of ['P', 'PT', 'P1DT', 'soon', '']) expect(formatDuration(text, 'en-US')).toBe(text);
  });
});
