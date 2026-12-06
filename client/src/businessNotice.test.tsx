import {describe, expect, it} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import BusinessResults, {businessNoticesFromEvents, resultsFromEvents} from './BusinessResult';
import {parseHistoricalResult} from './HistoricalBusinessResults';
import type {StreamEvent, RunStatus} from './types';

const absence = () => ({schema_version:'huawi-count-receipt-absence/v1', status:'unavailable', reason:'filtered_count_requires_call_bound_execution_evidence', filters_present:true, executed_filter_evidence:false, business_result_emitted:false});
const event = (data:Record<string,unknown> = {success:true, count_receipt_absence:absence()}, id=1, run_id='run-1', type='tool.completed'):StreamEvent => ({id,run_id,type,created_at:'2026-12-01T00:00:00Z',data});
const render = (events:StreamEvent[], status:RunStatus='succeeded') => renderToStaticMarkup(<BusinessResults events={events} runId="run-1" status={status}/>);

describe('bounded customer-visible business diagnostics', () => {
  it('shows a fixed evidence warning without a result card, fabricated value or untrusted payload', () => {
    const e = event({success:true,count_receipt_absence:{...absence(), value:985743, detail:'UNTRUSTED_FILTER'},result_facts:{returned_rows:'unknown'}});
    const html=render([e]);
    expect(html).toContain('计数暂无法核验'); expect(html).toContain('无法核验筛选后的计数'); expect(html).toContain('未核验不代表数量为零');
    expect(html).not.toContain('UNTRUSTED_FILTER'); expect(html).not.toContain('985743'); expect(html).not.toContain('导出当前结果');
    expect(resultsFromEvents([e],'run-1')).toEqual([]);
  });
  it('distinguishes the two existing failure categories without guessing a cause', () => {
    const html=render([event({success:false,error_code:'HARNESS_MCP_TOOL_FAILED',error_message:'UNTRUSTED_FAILURE'}),event({success:false,error_code:'HARNESS_MCP_SCHEMA_CHANGED'},2)]);
    expect(html).toContain('具体失败原因尚未确认'); expect(html).toContain('目录或定义校验未通过'); expect(html).not.toContain('UNTRUSTED_FAILURE'); expect(html).not.toContain('导出当前结果');
    expect(businessNoticesFromEvents([event({success:false,error_code:'UNKNOWN'})],'run-1','failed')).toEqual([]);
    expect(render([event({success:false,error_code:'HARNESS_MCP_TOOL_ERROR',error_message:'UNTRUSTED_REMOTE_FAILURE_PAYLOAD'})])).toContain('上游业务工具明确报告执行失败');
    expect(render([event({success:false,error_code:'HARNESS_MCP_TOOL_ERROR',error_message:'UNTRUSTED_REMOTE_FAILURE_PAYLOAD'})])).not.toContain('UNTRUSTED_REMOTE_FAILURE_PAYLOAD');
  });
  it('shows the verified failure reason and request reference for the failed query', () => {
    const requestId = '12345678-1111-2222-3333-445566778899';
    const view = (upstream: unknown, errorCode = 'HARNESS_MCP_TOOL_ERROR') => render([event({
      success: false, error_code: errorCode, upstream_error: upstream, error_message: 'RAW_UNTRUSTED_MESSAGE'
    })], 'failed');
    const procurement = view({code: 'QUERY_NOT_SUPPORTED', request_id: requestId});
    expect(procurement).toContain('上游不支持本次查询');
    expect(procurement).toContain('QUERY_NOT_SUPPORTED');
    expect(procurement).toContain(requestId);
    expect(procurement).not.toContain('RAW_UNTRUSTED_MESSAGE');
    expect(procurement).not.toContain('导出当前结果');
    expect(view({code: 'EXECUTION_FAILED'})).toContain('上游执行失败（EXECUTION_FAILED）');
    expect(view({code: 'EXECUTION_FAILED'})).not.toContain('请求号');
    expect(view({code: 'UNKNOWN', request_id: requestId})).not.toContain(requestId);
    expect(view({code: 'QUERY_NOT_SUPPORTED', request_id: 'PRIVATE_TEXT'})).not.toContain('PRIVATE_TEXT');
    expect(view({code: 'QUERY_NOT_SUPPORTED', request_id: requestId}, 'HARNESS_MCP_TOOL_FAILED')).not.toContain(requestId);
  });
  it('shows a bounded notice for a rejected request before dispatch and preserves verified results', () => {
    const rejected = {success:false,error_code:'HARNESS_ARGUMENTS_INVALID',error_stage:'argument_validation',
      tool_name:'mcp__c'+'a'.repeat(32)+'__query',tool_call_id:'rejected-call',
      error_message:'UNTRUSTED_TEXT',arguments:{field:'PRIVATE_REQUEST_DATA'}};
    const failed = event(rejected);
    const html = render([failed,event({...rejected,tool_call_id:'next-bad-call'},2)]);
    expect(html).toContain('有一次业务请求未发送');
    expect(html.match(/aria-label="有一次业务请求未发送"/g)).toHaveLength(1);
    expect(html).toContain('业务系统未收到该请求');
    expect(html).not.toContain('UNTRUSTED_TEXT');
    expect(html).not.toContain('PRIVATE_REQUEST_DATA');
    expect(resultsFromEvents([failed],'run-1')).toEqual([]);
    expect(render([event({...rejected,tool_name:'mcp__workspace__query'})])).toBe('');
    expect(render([event({...rejected,tool_name:'mcp__c'+'a'.repeat(32)+'__call'})])).toBe('');
    expect(render([event({...rejected,error_stage:'dispatch'})])).toBe('');
    expect(render([failed,event({tool_call_id:'rejected-call'},2,'run-1','tool.discarded')])).toBe('');
    expect(render([event({tool_call_id:'rejected-call'},1,'run-1','tool.dispatched'),event(rejected,2)])).toBe('');
    const verified = event({success:true,business_result:{schema_version:'business-result/v1',title:'已取得的查询',
      columns:[{key:'count',label:'计数'}],rows:[{count:0}],warnings:[]}},2);
    expect(render([failed,verified])).toContain('已取得的查询');
    expect(resultsFromEvents([failed,verified],'run-1')).toHaveLength(1);
  });
  it('rejects malformed, conflicting, child, foreign, discarded and late events', () => {
    const terminal=event({status:'succeeded'},8,'run-1','run.completed');
    const call=event({success:true, count_receipt_absence:absence(),tool_call_id:'discarded-call'},5);
    const discard=event({tool_call_id:'discarded-call'},6,'run-1','tool.discarded');
    const invalid=[event({success:true,count_receipt_absence:{...absence(),reason:'UNKNOWN'}},1),event({success:true,count_receipt_absence:{...absence(),business_result_emitted:true}},2),event({success:true,count_receipt_absence:absence(),business_result:{}},3),event({success:true,count_receipt_absence:absence(),subagent_child_id:'child'},4),call,discard,event({success:true,count_receipt_absence:absence()},7,'other'),terminal,event({success:true,count_receipt_absence:absence()},9)];
    expect(businessNoticesFromEvents(invalid,'run-1','succeeded')).toEqual([]);
    for(const status of ['cancelled','cancelling','interrupted'] as const) expect(render([event()],status)).toBe('');
    expect(render([event(),event({status:'interrupted'},2,'run-1','run.completed')])).toBe('');
  });
  it('retains a real card separately from another failed call and never interprets a valid zero as unavailable',()=>{
    const card={schema_version:'business-result/v1',title:'实际查询',columns:[{key:'count',label:'计数'}],rows:[{count:0}],warnings:[]};
    const html=render([event({success:true,business_result:card}),event({success:false,error_code:'HARNESS_MCP_TOOL_FAILED'},2)]);
    expect(html).toContain('实际查询'); expect(html).toContain('导出当前结果'); expect(html).toContain('具体失败原因尚未确认');
    expect(businessNoticesFromEvents([event({success:true,business_result:card})],'run-1','succeeded')).toEqual([]);
  });
  it('renders the same warning for the exact authenticated historical trace and deduplicates repeated events',()=>{
    const e=event(); const trace={schema_version:1,run:{id:'run-1',conversation_id:'c',assistant_message_id:'a',status:'succeeded'},events:[e,e,event({status:'succeeded'},2,'run-1','run.completed')]};
    const result=parseHistoricalResult(trace,{conversationId:'c',runId:'run-1',messageId:'a'});
    expect(businessNoticesFromEvents(result.events,result.runId,result.status)).toHaveLength(1);
    expect(render(result.events,result.status)).toContain('计数暂无法核验');
  });
});


it('does not call a successfully recovered aggregate refusal an unresolved failure',()=>{
  const runId='r-paged',tool='mcp__c'+'a'.repeat(32)+'__query';
  const dataset='erp_pur_bill';
  const make=(id:number,type:string,data:Record<string,unknown>)=>({id,type,run_id:runId,created_at:'',data});
  const events=[
    make(1,'tool.started',{tool_call_id:'bad',tool_name:tool,arguments:{dataset}}),
    make(2,'tool.completed',{tool_call_id:'bad',tool_name:tool,success:false,error_code:'HARNESS_MCP_TOOL_ERROR',upstream_error:{code:'QUERY_NOT_SUPPORTED'}}),
    make(3,'tool.started',{tool_call_id:'p1',tool_name:tool,arguments:{dataset}}),
    make(4,'tool.completed',{tool_call_id:'p1',tool_name:tool,success:true}),
    make(5,'tool.started',{tool_call_id:'p2',tool_name:tool,arguments:{dataset}}),
    make(6,'tool.completed',{tool_call_id:'p2',tool_name:tool,success:true,
      paged_count_receipt:{kind:'host_count_from_list_pages',run_id:runId,dataset,has_more:false,aggregate_failure_call:'bad',page_calls:['p1','p2']},
      business_result:{schema_version:'business-result/v1',columns:[{key:'n',label:'订单数'}],rows:[{n:384}]}}),
  ];
  expect(businessNoticesFromEvents(events,runId,'succeeded')).toHaveLength(0);
  expect(businessNoticesFromEvents(events.slice(0,-1),runId,'succeeded')).toHaveLength(1);
  expect(businessNoticesFromEvents(events.map(e=>e.id===6?{...e,data:{...e.data,paged_count_receipt:{...(e.data.paged_count_receipt as Record<string,unknown>),dataset:'other'}}}:e),runId,'succeeded')).toHaveLength(1);
});
