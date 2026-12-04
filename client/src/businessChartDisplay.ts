import type { BusinessResult, ResultColumn } from './BusinessResult';

export type ComparisonStyle = 'bar' | 'column' | 'line';
type DisplayRequest = { dashboard: boolean; chart?: ComparisonStyle | 'auto' | 'donut'; suppressChart?: boolean; table?: boolean; categoryCounts?: boolean };

const viewNames = /数据大屏|报表看板|看板|整屏|仪表盘|\bdashboard\b|柱状图|条形图|折线图|环形图|饼图|图表/gi;
const chartStyles: Record<string, ComparisonStyle | 'auto' | 'donut'> = {
  图表: 'auto', 条形图: 'bar', 柱状图: 'column', 折线图: 'line', 环形图: 'donut', 饼图: 'donut',
};

// Match a complete display instruction so mentions of a table in a question,
// field name or explanation cannot change the initial tab.
function tablePreference(clause: string): boolean | undefined {
  const instruction = clause.replace(/^(?:请|麻烦|帮我|为我|直接)+/, '').replace(/(?:即可|就好|吧)$/, '');
  const negation = /^(?:不要|不用|无需|不必|不需要|不想|禁止|别|不)/;
  const command = instruction.replace(negation, '')
    .replace(/^(?:把|将)(?:本次|此次|这些)?(?:查询|返回|统计)?的?(?:结果|数据|明细)/, '');
  const tableView = /^(?:改为|改成|改用|只要|只看|展示|显示|查看|打开|返回|整理成|列成)?(?:表格|统计表|汇总表|原表|列表)$/.test(command);
  if (tableView) return !negation.test(instruction);

  const format = /^(?:仅|只)?(?:用|使用|采用|以|按)(?:表格|统计表|汇总表|原表|列表)(?:的?(?:形式|方式))?(.*)$/.exec(command);
  if (!format) return undefined;
  const showResult = /^(?:来)?(?:展示|显示|呈现|列出|返回|输出)(?:出来)?(?:(?:本次|此次|这些)?(?:查询|返回|统计)?的?(?:结果|数据|明细))?$/;
  if (!format[1] || showResult.test(format[1])) return !negation.test(instruction);
}

// Intent changes only the starting view. A manual selection remains available
// for requests outside this deliberately narrow presentation vocabulary.
export function requestedDisplay(question: string): DisplayRequest {
  const display: DisplayRequest = {dashboard: false};
  const text = question.replace(/“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|《[^》]*》|'[^']*'|"[^"]*"|`[^`]*`/g, '…');
  for (const part of text.split(/[，,。；;！？!?\n]/)) {
    let clause = part.trim();
    if (/名为|名叫|名称(?:为|含)|字段名|标题(?:为|含)|叫作|叫做/.test(clause)) continue;
    // Remove embedded exclusions first so a chart-free dashboard still opens.
    clause = clause.replace(/(?:不含|不带|没有|无需|不用|不要)(?:任何)?(?:柱状图|条形图|折线图|环形图|饼图|图表|图$)(?:的)?/g, () => {
      display.suppressChart = true;
      delete display.chart;
      return '';
    });
    const table = tablePreference(clause);
    if (table !== undefined) {
      if (table) {
        display.dashboard = false;
        display.table = true;
        delete display.chart;
      } else {
        delete display.table;
      }
      continue;
    }
    // A requested composition of grouped counts has one useful default graphic.
    if (!display.table && !display.suppressChart && !/不要|不用|无需|不算|不查|教程|如何|怎么|解释|举例|示例/.test(clause)
      && /(?:[各每](?:组|类|项|单位|部门|区域)[^，。]{0,18}(?:占比|各占多少|分别占)|(?:记录数|条数|各组)(?:的)?(?:构成|组成)占比|^(?:占比|所占比例)(?:是多少|分别是多少|呢)?$)/.test(clause)) {
      display.chart = 'donut';
    }
    if (/^(?:请|帮我|麻烦|给我|为我|再|并|顺便)*(?:画|绘制|生成|做)(?:一?[个张幅])?图(?:吧|即可|给我)?$/.test(clause)) {
      if (!display.table && !display.suppressChart) display.chart = 'auto';
      continue;
    }
    if (/^(?:请)?(?:不用|不要|无需|不必|别|不需要)(?:再)?(?:画|做|生成|绘制)(?:一?[个张幅])?图$/.test(clause)) {
      delete display.chart;
      display.suppressChart = true;
      continue;
    }
    const names = clause.match(viewNames);
    if (!names) continue;
    const negative = /不得|禁止|不允许|拒绝|不希望|不要|不用|无需|不必|不需要|不想|取消|关闭|不(?:生成|展示|显示|打开|绘制)|(?:^|请|先|也|还是|千万|暂时|就)别(?:给|做|用|画|生成|展示|显示|打开)|\b(?:no|without|not)\b/i.test(clause);
    if (!negative) {
      if (/如果|假如|假设|能不能|如何|怎么|什么|解释|介绍|是否|为什么|支持|教程|示例|含义|意思|叫做|有没有|\b(?:how|what|why|example|explain)\b/i.test(clause)) continue;
      const form = clause.replace(viewNames, '◇').replace(/^(?:请|麻烦|帮我|为我|分别|直接|再)+/, '');
      const explicit = /^◇$/.test(form)
        || /^(?:用|以|给(?:我)?|提供|展示|画|绘制|生成)(?:一(?:张|幅|个))?◇(?:及|并|和|显示|展示|列出|呈现|$)/.test(form)
        || /^(?:用|以)◇(?:形式|方式|模式)?(?:来)?(?:展示|显示|呈现|汇总|对比|比较)/.test(form)
        || /^(?:(?:将|把).{1,48}?)?(?:改成|改用|改为|只要|只看|做成|整理成|汇成|渲染成|画(?:出|成|个|一[个份张幅])?|生成|制作|绘制|做个|做一[个份张]).{0,24}◇(?:吧|即可|给我)?$/.test(form)
        || /^(?:请|麻烦)?(?:给我|提供|查看|展示|显示|打开|我(?:要|想看)).{0,24}◇(?:吧|即可|给我)?$/.test(form)
        || /^(?:please\s+)?(?:show|build|create|make|open)\b.{0,50}◇$/i.test(form);
      if (!explicit) continue;
    }
    if (!negative) delete display.table;
    for (const name of names) {
      if (name in chartStyles) {
        display.chart = negative ? undefined : chartStyles[name];
        display.suppressChart = negative;
      } else display.dashboard = !negative;
    }
  }
  // Only a grouped record-count receipt can turn this recommendation into a chart.
  const groupRequest = /(?:按|依照|根据|按照).{1,36}(?:统计|汇总|分组)|(?:统计|汇总).{0,36}(?:各组|每组|分类|各类|按.{1,18}分组)|(?:各组|各类).{0,18}(?:统计|汇总)/;
  const noGraphic = /(?:只要|只需|仅需|只看|仅看|仅返回|只返回|只列|只给)(?:一张|一个)?(?:表格|统计表|汇总表|列表|数字|总数|文字)|(?:不需要|不必|不要|不用|无需|别)(?:再|另行)?(?:画|绘|生成|展示|显示|提供|给)?(?:任何)?(?:图|可视化|作图)/;
  if (!display.chart && !display.table && !display.suppressChart && !display.dashboard && groupRequest.test(text)
      && !noGraphic.test(text)
      && !/怎么|如何|为什么|教程|支持.{0,12}统计|什么是|举例|趋势|折线|占比|比例|金额|平均|合计数量|按[年月日周季]|按日期|不(?:要|用|必|需)(?:再)?(?:分组|统计|汇总)/.test(text)) {
    display.categoryCounts = true;
  }
  return display;
}

// Older grouped receipts only say that grouping happened. Without every key,
// a single string column could silently collapse distinct returned groups.
export function receiptGrouping(receipt: unknown, columns: ResultColumn[]): string[] | undefined {
  if (typeof receipt !== 'object' || receipt === null || !('grouped' in receipt) || receipt.grouped !== true) return undefined;
  if (!('group_by' in receipt) || !Array.isArray(receipt.group_by)) return [];
  const keys: unknown[] = receipt.group_by;
  if (!keys.length || keys.length > columns.length || new Set(keys).size !== keys.length) return [];
  return keys.every((key): key is string => typeof key === 'string' && columns.some(column => column.key === key)) ? keys : [];
}

export const identifierColumn = (key: string) => /^(?:id|code|.*_(?:id|code)|.*编号)$/i.test(key);

// Display known monetary units consistently, without converting cents or rounding
// away a source's finer precision. CSV retains the exact returned scalar values.
const moneyNumberFormat=new Intl.NumberFormat('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:20});
const preciseNumberFormat=new Intl.NumberFormat('zh-CN',{maximumSignificantDigits:21});
export const displayBusinessCell=(v: BusinessResult['rows'][number][string], column?: ResultColumn)=>{
  if(v===null)return '—';
  if(typeof v==='boolean')return v?'是':'否';
  if(typeof v!=='number')return v;
  if(v!==0&&Math.abs(v)<0.000001)return String(v);
  const monetary=/^(CNY|RMB|USD|EUR|GBP|HKD|人民币|元|美元|欧元|英镑|港元|港币|¥|￥|\$|€|£)$/i.test(column?.unit?.trim()||'');
  return (monetary?moneyNumberFormat:preciseNumberFormat).format(v);
};
