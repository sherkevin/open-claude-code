import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import BusinessResults, { BusinessResultChart, parseBusinessResult } from './BusinessResult';
import { requestedDisplay, receiptGrouping } from './businessChartDisplay';
import { unitContext } from './businessChartUnits';
import type { StreamEvent } from './types';

const card = {
  schema_version: 'business-result/v1', title: '测试分组', synthetic: true,
  columns: [{key: 'quarter', label: '季度'}, {key: 'region', label: '区域'}, {key: 'stock', label: '库存量', unit: '件'}],
  rows: [{quarter: 1, region: '甲', stock: 0}, {quarter: 2, region: null, stock: 12}],
  warnings: ['仅本页分组'], complete: false,
};
function event(id: number, data: Record<string, unknown> = {}): StreamEvent {
  return {id, run_id: 'current', type: 'tool.completed', created_at: '2026-01-01', data: {
    success: true, business_result: card,
    matrix_receipt: {grouped: true, group_by: ['region', 'quarter']}, ...data,
  }};
}
function render(events: StreamEvent[], question: string) {
  return renderToStaticMarkup(<BusinessResults events={events} runId="current" status="succeeded" question={question}/>);
}

describe('requested result presentations', () => {
  it.each(['请生成库存看板', '请用看板展示各组数量', '分别做成看板', '请给我一个报表看板', '请把本次结果整理成看板', 'Show a dashboard'])('opens an explicitly requested board: %s', question => {
    expect(requestedDisplay(question).dashboard).toBe(true);
  });
  it.each(['库存有多少？', '不要看板，只要表格', '解释如何制作看板', '查询名称含“看板”的数据', '是否支持看板？', '先生成看板，改成表格', 'without a dashboard', '禁止生成看板', '不要改成看板', '哪些人生成看板', '如果可以生成看板', '查看系统中名为看板'])('keeps the list for %s', question => {
    expect(requestedDisplay(question).dashboard).toBe(false);
  });
  it.each([['请用柱状图展示库存', 'column'], ['生成条形图', 'bar'], ['绘制折线图', 'line'], ['无需图表', undefined]])('reads a chart request in %s', (question, style) => {
    expect(requestedDisplay(question!).chart).toBe(style);
  });
});

it('uses the normal event boundary and retains separate receipt units, warnings and evidence', () => {
  const events = [event(7), event(8, {business_result: {...card, title: '单值回执', columns: [{key: 'n', label: '已确认数'}], rows: [{n: 0}]}}),
    event(9, {success: false, business_result: {...card, title: '失败回执'}}),
    {...event(10, {business_result: {...card, title: '其他运行'}}), run_id: 'other'}];
  const html = render(events, '请生成报表看板');
  expect(html).toContain('aria-label="查询结果列表"');
  expect(html).toContain('title="区域：甲 · 季度：1"');
  expect(html).toContain('title="区域：未提供 · 季度：2"');
  expect(html).toContain('库存量（件）');
  expect(html).toContain('仅本页分组');
  expect(html).toContain('单值回执');
  expect(html.match(/class="business-result br-object-result"/g)).toHaveLength(2);
  expect(html).not.toMatch(/失败回执|其他运行/);
  expect(render(events, '查看数据')).not.toContain('class="br-private-dashboard"');
  expect(render(events, '请用柱状图展示库存')).toContain('class="br-columns"');
  expect(render([], '生成看板')).toBe('');
});

it('keeps legacy or incomplete composite group receipts readable without picking a guessed dimension', () => {
  for (const group_by of [undefined, ['region', 'wrong'], ['quarter', 'quarter'], [1], []]) {
    const html = render([event(1, {matrix_receipt: {grouped: true, group_by}})], '生成看板');
    expect(html).toContain('未提供完整分组列');
    expect(html).toContain('<table>');
    expect(html).not.toContain('class="br-bar-row"');
  }
  expect(receiptGrouping({grouped: false, group_by: []}, card.columns)).toBeUndefined();
});

it('does not compare mixed monetary units or give empty currency cells a default', () => {
  const data = {...card, columns: [...card.columns.map(c => c.key === 'stock' ? {...c, unit: undefined} : c), {key:'currency_code', label:'币种'}]};
  for (const currency of ['USD', null]) {
    const mixed = {...data, rows: [{...card.rows[0], currency_code:'CNY'}, {...card.rows[1], currency_code:currency}]};
    const html = render([event(1, {business_result: mixed})], '生成看板');
    expect(html).toContain('请按原表核对');
    expect(html).not.toContain('class="br-bar-row"');
    expect(html).toContain('<table>');
  }
  const stable = parseBusinessResult({...card, columns: [
    {key:'region', label:'区域'}, {key:'amount', label:'金额'}, {key:'currency_code', label:'币种'}
  ], rows:[{region:'甲', amount:0, currency_code:'CNY'}, {region:'乙', amount:12, currency_code:'CNY'}]})!;
  expect(unitContext(stable, stable.columns[1])).toEqual({comparable:true, labels:['币种：CNY']});
});

it('does not substitute a count when the requested declared metric has no usable value', () => {
  const data = {...card, columns: [...card.columns, {key:'cost', label:'成本金额', type:'number', unit:'元'}],
    rows: card.rows.map(row => ({...row, cost: null}))};
  const html = render([event(1, {business_result: data})], '请生成成本金额看板');
  expect(html).toContain('成本金额（元）');
  expect(html).toContain('不足 2 条');
  expect(html).not.toContain('class="br-bar-row"');
});

it('explains an ineligible date selection without claiming all points were drawn', () => {
  const html = renderToStaticMarkup(<BusinessResultChart result={parseBusinessResult(card)!} metric="stock" label="region" style="line"/>);
  expect(html).toContain('当前分组无法绘制日期折线图');
  expect(html).not.toContain('全部显示');
});

it.each(['请生成库存看板，不要图表', '请给我一个不含图表的看板'])('honors a chart-free board: %s', question => {
  const html = render([event(1)], question);
  expect(html).toContain('aria-label="查询结果列表"');
  expect(html).toContain('<table>');
  expect(html).not.toContain('class="br-bar-row"');
});

it('preserves an explicitly requested all-null metric in an untyped native card', () => {
  const data = {...card, columns: [...card.columns, {key:'cost', label:'cost'}],
    rows: card.rows.map(row => ({...row, cost: null}))};
  const html = render([event(1, {business_result:data})], '请生成cost看板');
  expect(html).toContain('可用数值 0 条');
  expect(html).not.toContain('class="br-bar-row"');
});

it('uses zero as a numeric group label without offering the dimension as a measure', () => {
  const data = {...card, rows: card.rows.map((row, i) => ({...row, quarter:i}))};
  const html = render([event(1, {business_result:data, matrix_receipt:{grouped:true, group_by:['quarter']}})], '生成看板');
  expect(html).toContain('title="0"');
  expect(html).toContain('title="1"');
  expect(html).not.toContain('<option value="quarter"');
});

it('keeps unbound numeric dimensions and duplicate labels in the canonical table', () => {
  const data = {...card, rows: [{region:'甲', quarter:0, stock:7}, {region:'甲', quarter:1, stock:12}]};
  for (const question of ['请生成看板', '请生成季度看板']) {
    const html = render([event(1, {business_result:data, matrix_receipt:undefined})], question);
    expect(html).toContain('<table>');
    expect(html).not.toContain('class="br-bar-row"');
  }
  const distinct = {...data, rows:[data.rows[0], {...data.rows[1], region:'乙'}]};
  expect(render([event(1, {business_result:distinct, matrix_receipt:undefined})], '请生成看板')).toContain('<table>');
});

it.each(['库存量', 'stock'])('keeps a mixed-type metric named by label or wire key (%s) in the table', field => {
  const data = {...card, columns:[...card.columns, {key:'n', label:'记录数'}],
    rows:[{region:'甲', quarter:1, stock:6, n:7}, {region:'乙', quarter:2, stock:'待核', n:12}]};
  const html = render([event(1, {business_result:data})], '请生成'+field+'看板');
  expect(html).toContain('<table>');
  expect(html).toContain('待核');
  expect(html).not.toContain('class="br-bar-row"');
});

describe('ordinary result card starting view', () => {
  it.each([
    ['不要看板，只要表格', '表格'],
    ['请用表格展示结果，不要看板', '表格'],
    ['不要看板，请用表格展示结果', '表格'],
    ['请显示原表', '表格'],
    ['麻烦把本次结果以表格的形式呈现', '表格'],
    ['请按列表方式列出明细', '表格'],
    ['请将结果整理成表格', '表格'],
    ['请使用表格展示本次查询结果，不要看板', '表格'],
    ['先解释“不要看板”，请用表格展示结果', '表格'],
    ['“请用表格展示结果，不要看板”', '摘要'],
    ["'请用表格展示结果，不要看板'", '摘要'],
    ['如何用表格展示结果？', '摘要'],
    ['请解释用表格展示结果的做法', '摘要'],
    ['用表格展示结果是什么意思？', '摘要'],
    ['请用表格解释结果', '摘要'],
    ['查询名为『请用表格展示结果』的字段', '摘要'],
    ['请不要用表格展示结果，不要看板', '摘要'],
    ['不用表格，不要看板', '摘要'],
    ['请用表格展示结果，别用表格', '摘要'],
  ])('%s selects %s and renders the corresponding content', (question, tab) => {
    const html = render([event(1)], question);
    expect(html.match(/<button[^>]*aria-pressed="true"[^>]*><svg[^>]*>.*?<\/svg>([^<]+)<\/button>/)?.[1]).toBe(tab);
    expect(html.includes('<table>')).toBe(tab === '表格');
    expect(html).not.toContain('class="br-private-dashboard"');
  });

  it('honors a later explicit board or chart after a table request', () => {
    expect(render([event(1)], '请用表格展示结果，改用看板')).toContain('class="br-bar-row"');
    expect(requestedDisplay('改成表格，改用折线图').table).toBeUndefined();
  });
});


it('renders the native stock SUM card without comparing unlike unit quantities', () => {
  const data = {...card, columns:[
    {key:'measure_unit',label:'计量单位',type:'string'},
    {key:'qty',label:'库存现有量（SUM）',type:'number'}
  ], rows:[{measure_unit:'fixture_unit_a',qty:0},{measure_unit:'fixture_unit_b',qty:12.345678}],
  complete:null, warnings:['不同单位不可比较或求和']};
  const html=render([event(1,{business_result:data,matrix_receipt:{
    grouped:true,group_by:['measure_unit'],group_fields:['Unit_Name'],stock_unit_sum:true
  }})], '请用柱状图展示库存现有量');
  expect(html).toContain('<table>');
  expect(html).toContain('12.345678');
  expect(html).toContain('不同单位不可比较或求和');
  expect(html).not.toMatch(/class="br-bar-row"|class="br-columns"/);
  const parsed=parseBusinessResult(data)!;
  expect(unitContext(parsed,parsed.columns[1]).comparable).toBe(false);
});
