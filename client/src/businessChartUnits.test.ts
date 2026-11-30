import { describe, expect, it } from 'vitest';
import type { BusinessResult, ResultColumn } from './BusinessResult';
import { unitContext } from './businessChartUnits';

const amount = {key: 'amount', label: '金额', unit: 'CNY'};
const stock = {key: 'stock', label: '库存量', unit: '件'};
const currency = {key: 'CurrencyCode', label: '币种'};
const uom = {key: 'UOM', label: '计量单位'};
const blocked = {comparable: false, labels: []};
const plain = {comparable: true, labels: []};
function result(columns: ResultColumn[], rows: BusinessResult['rows']): BusinessResult {
  return {schema_version: 'business-result/v1', title: '合成单位回执', columns, rows,
    returned_rows: rows.length, total_rows: null, complete: null, synthetic: true, truncated: false, warnings: []};
}

describe('per-metric units from the same receipt', () => {
  it.each(['USD', null, ' ', 840, '$'])('keeps conflicting, empty or ambiguous returned currency %s in the table', code => {
    for (const values of [['CNY', code], [code, code]]) {
      const data = result([currency, amount], values.map(CurrencyCode => ({CurrencyCode, amount: 3})));
      expect(unitContext(data, amount)).toEqual(blocked);
    }
  });

  it('matches only equivalent declarations and row values across code and name fields', () => {
    const name = {key: 'other', label: '货币名称'};
    const data = result([currency, name, amount], [
      {CurrencyCode: 'RMB', other: '人民币', amount: 0}, {CurrencyCode: 'cny', other: '元', amount: 45.2},
    ]);
    expect(unitContext(data, amount)).toEqual({comparable: true, labels: ['币种：RMB', '货币名称：人民币']});
    data.rows[1].other = '美元';
    expect(unitContext(data, amount)).toEqual(blocked);
  });

  it('never applies currency values to an independently measured stock or count', () => {
    const data = result([currency, stock, amount], [
      {CurrencyCode: 'USD', stock: 1, amount: 5}, {CurrencyCode: null, stock: 0, amount: 0},
    ]);
    expect(unitContext(data, stock)).toEqual(plain);
    expect(unitContext(data, amount)).toEqual(blocked);
  });

  it('checks each returned row UOM against the selected quantity unit', () => {
    for (const second of ['箱', null, '']) {
      const data = result([uom, stock], [{UOM: '件', stock: 1}, {UOM: second, stock: 0}]);
      expect(unitContext(data, stock)).toEqual(blocked);
    }
    const data = result([uom, stock], [{UOM: ' 件 ', stock: 0}]);
    expect(unitContext(data, stock)).toEqual({comparable: true, labels: ['计量单位：件']});
  });

  it('preserves source literals and does not rescale or change case for unrecognized units', () => {
    const power = {key: 'power', label: '功率', unit: 'mW'};
    const data = result([power, uom], [{power: 1, UOM: 'mW'}, {power: 0, UOM: 'MW'}]);
    expect(unitContext(data, power)).toEqual(blocked);
    expect(unitContext(result([{...amount, unit: '万元'}, currency], [{amount: 5, CurrencyCode: 'CNY'}]), amount)).toEqual(blocked);
    const opaque = {key: 'value', label: '测量值', unit: 'X-7'};
    expect(unitContext(result([opaque, uom], [{value: 3, UOM: 'X-7'}]), opaque).comparable).toBe(true);
  });

  it('does not assign a shared currency to ambiguous metrics, or to an undeclared count', () => {
    const unnamed = {key: 'count', label: '记录数'};
    const foreign = {key: 'usd_amount', label: '外币金额', unit: 'USD'};
    const rows = [{amount: 12, count: 3, usd_amount: 1, CurrencyCode: 'CNY'}];
    for (const metric of [unnamed, {key: 'amount', label: '金额占比'}, {key: 'amount_rank', label: 'Amount rank'}]) {
      expect(unitContext(result([currency, metric], rows), metric)).toEqual(blocked);
    }
    expect(unitContext(result([currency, {...amount, unit: undefined}, unnamed], rows), amount)).toEqual(blocked);
    expect(unitContext(result([currency, amount, foreign], rows), amount)).toEqual(blocked);
  });

  it('shows an explicit stable row currency for a single undeclared amount only as context', () => {
    const selected = {key: 'orderAmount', label: '销售额'};
    const field = {key: 'currency_code', label: 'Currency'};
    const data = result([field, selected], [{orderAmount: 1, currency_code: 'EUR'}, {orderAmount: 0, currency_code: '欧元'}]);
    expect(unitContext(data, selected)).toEqual({comparable: true, labels: ['Currency：EUR']});
    expect(selected).not.toHaveProperty('unit');
  });

  it('avoids similar field names and keeps values without units unlabeled', () => {
    const selected = {key: 'count', label: '记录数'};
    const data = result([selected, {key: 'business_unit', label: '组织'}, {key: 'currencyRate', label: '汇率'}],
      [{count: 3, business_unit: 'A', currencyRate: 1}, {count: 2, business_unit: 'B', currencyRate: 3}]);
    expect(unitContext(data, selected)).toEqual(plain);
    expect(unitContext(data, undefined)).toEqual(blocked);
    expect(unitContext(data, amount)).toEqual(blocked);
  });
});

it('requires a common currency for returned monetary values', () => {
  const selected = {key:'amount', label:'金额'};
  for (const ccy of [{key:'bill_ccy', label:'结算字段'}, {key:'opaque', label:'货币编码'}]) {
    const data = result([ccy, selected], [{[ccy.key]:'CNY', amount:100}, {[ccy.key]:'USD', amount:100}]);
    expect(unitContext(data, selected)).toEqual(blocked);
    data.rows[1][ccy.key] = 'RMB';
    expect(unitContext(data, selected).comparable).toBe(true);
  }
  expect(unitContext(result([selected], [{amount:100}, {amount:200}]), selected)).toEqual(blocked);
});
