import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import BusinessResults from './BusinessResult';
import type { StreamEvent } from './types';

const queryTool = 'mcp__c' + '1'.repeat(32) + '__query';
const runId = 'fixture-run';
const startTime = '2026-12-03T00:00:00Z';

function countFixture() {
  const common = { run_id: runId, created_at: startTime };
  const routing = { tool_name: queryTool, tool_call_id: 'fixture-count' };
  const counts = [
    { field: '*', aggregate: 'count', alias: 'row_count', value: 0 },
    { field: 'ref_code', aggregate: 'count_distinct', alias: 'distinct_count', value: 0 },
  ];
  const start: StreamEvent = { ...common, id: 1, type: 'tool.started', data: { ...routing,
    arguments: { dataset: 'test_sales', rows: 20, select: counts.map(({field, aggregate, alias}) => ({field, aggregate, alias})),
      filters: [{ field: 'internal_owner', op: 'equal', value: 'private-fixture-value' }] } } };
  const end: StreamEvent = { ...common, id: 2, type: 'tool.completed', data: { ...routing, success: true,
    count_receipt: { receipt_kind: 'tool_reported_count_cells', scope_verified: false, dataset: 'test_sales', returned_aggregate_rows: 1,
      page_size: 20, requested_filter_count: 1, applied_filters_status: 'not_reported', counts },
    business_result: { schema_version: 'business-result/v1', title: '计数',
      columns: counts.map(({alias}) => ({ key: alias, label: alias })), rows: [{ row_count: 0, distinct_count: 0 }] },
  } };
  return { start, end };
}

function matrixFixture() {
  const common = { run_id: runId, created_at: startTime };
  const routing = { tool_name: queryTool, tool_call_id: 'fixture-matrix' };
  const start: StreamEvent = { ...common, id: 4, type: 'tool.started', data: { ...routing,
    arguments: { dataset: 'test_devices', page: 2, rows: 20, group_by: ['status'],
      select: [{ field: 'status' }, { field: '*', aggregate: 'count', alias: 'row_count' }] } } };
  const end: StreamEvent = { ...common, id: 5, type: 'tool.completed', data: { ...routing, success: true,
    matrix_receipt: { scope_verified: false, dataset: 'test_devices', page: 2, page_size: 20, filtered: false,
      has_more: false, grouped: true, returned_rows: 0, select_column_binding: 'exact_selected_field_or_alias' },
    business_result: { schema_version: 'business-result/v1', title: '空页',
      columns: [{ key: 'status', label: '状态' }, { key: 'row_count', label: '条数' }], rows: [] },
  } };
  return { start, end };
}

function render(events: StreamEvent[]) {
  return renderToStaticMarkup(<BusinessResults runId={runId} status="succeeded" events={events}/>);
}

describe('visible evidence uses the current card and its approved connector receipt', () => {
  it('shows a reported zero, COUNT and DISTINCT, and the existence of a filter without its value', () => {
    const { start, end } = countFixture();
    const html = render([start, end]);
    expect(html).toContain('查询对象</dt><dd>test_sales');
    expect(html).toContain('记录数（COUNT）、去重计数（COUNT DISTINCT）');
    expect(html).toContain('回执分页</dt><dd>第 1 页，每页 20 行');
    expect(html).toContain('请求筛选</dt><dd>已提交筛选');
    expect(html).toContain('ERP 生效范围</dt><dd>未核实');
    expect(html).toContain('结果总行数未提供');
    for (const privateText of ['private-fixture-value', 'internal_owner', queryTool]) {
      expect(html).not.toContain(privateText);
    }
  });

  it('provides page and group counting evidence for an empty second page without a business total', () => {
    const { start, end } = matrixFixture();
    const html = render([start, end]);
    expect(html).toContain('查询对象</dt><dd>test_devices');
    expect(html).toContain('聚合方式</dt><dd>按组记录数（COUNT）');
    expect(html).toContain('回执分页</dt><dd>第 2 页，每页 20 行');
    expect(html).toContain('请求筛选</dt><dd>未提交筛选');
    expect(html).toContain('结果总行数未提供');
  });

  it('keeps missing or duplicate starts from supplying unbound aggregation claims', () => {
    const { start, end } = matrixFixture();
    for (const events of [[end], [start, { ...start, id: 3 }, end]]) {
      const html = render(events);
      expect(html).toContain('查询对象</dt><dd>test_devices');
      expect(html).toContain('聚合方式</dt><dd>未提供');
    }
  });

  it('keeps a historical count with no saved filter evidence unknown', () => {
    const { start, end } = countFixture();
    const count = end.data.count_receipt as Record<string, unknown>;
    const old = { ...end, data: { ...end.data, count_receipt: { ...count,
      requested_filter_count: undefined, applied_filters_status: undefined } } };
    const partial = { ...start, data: { ...start.data, arguments: { dataset: 'test_sales' } } };
    expect(render([old])).toContain('请求筛选</dt><dd>未提供');
    expect(render([partial, old])).toContain('请求筛选</dt><dd>未提供');
    expect(render([start, old])).toContain('请求筛选</dt><dd>已提交筛选');
  });

  it('keeps conflicting filter counts unknown', () => {
    const { start, end } = countFixture();
    const args = start.data.arguments as Record<string, unknown>;
    const opposite = { ...start, data: { ...start.data, arguments: { ...args, filters: [] } } };
    expect(render([opposite, end])).toContain('请求筛选</dt><dd>未提供');
  });

  it('ignores a discarded, mismatched, foreign or child receipt', () => {
    const { start, end } = countFixture();
    const oldReceipt = end.data.count_receipt as Record<string, unknown>;
    const withoutEvidence: StreamEvent[][] = [
      [start, { ...start, id: 3, type: 'tool.discarded' }, end],
      [start, { ...end, data: { ...end.data, tool_name: 'other_query' } }],
      [start, { ...end, data: { ...end.data, count_receipt: { ...oldReceipt, scope_verified: true } } }],
      [start, { ...end, data: { ...end.data, subagent_child_id: 'actual-child' } }],
      [start, { ...end, run_id: 'other-run' }],
      [start, { ...end, data: { ...end.data, count_receipt: { ...oldReceipt, dataset: 'private fixture value' } } }],
    ];
    for (const events of withoutEvidence) {
      expect(render(events)).not.toContain('ERP 生效范围</dt>');
    }
  });
});
