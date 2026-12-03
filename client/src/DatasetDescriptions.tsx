import type { RunStatus, StreamEvent } from './types';

const fieldTypes = new Set([
  'string', 'text', 'integer', 'int', 'long', 'bigint', 'number', 'decimal',
  'float', 'double', 'boolean', 'bool', 'date', 'datetime', 'time',
]);
const filterOperators = new Set([
  'eq', 'ne', 'in', 'not_in', 'gt', 'gte', 'lt', 'lte', 'is_null', 'not_null',
  'contains', 'between', 'starts_with', 'ends_with',
]);
const aggregations = new Set(['count', 'count_distinct', 'sum', 'avg', 'min', 'max']);
const reservedFields = new Set(['__proto__', 'constructor', 'prototype']);

type DescriptionField = {
  name: string;
  type?: string;
  select?: boolean;
  group?: boolean;
  sort?: boolean;
  filter?: string[];
  aggregate?: string[];
};

type Description = {
  eventId: number;
  dataset: string;
  queryAvailable: boolean;
  fieldCount: number;
  fields: DescriptionField[];
};

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);
const bool = (value: unknown) => typeof value === 'boolean' ? value : undefined;

// An unsupported member makes the whole vocabulary value unknown. An empty
// allowed list is explicit and stays distinct from missing or malformed data.
function operationList(value: unknown, allowed: Set<string>): string[] | undefined {
  if (!Array.isArray(value) || value.length > allowed.size ||
      !value.every((item): item is string => typeof item === 'string' && allowed.has(item))) return;
  return [...new Set(value)];
}

function readDescription(receipt: Record<string, unknown>, eventId: number): Description | undefined {
  const { dataset, field_count: fieldCount, fields } = receipt;
  if (receipt.schema_version !== 1 || typeof dataset !== 'string' || !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(dataset) ||
      typeof receipt.query_available !== 'boolean' || !Array.isArray(fields) ||
      fields.length > 64 || typeof fieldCount !== 'number' || !Number.isSafeInteger(fieldCount) ||
      fieldCount < fields.length) return;

  const projected: DescriptionField[] = [];
  const names = new Set<string>();
  for (const item of fields) {
    if (!record(item) || typeof item.name !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(item.name) ||
        reservedFields.has(item.name) || names.has(item.name)) return;
    names.add(item.name);
    projected.push({
      name: item.name,
      type: typeof item.type === 'string' && fieldTypes.has(item.type) ? item.type : undefined,
      select: bool(item.select),
      group: bool(item.group),
      sort: bool(item.sort),
      filter: operationList(item.filter, filterOperators),
      aggregate: operationList(item.aggregate, aggregations),
    });
  }
  return { eventId, dataset, queryAvailable: receipt.query_available, fieldCount, fields: projected };
}

export function datasetDescriptionsFromEvents(events: StreamEvent[], runId: string, status: RunStatus): Description[] {
  if (['cancelling', 'cancelled', 'interrupted'].includes(status)) return [];
  const ownEvents = events.filter(event => event.run_id === runId);
  const terminals = ownEvents.filter(event => event.type === 'run.completed');
  const terminal = terminals[0];
  if (terminals.length > 1 || (terminal && !['succeeded', 'failed'].includes(String(terminal.data.status)))) return [];
  if (terminal && (status === 'succeeded' || status === 'failed') && terminal.data.status !== status) return [];

  const calls = new Map<string, StreamEvent[]>();
  for (const event of ownEvents) {
    if (!['tool.started', 'tool.dispatched', 'tool.completed', 'tool.discarded'].includes(event.type)) continue;
    const id = event.data.tool_call_id;
    if (typeof id !== 'string' || !id) continue;
    const call = calls.get(id) ?? [];
    call.push(event);
    calls.set(id, call);
  }

  const descriptions: Description[] = [];
  for (const call of calls.values()) {
    if (call.length !== 3) continue;
    const [start, dispatch, completed] = [...call].sort((left, right) => left.id - right.id);
    const { tool_name: tool, dataset_description_receipt: receipt } = completed.data;
    if (start.type !== 'tool.started' || dispatch.type !== 'tool.dispatched' || completed.type !== 'tool.completed' ||
        !(start.id < dispatch.id && dispatch.id < completed.id) || (terminal && completed.id >= terminal.id) ||
        completed.data.success !== true || typeof tool !== 'string' || !/^mcp__c[0-9a-f]{32}__describe$/.test(tool) ||
        call.some(event => event.data.tool_name !== tool || event.data.subagent_child_id) || !record(receipt)) continue;

    const args = start.data.arguments;
    if (!record(args) || Object.keys(args).length !== 1 || args.code !== receipt.dataset) continue;
    const description = readDescription(receipt, completed.id);
    if (description) descriptions.push(description);
  }
  return descriptions.sort((left, right) => left.eventId - right.eventId);
}

const availability = (value?: boolean) => value === undefined ? '未提供' : value ? '是' : '否';
const operations = (items?: string[]) => items === undefined ? '未提供' : items.length ? items.join('、') : '无';

export function DatasetDescription({ description }: { description: Description }) {
  return <section className="br-business-notice br-dataset-description" aria-label={'字段定义 · ' + description.dataset}>
    <strong>字段定义 · {description.dataset}</strong>
    <p>工具报告查询能力：{description.queryAvailable ? '可查询' : '不可查询'}。查询权限与 ERP 生效范围另行核实。</p>
    {description.fields.length < description.fieldCount && <p>已展示 {description.fields.length}/{description.fieldCount} 个字段</p>}
    {description.fields.length ? <div className="br-table-scroll" tabIndex={0} aria-label="字段定义表格，可横向滚动">
      <table>
        <thead><tr>
          <th scope="col">字段名</th><th scope="col">类型</th><th scope="col">可选择</th>
          <th scope="col">可分组</th><th scope="col">可排序</th><th scope="col">筛选操作</th><th scope="col">聚合方式</th>
        </tr></thead>
        <tbody>{description.fields.map(field => <tr key={field.name}>
          <th scope="row">{field.name}</th><td>{field.type ?? '未提供'}</td><td>{availability(field.select)}</td>
          <td>{availability(field.group)}</td><td>{availability(field.sort)}</td>
          <td>{operations(field.filter)}</td><td>{operations(field.aggregate)}</td>
        </tr>)}</tbody>
      </table>
    </div> : <p>工具未列出字段。</p>}
    <small>工具事件 {description.eventId}</small>
  </section>;
}
