import type { BusinessResult } from './BusinessResult';
import type { StreamEvent } from './types';

type ResultEvent = { event: StreamEvent; result: BusinessResult };
export type RequestEvidence = {
  dataset: string;
  operations: string[];
  page: number;
  pageSize: number;
  filtered?: boolean;
};

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);
const name = (value: unknown): value is string =>
  typeof value === 'string' && /^[A-Za-z][A-Za-z0-9_.-]{0,99}$/.test(value);
const pageNumber = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 1;
const queryTool = (value: unknown): value is string =>
  typeof value === 'string' && /^mcp__c[0-9a-f]{32}__query$/.test(value);

function operation(select: Record<string, unknown>) {
  if (select.aggregate === 'count') {
    if (select.field === '*') return '记录数（COUNT）';
    if (name(select.field)) return '字段非空计数（COUNT）';
  }
  if (select.aggregate === 'count_distinct' && name(select.field)) return '去重计数（COUNT DISTINCT）';
}

function matchedColumns(items: Record<string, unknown>[], result: BusinessResult) {
  return items.length === result.columns.length &&
    items.every((item, index) => (item.alias ?? item.field) === result.columns[index].key);
}

function countDetails(receipt: Record<string, unknown>, result: BusinessResult, args?: Record<string, unknown>) {
  const counts = receipt.counts;
  if (receipt.receipt_kind !== 'tool_reported_count_cells' || receipt.returned_aggregate_rows !== 1 || !Array.isArray(counts) ||
      !counts.length || !counts.every(record) || !matchedColumns(counts, result) || result.rows.length !== 1) return;
  const operations = counts.map(operation);
  if (!operations.every(op => op !== undefined) || counts.some((item, index) =>
    typeof item.value !== 'number' || !Number.isSafeInteger(item.value) || item.value < 0 ||
    item.value !== result.rows[0][result.columns[index].key])) return;
  const select = args?.select;
  const matchesCount = Array.isArray(select) && select.length === counts.length && counts.every(item =>
    select.some(entry => record(entry) && entry.field === item.field &&
      entry.aggregate === item.aggregate && entry.alias === item.alias));
  const filters = args?.filters;
  const requestFilterCount = !matchesCount ? undefined : filters === undefined ? 0
    : Array.isArray(filters) ? filters.length : undefined;
  const receiptFilterCount = pageNumber(receipt.requested_filter_count) && receipt.applied_filters_status === 'not_reported'
    ? receipt.requested_filter_count : undefined;
  const disagree = requestFilterCount !== undefined && receiptFilterCount !== undefined &&
    requestFilterCount !== receiptFilterCount;
  const filterCount = disagree ? undefined : receiptFilterCount ?? requestFilterCount;
  return { operations, filtered: filterCount === undefined ? undefined : filterCount > 0, page: 1 };
}

function matrixDetails(receipt: Record<string, unknown>, result: BusinessResult, args?: Record<string, unknown>) {
  if (receipt.select_column_binding !== 'exact_selected_field_or_alias' || !pageNumber(receipt.page) ||
      receipt.returned_rows !== result.rows.length) return;
  const selects = args?.select;
  const requestedColumnsMatch = Array.isArray(selects) && selects.every(record) && matchedColumns(selects, result);
  const operations = receipt.stock_unit_sum === true ? ['按计量单位分别求和（SUM）'] : requestedColumnsMatch
    ? selects.flatMap(item => {
      const label = operation(item);
      return label ? [receipt.grouped === true ? '按组' + label : label] : [];
    }) : [];
  return { operations, filtered: typeof receipt.filtered === 'boolean' ? receipt.filtered : undefined, page: receipt.page };
}

export function queryEvidenceByEvent(events: StreamEvent[], runId: string, cards: ResultEvent[]) {
  const evidence = new Map<number, RequestEvidence>();
  const calls = new Map<string, StreamEvent[]>();
  for (const event of events) {
    const callId = event.data.tool_call_id;
    if (event.run_id !== runId || typeof callId !== 'string' || !callId ||
        !['tool.started', 'tool.completed', 'tool.discarded'].includes(event.type)) continue;
    const existing = calls.get(callId);
    if (existing) existing.push(event);
    else calls.set(callId, [event]);
  }
  for (const { event, result } of cards) {
    const { tool_name: tool, tool_call_id: callId, matrix_receipt: matrix, count_receipt: count } = event.data;
    if (event.run_id !== runId || event.type !== 'tool.completed' || event.data.success !== true ||
        event.data.subagent_child_id || !queryTool(tool) || typeof callId !== 'string' || !callId) continue;
    const call = calls.get(callId) ?? [];
    if (call.some(item => item.type === 'tool.discarded') || call.filter(item => item.type === 'tool.completed').length !== 1) continue;
    const receipt = matrix ?? count;
    if ((matrix != null && count != null) || !record(receipt) || receipt.scope_verified !== false ||
        !name(receipt.dataset) || !pageNumber(receipt.page_size) || receipt.page_size > 1000) continue;
    const starts = call.filter(item => item.type === 'tool.started');
    const start = starts.length === 1 ? starts[0] : undefined;
    const args = start?.data.arguments;
    const matchingArgs = start && start.id < event.id && start.data.tool_name === tool &&
      !start.data.subagent_child_id && record(args) && args.dataset === receipt.dataset &&
      (args.page ?? 1) === (matrix == null ? 1 : receipt.page) &&
      (args.rows === undefined || args.rows === receipt.page_size) ? args : undefined;
    const fields = matrix == null ? countDetails(receipt, result, matchingArgs) : matrixDetails(receipt, result, matchingArgs);
    if (fields) evidence.set(event.id, { ...fields, dataset: receipt.dataset, pageSize: receipt.page_size });
  }
  return evidence;
}

export function queryEvidenceFields(evidence: RequestEvidence): [string, string][] {
  return [
    ['查询对象', evidence.dataset],
    ['聚合方式', evidence.operations.length ? [...new Set(evidence.operations)].join('、') : '未提供'],
    ['回执分页', `第 ${evidence.page} 页，每页 ${evidence.pageSize} 行`],
    ['请求筛选', evidence.filtered === undefined ? '未提供' : evidence.filtered ? '已提交筛选' : '未提交筛选'],
    ['ERP 生效范围', '未核实'],
  ];
}
