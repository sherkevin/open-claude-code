import type { BusinessResult, ResultColumn } from './BusinessResult';

type SourceField = {column: ResultColumn; kind: 'currency' | 'unit'};

const currencies = new Map([
  ['CNY', 'RMB', '人民币', '人民币元', '元'], ['USD', '美元', '美金'], ['EUR', '欧元', '€'],
  ['GBP', '英镑'], ['HKD', '港元', '港币'], ['JPY', '日元'], ['CAD', '加元'],
  ['AUD', '澳元'], ['SGD', '新加坡元'], ['CHF', '瑞士法郎'], ['KRW', '韩元'],
].flatMap(([code, ...aliases]) => [code, ...aliases].map(name => [name, code] as const)));

// Only explicit units make a quantity independent of a separate currency column.
// Unrecognized spellings stay literal and case sensitive (e.g. MW and mW).
const independentUnits = new Set([
  '条', '笔', '单', '份', '次', '个', '件', '台', '套', '箱', '包', '人', '辆', '张',
  '吨', '千克', '公斤', '克', '米', '千米', '升', '毫升', '天', '小时', '分钟',
  '盒', '卷', '瓶', '根', '块', '片', '批', '支', '双', '张数', 'PCS', 'EA', 'kg', 'g', 'm', 'cm', 'km', 'L', 'mL', 'pcs', '%',
]);

function sourceFields(columns: ResultColumn[]): SourceField[] {
  return columns.flatMap((column): SourceField[] => {
    const names = [column.key, column.label].map(name => name.toLowerCase().replace(/[\s_-]+/g, ''));
    if (names.some(name => /^((?:[a-z0-9]*ccy|currency)(code|name)?|币种(代码|编码|名称)?|币别(代码|编码|名称)?|货币(代码|编码|名称)?)$/.test(name))) {
      return [{column, kind: 'currency'}];
    }
    if (names.some(name => /^(unit(code|name)?|uom(code|name)?|unitofmeasure(ment)?|计量单位(代码|编码|名称)?|单位(代码|编码|名称)?)$/.test(name))) {
      return [{column, kind: 'unit'}];
    }
    return [];
  });
}

function unitKey(value: string) {
  return currencies.get(value.toUpperCase()) ?? value;
}

/** Compare only literal units supplied on this receipt; never convert the values. */
export function unitContext(result: BusinessResult, metric: ResultColumn | undefined): {
  comparable: boolean; labels: string[];
} {
  const blocked = {comparable: false, labels: []};
  const selected = result.columns.find(column => column.key === metric?.key);
  if (!selected) return blocked;
  const declared = selected.unit?.trim();
  const fields = sourceFields(result.columns).filter(field =>
    !(field.kind === 'currency' && declared && independentUnits.has(declared)));
  const name = (selected.label || selected.key).toLowerCase().replace(/[\s_-]+/g, '');
  const amount = /^(金额|销售金额|采购金额|订单金额|含税金额|未税金额|单价|总价|销售额|amount|price|cost|salesamount|orderamount|totalamount|unitprice|totalprice)$/.test(name);
  if (!fields.length) {
    // Amounts with actual values need an identified currency before sharing an axis.
    if (amount && !declared && result.rows.some(row => row[selected.key] != null)) return blocked;
    return {comparable: true, labels: []};
  }

  // A generic row unit does not bind itself to an undeclared metric. The sole
  // explicit amount with a named currency field can show the row's currency
  // as context; do not attach it to counts, unnamed values or multiple measures.
  if (!declared) {
    const otherMeasure = result.columns.some(column => column.key !== selected.key
      && !fields.some(field => field.column.key === column.key)
      && (column.type === 'number' || result.rows.some(row => typeof row[column.key] === 'number')));
    if (otherMeasure || !amount || fields.some(field => field.kind !== 'currency')) return blocked;
  }

  // A shared row field cannot distinguish, for example, two amount columns
  // declared in different currencies. Keep those values in the original table.
  if (declared) {
    const key = unitKey(declared);
    const ambiguous = result.columns.some(column => {
      const peer = column.unit?.trim();
      return !!peer && column.key !== selected.key
        && (column.type === 'number' || result.rows.some(row => typeof row[column.key] === 'number'))
        && unitKey(peer) !== key && currencies.has(unitKey(peer)) === currencies.has(key);
    });
    if (ambiguous) return blocked;
  }

  const labels: string[] = [];
  let expected = declared ? unitKey(declared) : undefined;
  for (const {column, kind} of fields) {
    const first = result.rows[0]?.[column.key];
    if (typeof first !== 'string' || !first.trim()) return blocked;
    const value = first.trim();
    const key = unitKey(value);
    // A bare currency symbol cannot identify which dollar or yuan is meant.
    if (kind === 'currency' && ((!declared && !currencies.has(key)) || /^[\$¥￥£]$/.test(value))) return blocked;
    if (expected !== undefined && key !== expected) return blocked;
    if (result.rows.some(row => {
      const cell = row[column.key];
      return typeof cell !== 'string' || !cell.trim() || unitKey(cell.trim()) !== key;
    })) return blocked;
    expected = key;
    labels.push(`${column.label}：${value}`);
  }
  return {comparable: true, labels};
}
