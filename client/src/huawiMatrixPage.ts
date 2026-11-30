import type {StreamEvent} from './types';

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);
const positiveInteger = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value > 0;

// Compare only the flat parameter lists recorded by the host. Never display the
// values or infer execution, authorization, a stable snapshot or equivalent rows.
function parameterList(value: unknown): string | undefined {
  if (!Array.isArray(value)) return undefined;
  const entries = [];
  for (const item of value) {
    if (!record(item) || Object.values(item).some(v =>
      v !== null && !['string','number','boolean'].includes(typeof v))) return undefined;
    entries.push(Object.keys(item).sort().map(key => [key, item[key]]));
  }
  return JSON.stringify(entries);
}

type QueryParameters = {tool: string; dataset: string; filters?: string; sort?: string};

function parameters(start: StreamEvent | null | undefined, end: StreamEvent, receipt: Record<string, unknown>): QueryParameters | undefined {
  const args = start?.data.arguments;
  if (!start || start.id >= end.id || typeof start.data.tool_name !== 'string' ||
      start.data.tool_name !== end.data.tool_name || !record(args) ||
      typeof args.dataset !== 'string' || args.dataset !== receipt.dataset ||
      (args.page !== undefined && args.page !== receipt.page) ||
      (args.rows !== undefined && args.rows !== receipt.page_size)) return undefined;
  const filters = args.filters === undefined && receipt.filtered === false ? [] : args.filters;
  if (typeof receipt.filtered === 'boolean' && Array.isArray(filters) && receipt.filtered !== (filters.length > 0)) return undefined;
  return {tool: start.data.tool_name, dataset: args.dataset,
    filters: parameterList(filters), sort: parameterList(args.order_by)};
}

export function matrixPageLabels(events: StreamEvent[], runId: string, cards: {event: StreamEvent; result: {rows: unknown[]}}[]) {
  const labels = new Map<number, string>();
  if (!cards.length) return labels;
  const starts = new Map<string, StreamEvent | null>();
  for (const e of events) {
    const id = e.data.tool_call_id;
    if (e.run_id === runId && e.type === 'tool.started' && typeof id === 'string' && id) {
      starts.set(id, starts.has(id) ? null : e);
    }
  }
  let previous: QueryParameters | undefined;
  let previousId = 0;
  for (const {event, result} of cards) {
    const receipt = event.data.matrix_receipt;
    if (event.run_id !== runId || event.type !== 'tool.completed' || event.data.success !== true ||
        !record(receipt) || receipt.scope_verified !== false || typeof receipt.dataset !== 'string' || !receipt.dataset ||
        typeof receipt.has_more !== 'boolean' ||
        receipt.returned_rows !== result.rows.length || !positiveInteger(receipt.page) ||
        !positiveInteger(receipt.page_size) || receipt.page_size > 1000 || result.rows.length > receipt.page_size) {
      previous = undefined;
      continue;
    }
    const id = event.data.tool_call_id;
    const current = typeof id === 'string' ? parameters(starts.get(id), event, receipt) : undefined;
    let label = `第 ${receipt.page} 页 · 每页 ${receipt.page_size} 行`;
    if (current && previous && previousId < event.id && previous.tool === current.tool && previous.dataset === current.dataset) {
      const changed = [];
      if (previous.filters !== undefined && current.filters !== undefined && previous.filters !== current.filters) changed.push('筛选');
      if (previous.sort !== undefined && current.sort !== undefined && previous.sort !== current.sort) changed.push('排序');
      if (changed.length) label += ` · 与上一张结果卡相比，${changed.join('和')}请求参数有变化`;
    }
    labels.set(event.id, label);
    previous = current;
    previousId = event.id;
  }
  return labels;
}
