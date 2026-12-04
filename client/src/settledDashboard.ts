import type {StreamEvent} from './types';

export type DashboardMetric = {label: string; value: number; receiptId: number; filterUnconfirmed: boolean};
export type MetricBoard = {metrics: DashboardMetric[]; scopeVerified: boolean; omitted: number};
const hostTool = 'mcp__workspace__metric_batch_receipt';
const query = /^mcp__c[0-9a-f]{32}__query$/;
const object = (v:unknown):v is Record<string,unknown> => !!v && typeof v==='object' && !Array.isArray(v);
const exactCount = (v:unknown):v is number => typeof v==='number' && Number.isSafeInteger(v) && v>=0;
type Pair = {start: StreamEvent; end: StreamEvent};

function dashboardCalls(events:StreamEvent[],runId:string){
  const scoped=events.filter(e=>e.run_id===runId);
  const terminal=scoped.filter(e=>e.type==='run.completed');
  if(terminal.length!==1 || !['succeeded','failed'].includes(String(terminal[0].data.status))) return;
  const calls=new Map<string,StreamEvent[]>();
  for(const e of scoped){
    const id=e.data.tool_call_id;
    if(typeof id!=='string' || !id || e.data.subagent_child_id || !['tool.started','tool.completed','tool.discarded'].includes(e.type))continue;
    const trace=calls.get(id)??[];trace.push(e);calls.set(id,trace);
  }
  function pair(id:unknown):Pair|undefined {
    if(typeof id!=='string')return;
    const trace=calls.get(id);
    if(trace?.length!==2)return;
    const start=trace.find(e=>e.type==='tool.started'),end=trace.find(e=>e.type==='tool.completed');
    if(!start||!end||start.id>=end.id||end.id>=terminal[0].id||end.data.success!==true||start.data.tool_name!==end.data.tool_name)return;
    return {start,end};
  }
  return {scoped,pair};
}

// Use the host settlement for business labels and the individual ERP receipt for
// values. Never treat a plan, generated answer, or a follow-up from another run as data.
export function settledDashboard(events:StreamEvent[],runId:string):MetricBoard|undefined {
  return checkedCounts(events,runId);
}

// Earlier hosts hashed the same query as UTF-8 for the batch and escaped JSON
// for the single count. Accept that pair only after verifying both digests.
async function matchesLegacyPair(args:Record<string,unknown>,batch:string,receipt:string) {
  const json=JSON.stringify(args,(_,v)=>object(v)?Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v);
  const escaped=json.replace(/[\u007f-\uffff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
  async function digest(text:string) {
    const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
    return Array.from(new Uint8Array(bytes),n=>n.toString(16).padStart(2,'0')).join('');
  }
  return json!==escaped && await digest(json)===batch && await digest(escaped)===receipt;
}

export async function legacyComparison(events:StreamEvent[],runId:string) {
  const proofs:Promise<boolean>[]=[];
  const board=checkedCounts(events,runId,proofs);
  const valid=await Promise.all(proofs);
  return valid.length && valid.every(Boolean) ? board : undefined;
}

function checkedCounts(events:StreamEvent[],runId:string,proofs?:Promise<boolean>[]):MetricBoard|undefined {
  const context=dashboardCalls(events,runId);
  if(!context)return;
  const {scoped,pair}=context;
  const settlements=scoped.filter(e=>e.type==='tool.started'&&e.data.tool_name===hostTool&&object(e.data.arguments)&&e.data.arguments.operation==='settle');
  if(settlements.length!==1)return;
  const settle=pair(settlements[0].data.tool_call_id);
  const batch=settle?.end.data.metric_batch_receipt;
  if(!settle||!object(batch)||batch.schema!=='kaiwu-metric-batch/v1'||!Array.isArray(batch.metrics)||batch.metrics.length<2||batch.metrics.length>32)return;
  const metrics:DashboardMetric[]=[];
  let scopeVerified=batch.erp_scope_verified===true;
  const hashes=new Set<string>(), ids=new Set<string>(), labels=new Set<string>();
  for(const item of batch.metrics){
    if(!object(item))return;
    if(item.status!=='returned')continue;
    const call=pair(item.tool_call_id);
    if(!call||call.end.id>=settle.start.id||!query.test(String(call.end.data.tool_name))|| !object(call.start.data.arguments))return;
    const args=call.start.data.arguments, receipt=call.end.data.count_receipt, projection=call.end.data.business_result;
    if(!object(receipt)||receipt.receipt_kind!=='tool_reported_count_cells'||!object(projection)||projection.synthetic===true||projection.truncated===true||projection.complete===false
      ||!Array.isArray(projection.rows)||projection.rows.length!==1||!object(projection.rows[0])
      ||receipt.dataset!==item.dataset||args.dataset!==item.dataset||receipt.returned_aggregate_rows!==1||!Array.isArray(receipt.counts)||receipt.counts.length!==1
      ||item.field!=='*'||item.aggregate!=='count'||item.value_precision!=='structured_integer'||!exactCount(item.value)
      ||typeof item.alias!=='string'||typeof item.label!=='string'||!item.label.trim()||item.label.length>200
      ||typeof item.query_sha256!=='string'||!/^[a-f0-9]{64}$/.test(item.query_sha256)||typeof item.tool_call_id!=='string')return;
    const counted=receipt.counts[0],selected=Array.isArray(args.select)&&args.select.length===1?args.select[0]:undefined;
    if(!object(counted)||!object(selected)||[counted,selected].some(c=>c.alias!==item.alias||c.aggregate!==item.aggregate||c.field!==item.field)
      ||counted.value!==item.value||projection.rows[0][item.alias]!==item.value||Object.keys(projection.rows[0]).length!==1
      ||(args.filters!==undefined&&!Array.isArray(args.filters))||(Array.isArray(args.filters)?args.filters.length:0)!==item.filter_count
      ||ids.has(item.tool_call_id)||hashes.has(item.query_sha256)||labels.has(item.label))return;
    if(item.filter_count && receipt.requested_filter_count!==item.filter_count) return;
    if((item.filter_count || receipt.request_sha256!==undefined) && receipt.request_sha256!==item.query_sha256){
      if(!proofs||!item.filter_count||typeof receipt.request_sha256!=='string'||!globalThis.crypto?.subtle)return;
      proofs.push(matchesLegacyPair(args,item.query_sha256,receipt.request_sha256).catch(()=>false));
    }
    scopeVerified=scopeVerified && receipt.scope_verified===true;
    hashes.add(item.query_sha256); ids.add(item.tool_call_id); labels.add(item.label);
    metrics.push({label:item.label,value:item.value,receiptId:call.end.id,
      filterUnconfirmed:typeof item.filter_count==='number'&&item.filter_count>0&&receipt.applied_filters_status!=='verified'});
  }
  if(metrics.length<2)return;
  return {metrics,omitted:batch.metrics.length-metrics.length,scopeVerified};
}

// An individual count may succeed even when the multi-metric settlement cannot
// associate it with the plan. Only display unfiltered counts here. This never
// creates a board or changes a previous settlement.
export function independentDashboardCounts(events:StreamEvent[],runId:string){
  const scope=dashboardCalls(events,runId);
  if(!scope)return [];
  const {scoped,pair}=scope;
  const plans=scoped.filter(e=>e.type==='tool.started'&&e.data.tool_name===hostTool&&object(e.data.arguments)&&e.data.arguments.operation==='begin');
  const plan=plans.length===1?pair(plans[0].data.tool_call_id)?.end.data.metric_batch_receipt:undefined;
  const labels=object(plan)&&plan.schema==='kaiwu-metric-batch/v1'&&Array.isArray(plan.metrics)?plan.metrics:[];
  const verified=new Map<string,DashboardMetric|null>();
  for(const e of scoped){
    if(e.type!=='tool.started'||!query.test(String(e.data.tool_name)))continue;
    const call=pair(e.data.tool_call_id),args=e.data.arguments;
    if(!call||!object(args)||typeof args.dataset!=='string'||!Array.isArray(args.select)||args.select.length!==1)continue;
    const k=args.dataset, sel=args.select[0], c=call.end.data.count_receipt,card=call.end.data.business_result;
    if(Object.keys(args).some(key=>!['dataset','select','include_total','rows','page','filters'].includes(key))
      ||(args.filters!==undefined&&(!Array.isArray(args.filters)||args.filters.length))
      ||!object(sel)||sel.aggregate!=='count'||sel.field!=='*'||typeof sel.alias!=='string'
      ||!object(c)||c.dataset!==k||c.receipt_kind!=='tool_reported_count_cells'||c.returned_aggregate_rows!==1
      ||!Array.isArray(c.counts)||c.counts.length!==1||!object(c.counts[0])||c.counts[0].alias!==sel.alias
      ||c.counts[0].aggregate!=='count'||c.counts[0].field!=='*'||!exactCount(c.counts[0].value)
      ||!object(card)||card.synthetic===true||card.truncated===true||!Array.isArray(card.rows)||card.rows.length!==1
      ||!object(card.rows[0])||Object.keys(card.rows[0]).length!==1||card.rows[0][sel.alias]!==c.counts[0].value)continue;
    const names=labels.filter(x=>object(x)&&x.dataset===k&&x.field==='*'&&x.aggregate==='count'&&x.alias===sel.alias&&x.filter_count===0&&typeof x.label==='string'&&x.label.trim()&&x.label.length<=200);
    const label=names.length===1?String(names[0].label):k;
    verified.set(k,verified.has(k)?null:{label,value:c.counts[0].value,receiptId:call.end.id,filterUnconfirmed:false});
  }
  return [...verified.values()].filter((item):item is DashboardMetric=>item!==null);
}
