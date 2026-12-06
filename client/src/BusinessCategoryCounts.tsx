import {useEffect,useId,useMemo,useState,type ReactNode} from 'react';
import type {StreamEvent} from './types';
import {legacyComparison,settledDashboard,type MetricBoard} from './settledDashboard';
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
  const scope = data.complete ? '本次查询完整结果' : data.noFurtherPages ? '本次查询返回结果' : data.page ? `第 ${data.page} 页返回结果` : '本次返回结果';
  return <figure className="br-count-comparison" aria-labelledby={titleId}>
    <figcaption id={titleId}><strong>各组记录数</strong><span>{scope} · {data.slices.length} 组 · 合计 {displayBusinessCell(data.total)} 条</span></figcaption>
    <div className="br-count-layout">
      <table className="br-share-legend" aria-label="各组记录数统计表">
        <thead><tr><th scope="col">分组</th><th scope="col">记录数（条）</th></tr></thead>
        <tbody>{data.slices.map(group => <tr key={group.label}><th scope="row">{group.label}</th><td>{displayBusinessCell(group.value)}</td></tr>)}</tbody>
      </table>
      <BusinessColumns points={data.slices}/>
    </div>
    {!data.complete && <p>{data.noFurtherPages?'图表以本次查询返回的各组为准。':'图表和合计只包含本次返回的分组，全部分组尚未核实。'}</p>}
  </figure>;
}

export function MetricComparison({events,runId,children}:{events:StreamEvent[];runId:string;children?:ReactNode}) {
  const current=useMemo(()=>settledDashboard(events,runId),[events,runId]);
  const [legacy,setLegacy]=useState<{events:StreamEvent[];runId:string;board:MetricBoard}>();
  useEffect(()=>{
    if(current)return;
    let active=true;
    void legacyComparison(events,runId).then(board=>{
      if(active && board)setLegacy({events,runId,board});
    });
    return ()=>{active=false;};
  },[current,events,runId]);
  const board=current??(legacy?.events===events && legacy.runId===runId?legacy.board:undefined);
  if(!board)return children??null;
  const max=Math.max(...board.metrics.map(m=>m.value));
  return <><figure className="br-count-comparison br-metric-comparison" aria-label="记录数对比">
    <figcaption><strong>记录数对比</strong><span>各项单独统计，不能相加</span></figcaption>
    {board.metrics.map(m=><div className="br-bar-row" key={m.receiptId}>
      <span>{m.label}</span>
      <div className="br-bar-track" aria-hidden="true"><div style={{width:(max?m.value/max*100:0)+'%'}}/></div>
      <strong>{displayBusinessCell(m.value)} 条</strong>
    </div>)}
    {board.metrics.some(m=>m.filterUnconfirmed)&&<p>业务系统未回显实际生效的筛选条件。</p>}
    {!board.scopeVerified&&<p>仅展示本次查询结果，账号可见范围未核实。</p>}
    {board.omitted>0&&<p>另有 {board.omitted} 项未取得可核实的数字。</p>}
  </figure>
  {children&&<details className="br-comparison-evidence"><summary>查看原始查询结果</summary>{children}</details>}</>;
}
