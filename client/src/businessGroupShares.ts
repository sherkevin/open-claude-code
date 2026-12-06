import type {BusinessResult} from './BusinessResult';
import type {StreamEvent} from './types';

type Slice = {label: string; value: number};
export type GroupCounts = {slices: Slice[]; total: number; complete: boolean; page?: number; noFurtherPages?: boolean};

const record = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v);
const field = (v: unknown): v is string => typeof v === 'string' && /^[A-Za-z_][A-Za-z0-9_]{0,99}$/.test(v);
const positive = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n > 0;
const equalKeys = (left: unknown, right: string[]) => Array.isArray(left) && left.length === right.length && left.every((x,i) => x === right[i]);

// COUNT(*) counts mutually exclusive rows in each complete GROUP BY tuple. A DISTINCT
// count, ratio, per-row quantity or SUM in mixed units has no such denominator.
function countColumns(args: Record<string, unknown>, card: BusinessResult) {
  const groups = args.group_by;
  if (!Array.isArray(groups) || !groups.length || !groups.every(field) || new Set(groups).size !== groups.length
      || !Array.isArray(args.select) || args.select.length !== groups.length + 1) return;
  const dimensions = new Map<string,string>();
  let metric: string | undefined;
  for (const item of args.select) {
    if (!record(item)) return;
    if (item.aggregate === 'count' && item.field === '*' && field(item.alias) && !metric
        && Object.keys(item).every(k => ['field','alias','aggregate'].includes(k))) metric = item.alias;
    else if (field(item.field) && groups.includes(item.field) && !dimensions.has(item.field)
        && Object.keys(item).every(k => ['field','alias'].includes(k)) && (item.alias === undefined || field(item.alias))) {
      dimensions.set(item.field, item.alias ?? item.field);
    } else return;
  }
  const keys = groups.map(g => dimensions.get(g));
  if (!metric || !keys.every(field) || new Set([...keys,metric]).size !== keys.length + 1
      || card.columns.length !== keys.length + 1 || ![...keys,metric].every(k => card.columns.some(c => c.key === k))) return;
  return {fieldNames: groups as string[], keys, metric};
}

type CountView = 'share' | 'categories';

function verifiedGroups(start: StreamEvent, end: StreamEvent, result: BusinessResult, view: CountView): GroupCounts | undefined {
  if (start.id >= end.id || start.data.tool_name !== end.data.tool_name || !/^mcp__c[0-9a-f]{32}__query$/.test(String(end.data.tool_name))
      || result.synthetic === true || !result.rows.length || result.rows.length > (view === 'share' ? 12 : 40)) return;
  const args = start.data.arguments;
  if (!record(args) || typeof args.dataset !== 'string' || !/^[A-Za-z][A-Za-z0-9_.-]{0,99}$/.test(args.dataset)) return;
  const selected = countColumns(args,result);
  if (!selected) return;
  const {keys,fieldNames,metric} = selected;
  if (view === 'categories') {
    if (keys.length !== 1) return;
    const dimension = result.columns.find(column => column.key === keys[0]);
    const temporal = /(?:^|[_.])(?:day|date|time|month|quarter|year|week)(?:$|[_.])|日期|季度|月份|年度/i;
    if ([fieldNames[0],dimension?.label ?? '',dimension?.type ?? ''].some(s => temporal.test(s))
        || result.rows.some(row => typeof row[keys[0]] === 'string' && /^\d{4}[-/年](?:\d{1,2}|Q[1-4])(?:$|[-/年月日T ])/.test(String(row[keys[0]])))) return;
  }
  const receipt = end.data.matrix_receipt;
  let complete = false;
  let page: number | undefined;
  let noFurtherPages=false;
  if (receipt !== undefined) {
    if (!record(receipt) || receipt.grouped !== true || receipt.dataset !== args.dataset || receipt.returned_rows !== result.rows.length
        || receipt.select_column_binding !== 'exact_selected_field_or_alias' || !equalKeys(receipt.group_by,keys)
        || (receipt.group_fields !== undefined && !equalKeys(receipt.group_fields,fieldNames))
        || !positive(receipt.page) || !positive(receipt.page_size) || result.rows.length > receipt.page_size
        || (args.page ?? 1) !== receipt.page || (args.rows !== undefined && args.rows !== receipt.page_size)
        || typeof receipt.has_more !== 'boolean') return;
    page = receipt.page;
    noFurtherPages=page===1&&receipt.has_more===false;
    // No further returned page is not a proof of global scope/completeness.
  } else {
    // Canonical business-result cards can carry the source's explicit coverage,
    // independently of the number of rows the tool chose to return.
    if (!result.source_ids?.length || (args.page !== undefined && !positive(args.page))) return;
    page = positive(args.page) ? args.page : undefined;
    complete = result.complete === true && !result.truncated && (page === undefined || page === 1)
      && result.total_rows === result.rows.length;
  }
  let total = 0;
  const seen = new Set<string>();
  const labels = new Set<string>();
  const slices: Slice[] = [];
  for (const row of result.rows) {
    const value = row[metric];
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) return;
    const group = keys.map(k => row[k]);
    if (group.some(value => value === undefined)) return;
    const identity = JSON.stringify(group);
    const label = group.map(v => v === null ? '未分类（空值）' : v === '' ? '（空文本）'
      : v === true ? '是' : v === false ? '否' : String(v)).join(' / ');
    if (seen.has(identity) || labels.has(label)) return;
    seen.add(identity);
    labels.add(label);
    total += value;
    slices.push({label,value});
  }
  if (!Number.isSafeInteger(total) || (view === 'share' && total === 0)) return;
  return {slices,total,complete,page,...(noFurtherPages?{noFurtherPages:true}:{})};
}

export function groupCountResults(events: StreamEvent[], runId: string, cards: {event: StreamEvent; result: BusinessResult}[], view: CountView) {
  const starts = new Map<string,StreamEvent | null>();
  const ends = new Map<string,number>();
  const discarded = new Set<string>();
  for (const e of events) {
    const id = e.data.tool_call_id;
    if (e.run_id !== runId || typeof id !== 'string' || !id) continue;
    if (e.type === 'tool.started') starts.set(id,starts.has(id) ? null : e);
    if (e.type === 'tool.completed') ends.set(id,(ends.get(id) ?? 0)+1);
    if (e.type === 'tool.discarded') discarded.add(id);
  }
  const result = new Map<number,GroupCounts>();
  for (const card of cards) {
    const e = card.event;
    const id = e.data.tool_call_id;
    if (typeof id !== 'string') continue;
    const start = starts.get(id);
    if (!start || e.run_id !== runId || e.type !== 'tool.completed' || e.data.success !== true
        || e.data.subagent_child_id || start.data.subagent_child_id || discarded.has(id) || ends.get(id) !== 1) continue;
    const data = verifiedGroups(start,e,card.result,view);
    if (data) result.set(e.id,data);
  }
  return result;
}
