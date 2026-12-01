import type { BusinessResult, ResultColumn } from './BusinessResult';

/**
 * Typed export for the canonical business-result/v1 payload.
 *
 * The CSV path in BusinessResult.tsx deliberately stays byte-compatible with
 * the previously accepted export.  CSV has no cell type, so a numeric 0 and a
 * text "0" are indistinguishable there.  This writer keeps the same returned
 * rows and host-registered source IDs, but emits Office Open XML cells whose
 * type comes from the actual cell value:
 *
 *   number  -> <c r="A1"><v>12.5</v></c>
 *   boolean -> <c r="A1" t="b"><v>1</v></c>
 *   string  -> <c r="A1" t="inlineStr"><is><t>00123</t></is></c>
 *   null    -> <c r="A1"/> (blank, never zero)
 *
 * A declared column.type is metadata only.  The runtime cell value is
 * authoritative, so a text identifier such as "00123" is never coerced to a
 * number just because the tool declared the column as numeric.  Strings are
 * written as inline strings and never contain an <f> element, so text that
 * starts with = + - @ cannot execute as a spreadsheet formula.
 *
 * No external dependency is used: the workbook is a small store-only ZIP
 * (method 0), which Excel and LibreOffice both accept.
 */

type Cell = unknown;

export type XlsxCellKind = 'number' | 'text' | 'boolean' | 'blank';
export type XlsxCell = { kind: XlsxCellKind; xml: string };

const XML_INVALID = /[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g;
// Same labels as the CSV metadata in BusinessResult.tsx.
const scopeLabel: Record<string, string> = {
  organization: '组织', region: '区域', customer: '客户', status: '状态', date: '日期',
  date_from: '开始日期', date_to: '结束日期', time_range: '时间范围', timezone: '时区',
  factory: '工厂', aggregation: '统计口径',
};

function xmlText(value: string): string {
  return value
    .replace(XML_INVALID, '�')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('\r', '&#13;');
}

function xmlAttribute(value: string): string {
  return xmlText(value).replaceAll('"', '&quot;');
}

/** Serialize one canonical cell without a reference or wrapping element. */
export function xlsxCell(value: Cell): XlsxCell {
  if (value === null || value === undefined) return {kind: 'blank', xml: ''};
  if (typeof value === 'number' && Number.isFinite(value)) {
    // String() keeps the exact JavaScript number literal, including 0, small
    // values such as 4e-23, and negative values.  It never adds separators.
    return {kind: 'number', xml: `<v>${String(value)}</v>`};
  }
  if (typeof value === 'boolean') return {kind: 'boolean', xml: `<v>${value ? 1 : 0}</v>`};
  const text = typeof value === 'string' ? value
    : typeof value === 'object' ? (JSON.stringify(value) ?? '') : String(value);
  return {kind: 'text', xml: `<is><t xml:space="preserve">${xmlText(text)}</t></is>`};
}

function cellElement(reference: string, value: Cell): string {
  const cell = xlsxCell(value);
  if (cell.kind === 'blank') return `<c r="${reference}"/>`;
  const type = cell.kind === 'text' ? ' t="inlineStr"' : cell.kind === 'boolean' ? ' t="b"' : '';
  return `<c r="${reference}"${type}>${cell.xml}</c>`;
}

function columnName(index: number): string {
  let result = '';
  let value = index;
  while (value > 0) {
    const remainder = (value - 1) % 26;
    result = String.fromCharCode(65 + remainder) + result;
    value = Math.floor((value - 1) / 26);
  }
  return result;
}

function sheetName(title: string): string {
  // Excel rejects a sheet name that begins or ends with an apostrophe, and it
  // rejects tabs/newlines outright, so both are cleaned before and after the
  // 31-character cut: truncation can otherwise expose a quote at the end.
  const cleaned = title.replace(/[\\/?*[\]:\t\r\n]/g, '_').trim().slice(0, 31);
  const trimmed = cleaned.replace(/^'+|'+$/g, '').trim();
  return trimmed || '业务结果';
}

function coverageText(result: BusinessResult): string {
  return result.truncated ? '已截取'
    : result.complete === true ? '数据源标记为完整'
      : result.complete === false ? '部分结果' : '完整性未说明';
}

function metadataRows(result: BusinessResult, runId: string, eventId: number, answerIncomplete: boolean): Cell[][] {
  return [
    ['结果', result.title],
    ['任务编号', runId],
    ['结果事件', eventId],
    ...(answerIncomplete ? [['回答状态', '业务数据已返回，回答未完成']] : []),
    ['数据性质', result.synthetic === true ? '非生产数据' : result.synthetic === false ? '数据源标记为非合成' : '工具未说明'],
    ['数据时间', result.data_time || '未提供'],
    ['导出范围', '仅当前已返回的结果，不代表未取回的明细'],
    ['已返回行数', result.rows.length],
    ['数据源报告总行数', result.total_rows ?? '未提供'],
    ['覆盖情况', coverageText(result)],
    ...Object.entries(result.scope || {}).map(([key, value]) => [Object.hasOwn(scopeLabel, key) ? scopeLabel[key] : key, value]),
    ...result.warnings.map(warning => ['提示', warning]),
    ...(result.source_ids || []).map(id => ['来源 ID', id]),
  ];
}

function headerLabels(columns: ResultColumn[]): string[] {
  return columns.map(column => column.label + (column.unit ? `（${column.unit}）` : ''));
}

function rowElement(rowNumber: number, values: Cell[]): string {
  if (!values.length) return `<row r="${rowNumber}"/>`;
  return `<row r="${rowNumber}">${values.map((value, index) => cellElement(`${columnName(index + 1)}${rowNumber}`, value)).join('')}</row>`;
}

/** The worksheet XML is exported so tests can assert cell types without a ZIP reader. */
export function businessResultSheetXML(result: BusinessResult, runId: string, eventId: number, answerIncomplete = false): string {
  const rows: Cell[][] = metadataRows(result, runId, eventId, answerIncomplete);
  rows.push([]);
  rows.push(headerLabels(result.columns));
  for (const row of result.rows) rows.push(result.columns.map(column => row[column.key]));
  return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    + `<sheetData>${rows.map((values, index) => rowElement(index + 1, values)).join('')}</sheetData>`
    + '</worksheet>';
}

function crc32(bytes: Uint8Array): number {
  let crc = 0xFFFFFFFF;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xEDB88320 & -(crc & 1));
  }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}

type ZipEntry = { name: string; data: Uint8Array };

function concat(parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((sum, part) => sum + part.length, 0);
  const output = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    output.set(part, offset);
    offset += part.length;
  }
  return output;
}

function u16(value: number): Uint8Array {
  return new Uint8Array([value & 0xFF, (value >>> 8) & 0xFF]);
}

function u32(value: number): Uint8Array {
  return new Uint8Array([value & 0xFF, (value >>> 8) & 0xFF, (value >>> 16) & 0xFF, (value >>> 24) & 0xFF]);
}

/** Store-only ZIP.  A fixed timestamp keeps the output deterministic for tests. */
function zip(entries: ZipEntry[]): Uint8Array {
  const encoder = new TextEncoder();
  const dosTime = 0;
  const dosDate = (1 << 5) | 1; // 1980-01-01 00:00:00
  const local: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const entry of entries) {
    const name = encoder.encode(entry.name);
    const crc = crc32(entry.data);
    const localHeader = concat([
      u32(0x04034B50), u16(20), u16(0x0800), u16(0), u16(dosTime), u16(dosDate),
      u32(crc), u32(entry.data.length), u32(entry.data.length), u16(name.length), u16(0), name,
    ]);
    local.push(localHeader, entry.data);
    central.push(concat([
      u32(0x02014B50), u16(20), u16(20), u16(0x0800), u16(0), u16(dosTime), u16(dosDate),
      u32(crc), u32(entry.data.length), u32(entry.data.length), u16(name.length), u16(0), u16(0),
      u16(0), u16(0), u32(0), u32(offset), name,
    ]));
    offset += localHeader.length + entry.data.length;
  }
  const localBytes = concat(local);
  const centralBytes = concat(central);
  const end = concat([
    u32(0x06054B50), u16(0), u16(0), u16(entries.length), u16(entries.length),
    u32(centralBytes.length), u32(localBytes.length), u16(0),
  ]);
  return concat([localBytes, centralBytes, end]);
}

function workbookParts(result: BusinessResult, runId: string, eventId: number, answerIncomplete: boolean) {
  const encoder = new TextEncoder();
  const name = sheetName(result.title);
  const sheet = encoder.encode(businessResultSheetXML(result, runId, eventId, answerIncomplete));
  const contentTypes = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    + '<Default Extension="xml" ContentType="application/xml"/>'
    + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    + '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    + '</Types>';
  const rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    + '</Relationships>';
  const workbook = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    + 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    + `<sheets><sheet name="${xmlAttribute(name)}" sheetId="1" r:id="rId1"/></sheets>`
    + '</workbook>';
  const workbookRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    + '</Relationships>';
  const text = (value: string) => encoder.encode(value);
  return [
    {name: '[Content_Types].xml', data: text(contentTypes)},
    {name: '_rels/.rels', data: text(rels)},
    {name: 'xl/workbook.xml', data: text(workbook)},
    {name: 'xl/_rels/workbook.xml.rels', data: text(workbookRels)},
    {name: 'xl/worksheets/sheet1.xml', data: sheet},
  ];
}

/** Build a typed .xlsx workbook for exactly the rows already returned to the user. */
export function businessResultXLSX(result: BusinessResult, runId: string, eventId: number, answerIncomplete = false): Uint8Array {
  return zip(workbookParts(result, runId, eventId, answerIncomplete));
}
