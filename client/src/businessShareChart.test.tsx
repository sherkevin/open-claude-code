import {renderToStaticMarkup} from 'react-dom/server';
import {describe,expect,it} from 'vitest';
import BusinessResults from './BusinessResult';
import {requestedDisplay} from './businessChartDisplay';
import type {StreamEvent} from './types';

const source = {tool_name:`mcp__c${'a'.repeat(32)}__query`,tool_call_id:'fixture-call'};
const common = {run_id:'fixture-run',created_at:'2030-01-01T00:00:00Z'};
const groups = [{Unit_Name:'箱',entries:2},{Unit_Name:'件',entries:6}];
function fixture(rows: Record<string,unknown>[] = groups) {
  const args = {dataset:'fixture_items',page:1,rows:20,group_by:['Unit_Name'],select:[{field:'Unit_Name'},{field:'*',aggregate:'count',alias:'entries'}]};
  const receipt = {dataset:args.dataset,grouped:true,group_by:args.group_by,page:1,page_size:20,
    returned_rows:rows.length,has_more:false,select_column_binding:'exact_selected_field_or_alias'};
  const card = {schema_version:'business-result/v1',title:'目录分组',columns:[{key:'Unit_Name',label:'计量单位'},{key:'entries',label:'记录数'}],rows};
  const start:StreamEvent = {...common,id:1,type:'tool.started',data:{...source,arguments:args}};
  const end:StreamEvent = {...common,id:2,type:'tool.completed',data:{...source,success:true,matrix_receipt:receipt,business_result:card}};
  return {start,end,args,receipt,card};
}
const render = (events: StreamEvent[], question='请用环形图展示各组记录数的占比') =>
  renderToStaticMarkup(<BusinessResults runId="fixture-run" events={events} status="succeeded" question={question}/>);
const ring = 'aria-label="分组记录数环形图"';

describe('composition of source-bound grouped record counts',()=>{
  it('uses record counts across dimension units and exposes identical values and percentages without a misleading full total',()=>{
    const {start,end}=fixture();
    const out=render([start,end]);
    expect(out).toContain(ring);
    expect(out).toContain('箱，2 条，占 25%');
    expect(out).toContain('件，6 条，占 75%');
    expect(out).toContain('第 1 页返回记录');
    expect(out).toContain('未核实全部分组');
    expect(out).toContain('aria-label="分组记录数和占比"');
    expect(out).toContain('tabindex="0"');
  });
  it('retains zero and unclassified groups, and handles one positive group',()=>{
    const {start,end}=fixture([{Unit_Name:null,entries:0},{Unit_Name:'组',entries:1}]);
    const out=render([start,end]);
    expect(out).toContain('未分类（空值）');
    expect(out).toContain('组，1 条，占 100%');
    expect(out).toContain('>0%</td>');
    const single=fixture([{Unit_Name:'<全部>',entries:4}]);
    expect(render([single.start,single.end])).toContain('&lt;全部&gt;，4 条，占 100%');
  });
  it('uses full scope only with an explicit source-complete, untruncated first canonical result',()=>{
    const {start,end,card}=fixture();
    for(const [expected,patch] of [[true,{complete:true,total_rows:2}],[false,{complete:true,total_rows:5}],[false,{complete:true,total_rows:null}],[false,{complete:true,truncated:true}],[false,{}]] as const){
      const full={...end,data:{...end.data,matrix_receipt:undefined,source_ids:['fixture-source'],business_result:{...card,...patch}}};
      const out=render([start,full]);
      expect(out).toContain(ring);
      expect(out.includes('本次查询完整结果')).toBe(expected);
    }
  });
  it('refuses distinct counting, unit sums, percentages and duplicate, missing or contradictory evidence',()=>{
    const {start,end,args,receipt}=fixture();
    const altered=(patch:Record<string,unknown>)=>({...start,data:{...start.data,arguments:{...args,...patch}}});
    const withAggregate=(aggregate:string,field:string)=>altered({select:[{field:'Unit_Name'},{aggregate,field,alias:'entries'}]});
    const rejected=[
      [end],[start,start,end],[start,end,end],[start,end,{...end,id:3,type:'tool.discarded'}],
      [withAggregate('count_distinct','item'),end],[withAggregate('sum','quantity'),end],[withAggregate('avg','percent'),end],
      [altered({dataset:'different'}),end],[altered({group_by:['other']}),end],
      [start,{...end,data:{...end.data,matrix_receipt:{...receipt,returned_rows:1}}}],
    ];
    for(const events of rejected) expect(render(events)).not.toContain(ring);
    for(const values of [[0,0],[-1,3],[null,1],[1.5,1],[Number.MAX_SAFE_INTEGER,1]]) {
      const f=fixture(values.map((entries,i)=>({Unit_Name:String(i),entries})));
      expect(render([f.start,f.end])).not.toContain(ring);
    }
    for(const rows of [[...groups,groups[0]],Array.from({length:13},(_,i)=>({Unit_Name:String(i),entries:1}))]) {
      const f=fixture(rows);
      expect(render([f.start,f.end])).not.toContain(ring);
    }
  });
  it('preserves table-only instructions and routes explicit business share requests',()=>{
    const {start,end}=fixture();
    expect(render([start,end],'各组记录数的占比，只要表格，不要图')).not.toContain(ring);
    expect(render([start,end],'各组记录数的占比是多少？')).toContain(ring);
    expect(requestedDisplay('请给一张环形图及各组数字').chart).toBe('donut');
    expect(requestedDisplay('怎么画环形图？').chart).toBeUndefined();
  });
});
