import {describe, expect, it} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import BusinessResults from './BusinessResult';
import type {StreamEvent} from './types';

function pair(id: number, page: number, line: string, filters: unknown = [], sort: unknown = []) {
  const args = {dataset: 'fixture_aisles', filters, order_by: sort, page, rows: 1};
  const data = {tool_name:'private_fixture_query', tool_call_id:'call-' + id};
  const common = {run_id:'fixture-run', created_at:'2030-01-01T00:00:00Z'};
  const receipt = {classification:'valid_table', dataset:args.dataset, returned_rows:1, page, page_size:1,
    scope_verified:false, has_more:true, filtered:Array.isArray(filters) && filters.length>0};
  const result = {schema_version:'business-result/v1',title:'当前查询页',
    columns:[{key:'specimen',label:'specimen'},{key:'entry',label:'entry'}],
    rows:[{specimen:'SHARED',entry:line}], warnings:['仍有未返回页']};
  const start: StreamEvent = {...common,id,type:'tool.started',data:{...data,arguments:args}};
  const end: StreamEvent = {...common,id:id+1,type:'tool.completed',data:{...data,success:true,matrix_receipt:receipt,business_result:result}};
  return [start,end] as const;
}
const page = (events: readonly StreamEvent[]) => renderToStaticMarkup(
  <BusinessResults runId="fixture-run" status="succeeded" events={[...events]} question="显示表格"/>);
const conditions = (value: string) => [{field:'sample_band',op:'eq',value}];
const sort = (direction: string) => [{field:'fixture_rank',direction}];

describe('Huawi matrix page receipts', () => {
  it('keeps different business rows that share a displayed code on separate numbered pages', () => {
    const html = page([...pair(2,1,'ROW-A'),...pair(6,2,'ROW-B')]);
    expect(html.match(/<table>/g)).toHaveLength(2);
    expect(html.match(/>SHARED<\/td>/g)).toHaveLength(2);
    for (const marker of ['ROW-A','ROW-B','第 1 页 · 每页 1 行','第 2 页 · 每页 1 行','仍有未返回页']) expect(html).toContain(marker);
    expect(html).not.toContain('请求参数有变化');
  });

  it('distinguishes a new first page on sort and filter changes without displaying argument values', () => {
    const html = page([...pair(1,2,'OLD',conditions('PRIVATE-A'),sort('asc')),
      ...pair(3,1,'SORT',conditions('PRIVATE-A'),sort('desc')),
      ...pair(5,1,'FILTER',conditions('PRIVATE-B'),sort('desc')),
      ...pair(7,1,'BOTH',conditions('PRIVATE-A'),sort('asc'))]);
    for (const label of ['排序','筛选','筛选和排序']) expect(html).toContain(label+'请求参数有变化');
    expect(html).not.toContain('PRIVATE-');
    expect(html).not.toContain('数据源标记为完整');
  });

  it('does not interpret property order changes or an unknown parameter shape', () => {
    const initial = conditions('Z');
    const reordered = [{value:'Z',op:'eq',field:'sample_band'}];
    const html = page([...pair(1,1,'A',initial),...pair(3,2,'B',reordered),
      ...pair(5,1,'C',[{op:'in',value:['X']}])]);
    expect(html).not.toContain('请求参数有变化');
  });

  it('recognizes an omitted empty filter only with a matching receipt and binds comparisons to the same object', () => {
    const [s, e] = pair(1,1,'OLD');
    const noFilters = {...(s.data.arguments as Record<string,unknown>)};
    delete noFilters.filters;
    const start = {...s,data:{...s.data,arguments:noFilters}};
    const next = pair(3,1,'NEW',conditions('X'));
    expect(page([start,e,...next])).toContain('筛选请求参数有变化');
    const r = e.data.matrix_receipt as Record<string,unknown>;
    const contradictory = {...e,data:{...e.data,matrix_receipt:{...r,filtered:true}}};
    expect(page([s,contradictory,...next])).not.toContain('请求参数有变化');
    const other = {...e,data:{...e.data,matrix_receipt:{...r,dataset:'fixture_archive'}}};
    const otherStart = {...s,data:{...s.data,arguments:{...noFilters,dataset:'fixture_archive'}}};
    expect(page([otherStart,other,...next])).not.toContain('请求参数有变化');
  });

  it('retains page one when page two is denied and rejects cards from other runs', () => {
    const [s,e] = pair(3,2,'DENIED');
    const [,foreign] = pair(7,2,'OTHER');
    const html = page([...pair(1,1,'FIRST'), s, {...e,data:{...e.data,success:false}},
      {...foreign,run_id:'other-run'}]);
    expect(html.match(/<table>/g)).toHaveLength(1);
    expect(html).toContain('第 1 页');
    for (const text of ['第 2 页','DENIED','OTHER','数据源标记为完整']) expect(html).not.toContain(text);
  });

  it('uses historical page metadata alone without attributing missing, ambiguous, late, or foreign starts', () => {
    const first = pair(2,1,'A',conditions('X'));
    const [s,e] = pair(6,1,'B',conditions('Y'));
    const q = s.data.arguments as Record<string,unknown>;
    const variants: StreamEvent[][] = [
      [e],[s,s,e],[{...s,id:e.id+1},e],[{...s,run_id:'other'},e],
      [{...s,data:{...s.data,tool_name:'other'}},e],
      [{...s,data:{...s.data,arguments:{...q,dataset:'other'}}},e],
      [{...s,data:{...s.data,arguments:{...q,page:9}}},e],
      [{...s,data:{...s.data,arguments:{...q,rows:9}}},e],
    ];
    for (const events of variants) {
      const html = page([...first,...events]);
      expect(html.match(/第 1 页 · 每页 1 行/g)).toHaveLength(2);
      expect(html).not.toContain('请求参数有变化');
    }
  });

  it('keeps ordinary cards and malformed or missing receipt metadata on the previous display', () => {
    const [s,e] = pair(2,1,'PLAIN');
    const r = e.data.matrix_receipt as Record<string,unknown>;
    for (const metadata of [undefined,null,{...r,page:0},{...r,page_size:0},{...r,page_size:2000},
                              {...r,returned_rows:2},{...r,scope_verified:true},{...r,has_more:'yes'}]) {
      const html=page([s,{...e,data:{...e.data,matrix_receipt:metadata}}]);
      expect(html).toContain('PLAIN');
      expect(html).toContain('当前结果版本');
      expect(html).not.toContain('每页');
    }
  });
});
