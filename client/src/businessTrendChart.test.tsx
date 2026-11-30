import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { chartSeries, parseBusinessResult } from './BusinessResult';
import { BusinessTrendChart, canShowDateTrend } from './BusinessTrendChart';

const columns = [
  {key: 'day', label: '日期'},
  {key: 'amount', label: '金额', unit: 'CNY'},
];

function table(dates: (string | number | null)[], values = dates.map((_, i): number | null => i)) {
  return parseBusinessResult({
    schema_version: 'business-result/v1', title: '合成日期回执', columns,
    rows: dates.map((day, i) => ({day, amount: values[i]})),
  })!;
}

describe('date trends from the returned chart points', () => {
  it.each([
    ['2025-02-29', '2025-03-03'],
    ['2024-04-30', '2024-04-31'],
    ['2024-03-01', '2024-02-29'],
    ['2024-01-01', '2024-01-01'],
    ['2024-1-01', '2024-01-02'],
    ['2024-01-01T00:00:00Z', '2024-01-02'],
    [null, '2024-01-02'],
    [20240101, 20240102],
  ])('rejects invalid, unordered or non-date group %s / %s', (first, second) => {
    const result = table([first, second]);
    const series = chartSeries(result, 'amount', 'day');
    expect(canShowDateTrend(result, ['day'], series)).toBe(false);
  });

  it('requires one actual group and two usable values', () => {
    const result = table(['2024-02-29', '2024-03-01']);
    const series = chartSeries(result, 'amount', 'day');
    expect(canShowDateTrend(result, ['day'], series)).toBe(true);
    for (const keys of [[], ['day', 'amount'], ['absent']]) {
      expect(canShowDateTrend(result, keys, series)).toBe(false);
    }
    const stale = table(['2024-03-02', '2024-03-03']);
    expect(canShowDateTrend(stale, ['day'], series)).toBe(false);
    const sparse = table(['2024-02-29', '2024-03-01'], [null, 0]);
    expect(canShowDateTrend(sparse, ['day'], chartSeries(sparse, 'amount', 'day'))).toBe(false);
  });

  it('retains actual date spacing, zero and units, and breaks at missing cells', () => {
    const result = table(['2024-02-28', '2024-02-29', '2024-03-01', '2024-03-03'], [0, 4.125, null, 3]);
    const series = chartSeries(result, 'amount', 'day');
    const html = renderToStaticMarkup(<BusinessTrendChart
      result={result} groupKeys={['day']} series={series} metricColumn={columns[1]}/>);
    const coords = [...html.matchAll(/<circle[^>]* cx="([^"]+)" cy="([^"]+)"/g)].map(m => [Number(m[1]), Number(m[2])]);
    expect(coords).toHaveLength(3);
    const [[x0, y0], [x1, y1], [x2, y2]] = coords;
    expect((x1 - x0) / (x2 - x0)).toBeCloseTo(1 / 4); // Feb 28 → Mar 3 includes leap day.
    expect(y0).toBeGreaterThan(y2);
    expect(y2).toBeGreaterThan(y1);
    expect(html.match(/class="br-trend-segment"/g)).toHaveLength(1);
    expect(html).toContain('2024-02-28 · 0.00 CNY');
    expect(html).toContain('2024-02-29 · 4.125 CNY');
    expect(html).toContain('<time dateTime="2024-03-03">');
    expect(html).not.toContain('2024-03-01 ·');
  });

  it('shows a constant zero line at the baseline and no fabricated missing points', () => {
    const result = table(['2024-01-01', '2024-01-02', '2024-01-03', '2024-01-04'], [null, 0, 0, null]);
    const series = chartSeries(result, 'amount', 'day');
    const html = renderToStaticMarkup(<BusinessTrendChart
      result={result} groupKeys={['day']} series={series} metricColumn={columns[1]}/>);
    const baseline = html.match(/<line[^>]* y1="([^"]+)"[^>]* y2="\1"/)?.[1];
    expect(baseline).toBeDefined();
    expect([...html.matchAll(/<circle[^>]* cy="([^"]+)"/g)].map(m => m[1])).toEqual([baseline, baseline]);
    expect(html).toContain('2024-01-01 至 2024-01-04');
    expect(html).not.toContain('NaN');
  });

  it('checks all returned dates, even outside the display cap and in a missing metric row', () => {
    const dates = Array.from({length: 21}, (_, i) => `2024-01-${String(i + 1).padStart(2, '0')}`);
    const result = table(dates);
    const series = chartSeries(result, 'amount', 'day');
    const html = renderToStaticMarkup(<BusinessTrendChart
      result={result} groupKeys={['day']} series={series} metricColumn={columns[1]}/>);
    expect(series.omitted).toBe(1);
    expect(html.match(/<circle /g)).toHaveLength(20);
    expect(html).not.toContain('2024-01-21');
    result.rows[20] = {day: '2024-02-31', amount: null};
    const changed = chartSeries(result, 'amount', 'day');
    expect(canShowDateTrend(result, ['day'], changed)).toBe(false);
  });
});
