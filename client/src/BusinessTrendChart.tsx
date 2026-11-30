import { displayBusinessCell } from './businessChartDisplay';
import type { BusinessResult, ResultColumn, chartSeries } from './BusinessResult';

type Series = ReturnType<typeof chartSeries>;

function dateAxis(result: BusinessResult, groupKeys: readonly string[], series: Series) {
  if (series.points.length < 2 || groupKeys.length !== 1) return null;
  const key = groupKeys[0];
  if (!result.columns.some(column => column.key === key)) return null;

  const days: number[] = [];
  for (const row of result.rows) {
    const date = row[key];
    if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
    const time = Date.parse(`${date}T00:00:00Z`);
    // JavaScript normalizes dates such as February 30. Verify the returned day.
    if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 10) !== date) return null;
    if (days.length && time <= days[days.length - 1]) return null;
    days.push(time);
  }
  if (!series.points.every(point => point.label === result.rows[point.index]?.[key])) return null;
  return days;
}

export function canShowDateTrend(result: BusinessResult, groupKeys: readonly string[], series: Series) {
  return dateAxis(result, groupKeys, series) !== null;
}

export function BusinessTrendChart({ result, groupKeys, series, metricColumn }: {
  result: BusinessResult; groupKeys: readonly string[]; series: Series; metricColumn: ResultColumn;
}) {
  const days = dateAxis(result, groupKeys, series);
  if (!days) return null;

  // Include leading/trailing missing dates, stopping at the displayed page of points.
  const last = series.omitted > 0 ? series.points[series.points.length - 1].index : days.length - 1;
  const from = String(result.rows[0][groupKeys[0]]);
  const to = String(result.rows[last][groupKeys[0]]);
  const unit = metricColumn.unit ? ` ${metricColumn.unit}` : '';
  const valueText = (value: number) => displayBusinessCell(value, metricColumn) + unit;
  const points = series.points.map(point => ({
    ...point,
    x: 12 + (days[point.index] - days[0]) / (days[last] - days[0]) * 576,
    y: 124 - (series.max > 0 ? point.value / series.max * 112 : 0),
  }));
  return <figure className="br-date-trend">
    <figcaption>{metricColumn.label}{unit} · 日期按实际间隔排列，缺失值处断线</figcaption>
    {series.max > 0 && <span className="br-trend-limit">{valueText(series.max)}</span>}
    <svg viewBox="0 0 600 136" width="100%" role="img" aria-label={`${metricColumn.label}时间折线图，${from} 至 ${to}`}>
      <line x1="12" x2="588" y1="124" y2="124" stroke="#9daebf"/>
      {points.map((point, index) => {
        const previous = points[index - 1];
        return <g key={point.index}>
          {previous && previous.index + 1 === point.index && <line className="br-trend-segment"
            x1={previous.x} y1={previous.y} x2={point.x} y2={point.y} stroke="currentColor" strokeWidth="2"/>}
          <circle className="br-trend-point" cx={point.x} cy={point.y} r="4" fill="currentColor">
            <title>{`${point.label} · ${valueText(point.value)}`}</title>
          </circle>
        </g>;
      })}
    </svg>
    <span className="br-trend-zero">{valueText(0)}</span>
    <div className="br-trend-dates"><span>{from}</span><span>{to}</span></div>
    <details><summary>查看 {points.length} 个日期的数值</summary>
      <ol>{points.map(point => <li key={point.index}><time dateTime={point.label}>{point.label}</time>{' · '}{valueText(point.value)}</li>)}</ol>
    </details>
  </figure>;
}
