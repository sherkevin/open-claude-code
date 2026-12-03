import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import BusinessResults from './BusinessResult';
import { datasetDescriptionsFromEvents } from './DatasetDescriptions';
import { parseHistoricalResult } from './HistoricalBusinessResults';
import type { RunStatus, StreamEvent } from './types';

const runId = 'run-describe';
const target = { runId, conversationId: 'fixture-conversation', messageId: 'fixture-answer' };
const toolName = 'mcp__c' + '1'.repeat(32) + '__describe';
const dataset = 'fixture_purchase_order';

function fixture() {
  const base = { run_id: runId, created_at: '2026-12-03T00:00:00Z' };
  const link = { tool_name: toolName, tool_call_id: 'fixture-call' };
  const start: StreamEvent = { ...base, id: 1, type: 'tool.started', data: { ...link, arguments: { code: dataset } } };
  const dispatch: StreamEvent = { ...base, id: 2, type: 'tool.dispatched', data: { ...link } };
  const end: StreamEvent = { ...base, id: 3, type: 'tool.completed', data: {
    ...link, success: true, dataset_description_receipt: {
      schema_version: 1, dataset, query_available: true, field_count: 3,
      fields: [
        { name: 'Subscribe_Date', type: 'date', select: true, group: false, sort: true,
          filter: ['eq', 'gte'], aggregate: [], label: 'SENSITIVE_LABEL_VALUE', examples: ['SENSITIVE_SAMPLE_VALUE'] },
        { name: 'Create_Time', type: 'SENSITIVE_TYPE_VALUE', select: false,
          filter: ['SENSITIVE_FILTER_VALUE'], aggregate: ['SENSITIVE_AGGREGATE_VALUE'] },
      ],
      uid: 'SENSITIVE_ACCOUNT_VALUE', error_message: 'SENSITIVE_ERROR_VALUE',
    },
  } };
  const terminal: StreamEvent = { ...base, id: 4, type: 'run.completed', data: { status: 'succeeded' } };
  return { start, dispatch, end, terminal };
}

function render(events: StreamEvent[], status: RunStatus = 'succeeded') {
  return renderToStaticMarkup(<BusinessResults runId={runId} status={status} events={events}/>);
}

describe('dataset description receipts', () => {
  it('shows safe schema values for the current and authenticated historical result path', () => {
    const { start, dispatch, end, terminal } = fixture();
    const events = [start, dispatch, end, terminal];
    const history = parseHistoricalResult({ schema_version: 1, events,
      run: { id: runId, conversation_id: target.conversationId, assistant_message_id: target.messageId, status: 'succeeded' },
    }, target);
    for (const html of [render(events.slice(0, 3), 'running'), render(history.events, history.status)]) {
      expect(html).toContain('字段定义 · fixture_purchase_order');
      expect(html).toContain('工具报告查询能力：可查询');
      expect(html).toContain('查询权限与 ERP 生效范围另行核实');
      expect(html).toContain('已展示 2/3 个字段');
      expect(html).toContain('Subscribe_Date</th><td>date</td><td>是</td><td>否</td><td>是</td><td>eq、gte</td><td>无</td>');
      expect(html).toContain('Create_Time</th><td>未提供</td><td>否</td><td>未提供</td><td>未提供</td><td>未提供</td><td>未提供</td>');
      expect(html).not.toMatch(/SENSITIVE_|导出当前结果|业务查询结果/);
      expect(html).not.toContain(toolName);
    }
  });

  it('requires a unique approved transport chain bound to the exact dataset and owning run', () => {
    const { start, dispatch, end, terminal } = fixture();
    const invalid: StreamEvent[][] = [
      [end, terminal],
      [{ ...start, data: { ...start.data, arguments: { code: 'another_dataset' } } }, dispatch, end, terminal],
      [start, { ...dispatch, run_id: 'foreign-run' }, end, terminal],
      [start, { ...dispatch, data: { ...dispatch.data, tool_name: 'other-describe' } }, end, terminal],
      [start, dispatch, { ...end, data: { ...end.data, subagent_child_id: 'fixture-child' } }, terminal],
      [start, dispatch, end, { ...end, id: 8 }, terminal],
      [start, dispatch, end, { ...end, id: 8, type: 'tool.discarded' }, terminal],
      [start, dispatch, { ...end, id: 8 }, terminal],
    ];
    for (const events of invalid) expect(render(events)).not.toContain('字段定义');
    const events = [start, dispatch, end, terminal];
    for (const status of ['cancelling', 'cancelled', 'interrupted', 'failed'] as const) {
      expect(datasetDescriptionsFromEvents(events, runId, status)).toEqual([]);
    }
  });

  it('preserves explicit false and empty operators, and rejects inconsistent field counts or names', () => {
    const { start, dispatch, end, terminal } = fixture();
    const original = end.data.dataset_description_receipt as Record<string, unknown>;
    const replace = (patch: Record<string, unknown>) =>
      [start, dispatch, { ...end, data: { ...end.data, dataset_description_receipt: { ...original, ...patch } } }, terminal];
    const html = render(replace({ query_available: false, field_count: 1, fields: [{ name: 'Date_Only', filter: [] }] }));
    expect(html).toContain('工具报告查询能力：不可查询');
    expect(html).toContain('Date_Only</th><td>未提供</td><td>未提供</td><td>未提供</td><td>未提供</td><td>无</td><td>未提供</td>');
    expect(html).not.toContain('已展示');
    for (const patch of [{ field_count: 1 }, { fields: [{ name: 'SENSITIVE FIELD' }] },
                        { fields: [{ name: 'duplicate' }, { name: 'duplicate' }] },
                        { fields: [{ name: '__proto__' }] }, { fields: [{ name: 'unsafe\n' }] },
                        { fields: [{ name: 'a'.repeat(65) }] },
                        { field_count: 65, fields: Array.from({length: 65}, (_, i) => ({name: 'field_' + i})) }]) {
      expect(render(replace(patch))).not.toContain('字段定义');
    }
  });
});
