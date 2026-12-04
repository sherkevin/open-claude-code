import {renderToStaticMarkup} from 'react-dom/server';
import {describe,expect,it} from 'vitest';
import BusinessResults from './BusinessResult';
import {settledDashboard,independentDashboardCounts,legacyComparison} from './settledDashboard';
import themes from './dashboardThemes.json';
import type {StreamEvent} from './types';

const external='mcp__c'+'b'.repeat(32)+'__query';
const host='mcp__workspace__metric_batch_receipt';
const schema='business-result/v1';
function event(id:number,type:string,data:Record<string,unknown>):StreamEvent {
  return {id,type,run_id:'own',created_at:'2030-01-01',data};
}
function fixture(){
  const metrics=[{label:'目录甲',value:0},{label:'目录乙',value:12}].map((m,i)=>({...m,tool_call_id:'query-'+i,status:'returned',
    dataset:'test_'+i,field:'*',aggregate:'count',alias:'amount',filter_count:0,query_sha256:(i?'a':'b').repeat(64),value_precision:'structured_integer'}));
  const events:StreamEvent[]=[];
  for(const [i,m] of metrics.entries()){
    const sel={aggregate:'count',field:'*',alias:'amount'};
    const base={tool_call_id:m.tool_call_id,tool_name:external};
    events.push(event(3*i+1,'tool.started',{...base,arguments:{dataset:m.dataset,select:[sel]}}),
      event(3*i+2,'tool.completed',{...base,success:true,count_receipt:{dataset:m.dataset,receipt_kind:'tool_reported_count_cells',
        returned_aggregate_rows:1,counts:[{...sel,value:m.value}]},business_result:{schema_version:schema,title:m.label,rows:[{amount:m.value}],columns:[{key:'amount',label:'记录数'}]}}));
  }
  events.push(event(8,'tool.started',{tool_name:host,tool_call_id:'settle',arguments:{operation:'settle'}}),
    event(9,'tool.completed',{tool_name:host,tool_call_id:'settle',success:true,metric_batch_receipt:{
      schema:'kaiwu-metric-batch/v1',complete:true,erp_scope_verified:false,metrics}}),event(10,'run.completed',{status:'succeeded'}));
  return {events,metrics};
}
const render=(events:StreamEvent[],question:string)=>renderToStaticMarkup(<BusinessResults events={events} runId="own" status="succeeded" question={question}/>);
describe('authenticated metric board',()=>{
  it('shows one board with two independent actual count panels on explicit request, and preserves zero',()=>{
    const {events}=fixture();const html=render(events,'请生成数据大屏');
    expect(html.match(/class="br-private-dashboard"/g)).toHaveLength(1);
    expect(html.match(/class="br-board-panel"/g)).toHaveLength(2);
    expect(html).toContain('目录甲');expect(html).toContain('>0<span>');expect(html).toContain('>12<span>');
    expect(html).toContain('账套、组织与可见范围尚未另行核实');expect(html).toContain('查看原始查询结果');
    for(const question of ['两个目录的记录数','不要看板，只要表格','为什么要做看板？','请画一张图'])expect(render(events,question)).not.toContain('class="br-private-dashboard"');
  });
  it('includes all nine preset choices and accepts a requested native palette',()=>{
    const html=render(fixture().events,'请生成浅色看板');expect(themes).toHaveLength(9);
    for(const t of themes)expect(html).toContain(t.name);
    expect(html).toMatch(/value="minimal-white" selected/);
  });
  it('does not mix runs, reuse discarded or unverified data, or construct panels out of failures',()=>{
    const {events}=fixture();for(const bad of [
      events.filter(e=>e.id!==2),[...events,event(7,'tool.discarded',{tool_call_id:'query-0'})],
      events.map(e=>e.id===2?{...e,run_id:'other'}:e),[...events,events[1]],events.filter(e=>e.type!=='run.completed'),
      events.map(e=>e.id===5?{...e,data:{...e.data,success:false}}:e),
      events.map(e=>e.id===2?{...e,data:{...e.data,count_receipt:null}}:e),
    ])expect(settledDashboard(bad,'own')).toBeUndefined();
    const one=fixture();one.metrics[1].status='unavailable';expect(render(one.events,'生成看板')).not.toContain('class="br-private-dashboard"');
    const conflict=fixture();conflict.metrics[1].value=100;expect(settledDashboard(conflict.events,'own')).toBeUndefined();
    const duplicate=fixture();duplicate.metrics[1].query_sha256=duplicate.metrics[0].query_sha256;expect(settledDashboard(duplicate.events,'own')).toBeUndefined();
  });
});
it('retains independently verified unfiltered counts without ever turning a failed settlement into a board',()=>{
  const f=fixture();f.metrics.forEach(m=>{m.status='not_called'});
  expect(settledDashboard(f.events,'own')).toBeUndefined();
  expect(independentDashboardCounts(f.events,'own').map(m=>[m.label,m.value,m.receiptId])).toEqual([['test_0',0,2],['test_1',12,5]]);
  expect(independentDashboardCounts([...f.events,event(7,'tool.discarded',{tool_call_id:'query-1'})],'own')).toHaveLength(1);
  expect(independentDashboardCounts(f.events,'another')).toEqual([]);
});

it('compares only settled counts on explicit chart requests and retains the original cards',()=>{
  const {events}=fixture();
  for(const question of ['两个目录各有多少条？帮我画个图。','请画一张图','用图表展示']){
    const html=render(events,question);
    expect(html).toContain('记录数对比');
    expect(html.match(/class="br-bar-row"/g)).toHaveLength(2);
    expect(html).toContain('0 条');
    expect(html).toContain('查看原始查询结果');
    expect(html).toContain('账号可见范围未核实');
  }
  for(const question of ['怎么画图？','画个图，不用画图','只要表格','画个图，改成表格','画环形图','字段名叫“画个图”'])
    expect(render(events,question)).not.toContain('记录数对比');
  const invalid=render(events.filter(e=>e.id!==2),'画个图');
  expect(invalid).not.toContain('查看原始查询结果');
  expect(invalid).toContain('目录乙');
});
it('verifies both encodings of historic filtered count queries without accepting a mismatched digest',async()=>{
  const {events,metrics}=fixture();
  const filter={field:'kind',op:'eq',value:'甲'};
  Object.assign(events[2].data.arguments as object,{filters:[filter]});
  Object.assign(metrics[1],{filter_count:1,query_sha256:'3bf26fb6aa949ac76e59ee0363dc6c3baede96900892c2f2421a28dc1abab6d0'});
  const receipt=Object.assign(events[3].data.count_receipt as object,{requested_filter_count:1,
    request_sha256:'c547c6f6d17fbadc8af175cba9926a093c49c829e48446c5d0e29a52f7ac64c3'});
  expect(settledDashboard(events,'own')).toBeUndefined();
  expect((await legacyComparison(events,'own'))?.metrics[1]).toMatchObject({value:12,filterUnconfirmed:true});
  filter.value='乙';
  expect(await legacyComparison(events,'own')).toBeUndefined();
  filter.value='甲';
  receipt.request_sha256='a'.repeat(64);
  expect(await legacyComparison(events,'own')).toBeUndefined();
});
