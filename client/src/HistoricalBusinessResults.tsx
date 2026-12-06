import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Database, RefreshCw } from 'lucide-react';
import { api, errorText } from './api';
import { Button, ErrorNotice, Loader, Modal } from './components';
import BusinessResults, { BusinessResultCard, businessNoticesFromEvents, resultsFromEvents } from './BusinessResult';
import {DashboardAnswer} from './DashboardAnswer';
import {receiptGrouping, requestedDisplay} from './businessChartDisplay';
import {groupCountResults} from './businessGroupShares';
import {MetricComparison} from './BusinessCategoryCounts';
import { datasetDescriptionsFromEvents } from './DatasetDescriptions';
import type { Message, StreamEvent } from './types';

type ResultTarget = { conversationId: string; runId: string; messageId: string; question?: string; dashboardAnswer?: ReactNode };
type HistoricalResult = { runId: string; events: StreamEvent[]; status: 'succeeded' | 'failed' };
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);

/** Offer one entry per past answer; the authenticated trace confirms the final message on demand. */
export function historicalResultMessages(messages: Message[], conversationId: string, currentRunId?: string) {
  const latest = new Map<string, string>();
  const empty = new Map<string, string>();
  for (const message of messages) {
    if (message.conversation_id === conversationId && message.role === 'assistant' && message.run_id && message.run_id !== currentRunId) {
      if (message.text || message.file_ids.length) latest.set(message.run_id, message.id);
      else empty.set(message.run_id, message.id);
    }
  }
  // Failed model transport may leave an empty assistant message after tools succeeded.
  // The authenticated trace still has to confirm its identity, status and result data.
  for (const [runId, messageId] of empty) if (!latest.has(runId)) latest.set(runId, messageId);
  return new Set(latest.values());
}

export function parseHistoricalResult(value: unknown, target: ResultTarget): HistoricalResult {
  if (!object(value) || value.schema_version !== 1 || !object(value.run) || !Array.isArray(value.events)) throw new Error('执行记录格式无法识别，请重新读取。');
  const run = value.run;
  if (run.id !== target.runId || run.conversation_id !== target.conversationId || run.assistant_message_id !== target.messageId) throw new Error('这份执行记录与当前回答不一致，未展示业务结果。');
  if (run.status !== 'succeeded' && run.status !== 'failed') throw new Error('这次任务尚未结束或已取消、中断，不能展示为已完成的业务结果。');
  if (!value.events.every(event => object(event) && event.run_id === target.runId && Number.isSafeInteger(event.id) && typeof event.type === 'string' && typeof event.created_at === 'string' && object(event.data))) throw new Error('执行记录中的事件无法核对，未展示业务结果。');
  const events = value.events as StreamEvent[];
  if (events.some(event => event.type === 'run.completed' && event.data.status !== run.status)) throw new Error('执行状态不一致，未展示业务结果。');
  return { runId: target.runId, status: run.status, events };
}

export async function loadHistoricalResult(target: ResultTarget, signal?: AbortSignal) {
  const value = await api<unknown>(`/runs/${encodeURIComponent(target.runId)}/trace`, { signal, cache: 'no-store' });
  return parseHistoricalResult(value, target);
}

export default function HistoricalBusinessResults(props: ResultTarget) {
  // Switching the target discards the previous view before any new data can render.
  return <HistoricalResultAction key={`${props.conversationId}:${props.runId}:${props.messageId}`} {...props}/>;
}

// Historical answers use the same run-bound cards as live responses. A
// grouped query is not a batch of unrelated scalar metrics.
export function HistoricalRequestedChart({result,question}: {result: HistoricalResult; question: string}) {
  const display=requestedDisplay(question);
  if(result.status!=='succeeded'||!display.chart||display.table||display.suppressChart)return null;
  const cards=resultsFromEvents(result.events,result.runId,result.status);
  const grouped=cards.filter(({event,result:card})=>
    (receiptGrouping(event.data.matrix_receipt,card.columns)?.length??0)>0 && card.rows.length>=2);
  const shares=display.chart==='donut'?groupCountResults(result.events,result.runId,grouped,'share'):new Map();
  const counts=display.chart==='auto'?groupCountResults(result.events,result.runId,grouped,'categories'):new Map();
  if(grouped.length)return <>{grouped.map(({event,result:card})=>
    <BusinessResultCard key={event.id} result={card} runId={result.runId} eventId={event.id}
      question={question} groupBy={receiptGrouping(event.data.matrix_receipt,card.columns)}
      requestedChart={display.chart==='donut'?undefined:display.chart}
      requestedShare={display.chart==='donut'} share={shares.get(event.id)} categoryCounts={counts.get(event.id)}/>)}</>;
  return display.chart==='auto'?<MetricComparison events={result.events} runId={result.runId}/>:null;
}

function HistoricalResultAction(target: ResultTarget) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<HistoricalResult | null>(null);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const probe=useRef<HTMLDivElement>(null);
  const {conversationId,runId,messageId}=target;
  const hasAnswer=target.dashboardAnswer!==undefined;
  const display=requestedDisplay(target.question??'');
  const compare=!hasAnswer && !!display.chart && !display.table && !display.suppressChart;
  const inline=hasAnswer||compare;
  const load=useCallback(async (show=true)=>{
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    if(show)setOpen(true);
    setLoading(true); setResult(null); setError('');
    try {
      const next = await loadHistoricalResult({conversationId,runId,messageId}, controller.signal);
      if (!controller.signal.aborted) setResult(next);
    } catch (e) { if (!controller.signal.aborted) setError(errorText(e)); }
    finally { if (!controller.signal.aborted) setLoading(false); }
  },[conversationId,runId,messageId]);
  useEffect(()=>{
    const node=probe.current;
    if(!inline||!node)return;
    if(typeof IntersectionObserver==='undefined'){void load(false);return;}
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(e=>e.isIntersecting)){observer.disconnect();if(!request.current||request.current.signal.aborted)void load(false);}
    });
    observer.observe(node);
    return ()=>observer.disconnect();
  },[inline,load]);
  const close = () => {
    setOpen(false);
    if(!inline){request.current?.abort();setResult(null);setError('');setLoading(false);}
  };
  const hasResults = result && (resultsFromEvents(result.events, result.runId, result.status).length > 0
    || businessNoticesFromEvents(result.events, result.runId, result.status).length > 0
    || datasetDescriptionsFromEvents(result.events, result.runId, result.status).length > 0);
  return <>
    {hasAnswer&&<div ref={probe}><DashboardAnswer runId={target.runId} events={result?.events} status={result?.status} unavailable={!!error} hasResultAction>{target.dashboardAnswer}</DashboardAnswer></div>}
    {compare&&<div ref={probe}>{result?.status==='succeeded'&&<HistoricalRequestedChart result={result} question={target.question??''}/>}</div>}
    <Button variant="ghost" onClick={() => void load()}><Database size={15}/>查看本次业务结果</Button>
    {open && <Modal title="本次业务结果" description="历史查询结果。数据时间与查询范围见各结果卡片。" wide onClose={close}>
      <div className="modal-body">
        {loading ? <Loader text="正在读取本次业务结果…"/> : error ? <><ErrorNotice message={error}/><Button variant="secondary" onClick={() => void load()}><RefreshCw size={15}/>重新读取</Button></> : result ? hasResults ? <BusinessResults events={result.events} runId={result.runId} status={result.status} question={target.question}/> : <p className="section-help">{result.status==='failed'?'这次任务未完成，也没有取得可展示的业务数据。':'这次回答没有可展示的业务结果卡片。请查看回答正文和引用来源。'}</p> : null}
      </div>
    </Modal>}
  </>;
}
