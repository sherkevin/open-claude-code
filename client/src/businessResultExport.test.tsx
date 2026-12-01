import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  BusinessResultCard, csvCell, parseBusinessResult, resultCSV, resultsFromEvents,
} from './BusinessResult';
import { businessResultSheetXML, businessResultXLSX, xlsxCell } from './businessResultExport';
import type { StreamEvent } from './types';

const typedResult = () => parseBusinessResult({
  schema_version: 'business-result/v1',
  title: '发货汇总',
  columns: [
    {key: 'customer_id', label: '客户编号', type: 'string'},
    {key: 'amount', label: '金额', type: 'number', unit: 'CNY'},
    {key: 'zero_count', label: '零值', type: 'number'},
    {key: 'nullable', label: '空值', type: 'number'},
    {key: 'note', label: '备注', type: 'string'},
    {key: 'untyped_number', label: '未声明数值'},
    {key: 'untyped_text', label: '未声明文本'},
  ],
  rows: [{
    customer_id: '00123',
    amount: 1234.5,
    zero_count: 0,
    nullable: null,
    note: '=HYPERLINK("https://evil.test")',
    untyped_number: 7.25,
    untyped_text: '0009',
  }],
  complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [],
  data_time: null,
})!;

function sheetRows(xml: string) {
  return [...xml.matchAll(/<row r="(\d+)"(?:>([\s\S]*?)<\/row>|\/>)/g)]
    .map(match => ({number: Number(match[1]), body: match[2] ?? ''}));
}

function cellsByColumn(row: string): Record<string, string> {
  return Object.fromEntries([...row.matchAll(/<c r="([A-Z]+)\d+"(?:\/>|[^>]*>[\s\S]*?<\/c>)/g)]
    .map(match => [match[1], match[0]] as [string, string]));
}

function dataRow(xml: string, headerLabel = '客户编号'): Record<string, string> {
  const rows = sheetRows(xml);
  // Metadata rows precede the header, and the exported rows are last.
  expect(rows.some(row => row.body.includes('>' + headerLabel + '<'))).toBe(true);
  return cellsByColumn(rows[rows.length - 1].body);
}

describe('typed business-result export cells', () => {
  it('keeps finite numbers numeric and preserves exact zero instead of blank', () => {
    expect(xlsxCell(1234.5)).toEqual({kind: 'number', xml: '<v>1234.5</v>'});
    expect(xlsxCell(0)).toEqual({kind: 'number', xml: '<v>0</v>'});
    expect(xlsxCell(-12.375).xml).toBe('<v>-12.375</v>');
    expect(xlsxCell(4e-23).xml).toBe('<v>4e-23</v>');
    expect(xlsxCell(7112374.3).xml).toBe('<v>7112374.3</v>');
  });

  it('keeps null empty instead of turning it into a numeric zero', () => {
    expect(xlsxCell(null)).toEqual({kind: 'blank', xml: ''});
    expect(xlsxCell(undefined)).toEqual({kind: 'blank', xml: ''});
    expect(xlsxCell(null).xml).not.toContain('<v>0</v>');
  });

  it('writes booleans as typed boolean cells, not text or numbers', () => {
    expect(xlsxCell(true)).toEqual({kind: 'boolean', xml: '<v>1</v>'});
    expect(xlsxCell(false)).toEqual({kind: 'boolean', xml: '<v>0</v>'});
  });

  it('stores identifier-like text as text and preserves leading zeros', () => {
    expect(xlsxCell('00123')).toEqual({kind: 'text', xml: '<is><t xml:space="preserve">00123</t></is>'});
    expect(xlsxCell('1e5').kind).toBe('text');
    expect(xlsxCell('9007199254740993').kind).toBe('text');
  });

  it('never emits a formula element for formula-like text', () => {
    for (const value of ['=HYPERLINK("https://evil.test")', '+1', '-1', '@SUM(A1)', '\t=1']) {
      const cell = xlsxCell(value);
      expect(cell.kind).toBe('text');
      expect(cell.xml).not.toContain('<f>');
      expect(cell.xml).toContain(escapeForExpectation(value));
    }
  });

  it('types data cells from the runtime value, including columns with no declared type', () => {
    const cells = dataRow(businessResultSheetXML(typedResult(), 'run-1', 8));
    expect(cells.A).toContain('t="inlineStr"');
    expect(cells.A).toContain('>00123<');
    expect(cells.B).not.toContain('t="');
    expect(cells.B).toContain('<v>1234.5</v>');
    expect(cells.C).toContain('<v>0</v>');
    expect(cells.D).toMatch(/^<c r="D\d+"\/>$/);
    expect(cells.D).not.toContain('<v>');
    expect(cells.E).toContain('t="inlineStr"');
    expect(cells.E).not.toContain('<f>');
    expect(cells.F).not.toContain('t="');
    expect(cells.F).toContain('<v>7.25</v>');
    expect(cells.G).toContain('t="inlineStr"');
    expect(cells.G).toContain('>0009<');
  });

  it('does not coerce a text cell just because the column claims to be numeric', () => {
    const result = parseBusinessResult({
      schema_version: 'business-result/v1', title: '编号', columns: [{key: 'code', label: '编号', type: 'number'}],
      rows: [{code: '00123'}], complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [], data_time: null,
    })!;
    const cells = dataRow(businessResultSheetXML(result, 'run-1', 1), '编号');
    expect(cells.A).toContain('t="inlineStr"');
    expect(cells.A).toContain('>00123<');
    expect(cells.A).not.toContain('<v>123</v>');
  });

  it('does not turn a numeric value into text just because the column claims string', () => {
    const result = parseBusinessResult({
      schema_version: 'business-result/v1', title: '数值', columns: [{key: 'value', label: '数值', type: 'string'}],
      rows: [{value: 7.25}], complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [], data_time: null,
    })!;
    const cells = dataRow(businessResultSheetXML(result, 'run-1', 1), '数值');
    expect(cells.A).toContain('<v>7.25</v>');
    expect(cells.A).not.toContain('t="');
  });

  it('keeps metadata and headers as text and counts as numbers', () => {
    const xml = businessResultSheetXML(typedResult(), 'run-1', 8);
    const rows = sheetRows(xml);
    const event = cellsByColumn(rows.find(row => row.body.includes('结果事件'))!.body);
    expect(event.B).toContain('<v>8</v>');
    expect(event.B).not.toContain('t="');
    const returned = cellsByColumn(rows.find(row => row.body.includes('已返回行数'))!.body);
    expect(returned.B).toContain('<v>1</v>');
    expect(xml).toContain('金额（CNY）');
    expect(xml).toContain('t="inlineStr"');
    expect(xml).not.toContain('<f>');
    const scoped = businessResultSheetXML({...typedResult(), scope: {date_from: '2026-11-01'}}, 'run-1', 8);
    expect(scoped).toContain('开始日期');
    expect(scoped).not.toContain('date_from');
  });

  it('escapes untrusted title text instead of writing markup', () => {
    const result = parseBusinessResult({
      schema_version: 'business-result/v1', title: '<script>alert(1)</script>', columns: [{key: 'v', label: '值'}],
      rows: [{v: 1}], complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [], data_time: null,
    })!;
    const xml = businessResultSheetXML(result, 'run-1', 1);
    expect(xml).not.toContain('<script>');
    expect(xml).toContain('&lt;script&gt;');
  });

  it('exports only host-registered source IDs', () => {
    const event: StreamEvent = {
      id: 1, run_id: 'run-1', type: 'tool.completed', created_at: '2026-12-01',
      data: {
        success: true,
        source_ids: ['src_1'],
        business_result: {...typedResult(), source_ids: ['tool_supplied']},
      },
    };
    const result = resultsFromEvents([event], 'run-1')[0].result;
    const xml = businessResultSheetXML(result, 'run-1', 1);
    expect(xml).toContain('来源 ID');
    expect(xml).toContain('src_1');
    expect(xml).not.toContain('tool_supplied');
  });

  it('labels an incomplete answer without changing the returned rows', () => {
    const xml = businessResultSheetXML(typedResult(), 'run-1', 8, true);
    expect(xml).toContain('回答状态');
    expect(xml).toContain('业务数据已返回，回答未完成');
    expect(dataRow(xml).B).toContain('<v>1234.5</v>');
  });
});

describe('typed business-result workbook', () => {
  it('produces a store-only ZIP workbook that keeps the typed cells', () => {
    const bytes = businessResultXLSX(typedResult(), 'run-1', 8);
    expect(new TextDecoder().decode(bytes.slice(0, 4))).toBe('PK\u0003\u0004');
    const text = new TextDecoder().decode(bytes);
    for (const part of ['[Content_Types].xml', 'xl/workbook.xml', 'xl/worksheets/sheet1.xml']) {
      expect(text).toContain(part);
    }
    expect(text).toContain('<v>1234.5</v>');
    expect(text).toContain('<v>0</v>');
    expect(text).toContain('>00123<');
    expect(text).not.toContain('<f>');
  });

  it('sanitizes the worksheet name without changing the data', () => {
    const result = parseBusinessResult({
      schema_version: 'business-result/v1', title: '发货/汇总[合成]', columns: [{key: 'v', label: '值'}],
      rows: [{v: 0}], complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [], data_time: null,
    })!;
    const text = new TextDecoder().decode(businessResultXLSX(result, 'run-1', 1));
    expect(text).toContain('name="发货_汇总_合成_"');
    expect(text).toContain('<v>0</v>');
  });

  it('never leaves an apostrophe at either end of the worksheet name', () => {
    const nameOf = (title: string) => {
      const result = parseBusinessResult({
        schema_version: 'business-result/v1', title, columns: [{key: 'v', label: '值'}],
        rows: [{v: 0}], complete: true, synthetic: true, truncated: false, total_rows: 1, warnings: [], data_time: null,
      })!;
      const text = new TextDecoder().decode(businessResultXLSX(result, 'run-1', 1));
      return /<sheet name="([^"]*)"/.exec(text)![1];
    };
    // Excel rejects a name that starts or ends with an apostrophe.
    expect(nameOf("'季度'汇总'")).toBe("季度'汇总");
    expect(nameOf("'季度'")).toBe('季度');
    expect(nameOf('季度')).toBe('季度');
    // Truncation must not turn an interior character into a trailing quote.
    expect(nameOf('a'.repeat(30) + "''")).toBe('a'.repeat(30));
    // A name made only of quotes falls back instead of becoming empty.
    expect(nameOf("'''")).toBe('业务结果');
    expect(nameOf("'")).toBe('业务结果');
    // Excel also rejects tabs and newlines anywhere in a sheet name.
    expect(nameOf('销售\t汇总\n明细')).toBe('销售_汇总_明细');
  });
});

describe('existing CSV export remains the accepted format', () => {
  it('keeps the CSV output and documents the unresolved type collapse', () => {
    const result = typedResult();
    const csv = resultCSV(result, 'run-1', 8);
    expect(csv).toContain('"00123"');
    expect(csv).toContain('"1234.5"');
    expect(csv).toContain('"0"');
    expect(csvCell(0)).toBe(csvCell('0'));
  });

  it('offers the typed Excel export next to the unchanged CSV button', () => {
    const html = renderToStaticMarkup(<BusinessResultCard result={typedResult()} runId="run-1" eventId={8}/>);
    expect(html).toContain('导出当前结果 CSV');
    expect(html).toContain('导出当前结果 Excel');
    expect(html).toContain('title="下载当前结果Excel，数值保持数值类型，编号按文本保存"');
  });
});

function escapeForExpectation(value: string): string {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}
