import type {ReactNode} from 'react';
import type {RunStatus,StreamEvent} from './types';
import {settledDashboard,independentDashboardCounts} from './settledDashboard';

type Props={runId:string;status?:RunStatus;events?:StreamEvent[];unavailable?:boolean;hasResultAction?:boolean;children?:ReactNode};

// Use the host's evidence for the primary answer. Original generated text stays
// available separately even when it claims that an unverified board exists.
export function DashboardAnswer({runId,status,events,unavailable,hasResultAction,children}:Props){
  const board=events&&settledDashboard(events,runId);
  const finished=!!events?.some(e=>e.run_id===runId&&e.type==='run.completed')||status==='interrupted'||status==='cancelled';
  const singles=!board&&finished&&events?independentDashboardCounts(events,runId):[];
  return <div className="dashboard-answer">
    {board?<><strong>本次看板已生成</strong><ul>{board.metrics.map(m=><li key={m.receiptId}>{m.label} · {m.value.toLocaleString('zh-CN')} 条</li>)}</ul></>
      : finished?<><strong>这次没有生成看板</strong><p>{singles.length?'以下记录数已分别查到，本次汇总未能把它们编入看板。':'至少需要两项已核实并完成汇总的记录数。已返回的数据仍可在本次业务结果中查看。'}</p>
        {singles.length>0&&<ul>{singles.map(m=><li key={m.receiptId}>{m.label} · {m.value.toLocaleString('zh-CN')} 条 <small>（查询回执 {m.receiptId}）</small></li>)}</ul>}</>
      : unavailable?<p>当前无法核对这次看板的查询回执。</p>:<p>正在核对本次看板的查询回执…</p>}
    {!hasResultAction && (board || singles.length>0) && <button type="button" className="br-export" onClick={()=>document.getElementById('business-results-'+runId)?.scrollIntoView({block:'start'})}>查看本次业务结果</button>}
    {children&&<details><summary>查看助手原答</summary>{children}</details>}
  </div>;
}
