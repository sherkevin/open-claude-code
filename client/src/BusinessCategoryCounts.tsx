import {useId} from 'react';
import type {ResultColumn} from './BusinessResult';
import {displayBusinessCell} from './businessChartDisplay';
import type {GroupCounts} from './businessGroupShares';
import './business-category-counts.css';

type Point = {label: string; value: number};

export function BusinessColumns({points, metricColumn}: {points: Point[]; metricColumn?: ResultColumn}) {
  const max = Math.max(0,...points.map(point => point.value));
  return <div className="br-columns-scroll" aria-label="柱状图，可横向滚动" tabIndex={0}>
    <ol className="br-columns">{points.map((point,i) => <li key={i}>
      <strong>{displayBusinessCell(point.value,metricColumn)}</strong>
      <div className="br-column-track" aria-hidden="true"><span style={{height: `${max ? point.value / max * 100 : 0}%`}}/></div>
      <span className="br-column-label" title={point.label}>{point.label}</span>
    </li>)}</ol>
  </div>;
}

export function BusinessCategoryCounts({data}: {data: GroupCounts}) {
  const titleId = useId();
  const scope = data.complete ? '本次查询完整结果' : data.page ? `第 ${data.page} 页返回结果` : '本次返回结果';
  return <figure className="br-count-comparison" aria-labelledby={titleId}>
    <figcaption id={titleId}><strong>各组记录数</strong><span>{scope} · {data.slices.length} 组 · 合计 {displayBusinessCell(data.total)} 条</span></figcaption>
    <div className="br-count-layout">
      <table className="br-share-legend" aria-label="各组记录数统计表">
        <thead><tr><th scope="col">分组</th><th scope="col">记录数（条）</th></tr></thead>
        <tbody>{data.slices.map(group => <tr key={group.label}><th scope="row">{group.label}</th><td>{displayBusinessCell(group.value)}</td></tr>)}</tbody>
      </table>
      <BusinessColumns points={data.slices}/>
    </div>
    {!data.complete && <p>图表和合计只包含本次返回的分组，全部分组尚未核实。</p>}
  </figure>;
}
