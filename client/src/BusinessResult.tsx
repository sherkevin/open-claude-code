import { memo, useMemo, useState } from 'react';
import { BarChart3, ChevronDown, Database, Download, LayoutList, Table2 } from 'lucide-react';
import type { Message, RunStatus, StreamEvent } from './types';
import { SourceDialog } from './Sources';
import { displayBusinessCell, identifierColumn, receiptGrouping, requestedDisplay, type ComparisonStyle } from './businessChartDisplay';
export { displayBusinessCell } from './businessChartDisplay';
import './business-result.css';
import './business-dashboard.css';
import { unitContext } from './businessChartUnits';
import { BusinessTrendChart, canShowDateTrend } from './BusinessTrendChart';
import { matrixPageLabels } from './huawiMatrixPage';
import { businessResultXLSX } from './businessResultExport';
import {PrivateMetricDashboard} from './PrivateMetricDashboard';
import {settledDashboard} from './settledDashboard';
import {BusinessShareChart} from './BusinessShareChart';
import {groupCountResults, type GroupCounts} from './businessGroupShares';
import {BusinessCategoryCounts, BusinessColumns, MetricComparison} from './BusinessCategoryCounts';
import { DatasetDescription, datasetDescriptionsFromEvents } from './DatasetDescriptions';
import {queryEvidenceByEvent, queryEvidenceFields, type RequestEvidence} from './businessQueryEvidence';

type Cell = string | number | boolean | null;
export type ResultColumn = { key: string; label: string; type?: string; unit?: string };
export type BusinessResult = {
  schema_version: 'business-result/v1'; title: string; columns: ResultColumn[];
  rows: Record<string, Cell>[]; summary?: string; scope?: Record<string, unknown>;
  data_time?: string | null; returned_rows: number; total_rows: number | null;
  complete: boolean | null; synthetic: boolean | null; truncated: boolean;
  warnings: string[]; source_ids?: string[];
};
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const scalar = (v: unknown): v is Cell => v === null || typeof v === 'string' || typeof v === 'boolean' || (typeof v === 'number' && Number.isFinite(v));
export function parseBusinessResult(value: unknown): BusinessResult | null {
  if (!object(value) || value.schema_version !== 'business-result/v1' || !Array.isArray(value.columns) || !Array.isArray(value.rows)) return null;
  if (value.columns.length > 24 || !value.columns.length || value.rows.length > 200) return null;
  const columns: ResultColumn[] = [];
  for (const c of value.columns) {
    if (!object(c) || typeof c.key !== 'string' || !c.key || typeof c.label !== 'string' || columns.some(item => item.key === c.key)) return null;
    columns.push({ key: c.key, label: c.label, ...(typeof c.type === 'string' ? {type: c.type} : {}), ...(typeof c.unit === 'string' ? {unit: c.unit} : {}) });
  }
  const rows: Record<string, Cell>[] = [];
  for (const row of value.rows) {
    if (!object(row)) return null;
    const result: Record<string, Cell> = Object.create(null);
    for (const column of columns) {
      const cell = Object.hasOwn(row, column.key) ? row[column.key] : null;
      if (!scalar(cell)) return null;
      result[column.key] = cell;
    }
    rows.push(result);
  }
  const total = typeof value.total_rows === 'number' && Number.isSafeInteger(value.total_rows) && value.total_rows >= 0 ? value.total_rows : null;
  return {schema_version:'business-result/v1',title:typeof value.title==='string'?value.title:'业务查询结果',columns,rows,
    summary:typeof value.summary==='string'?value.summary:undefined,scope:object(value.scope)?value.scope:undefined,
    data_time:typeof value.data_time==='string'?value.data_time:null,returned_rows:rows.length,total_rows:total,
    complete:typeof value.complete==='boolean'?value.complete:null,synthetic:typeof value.synthetic==='boolean'?value.synthetic:null,
    truncated:value.truncated===true,warnings:Array.isArray(value.warnings)?value.warnings.filter((w):w is string=>typeof w==='string').slice(0,20):[],
    source_ids:Array.isArray(value.source_ids)?value.source_ids.filter((s):s is string=>typeof s==='string'&&/^[A-Za-z0-9_-]{1,100}$/.test(s)).slice(0,30):[]};
}
export function resultsFromEvents(events: StreamEvent[], runId: string, status: RunStatus = 'succeeded') {
  if (['cancelling','cancelled','interrupted'].includes(status)) return [];
  const terminal = events.filter(e=>e.run_id===runId&&e.type==='run.completed').sort((a,b)=>a.id-b.id)[0];
  if (terminal && !['succeeded', 'failed'].includes(String(terminal.data.status))) return [];
  return events.filter(e => e.run_id===runId && e.type==='tool.completed' && e.data.success===true && (!terminal||e.id<terminal.id)).flatMap(event => {
    const result=parseBusinessResult(event.data.business_result);
    if (!result) return [];
    // Only the host's registered references are trusted, never tool-supplied IDs.
    result.source_ids=Array.isArray(event.data.source_ids)?[...new Set(event.data.source_ids.filter((id):id is string=>typeof id==='string'&&/^[A-Za-z0-9_-]{1,100}$/.test(id)))].slice(0,30):[];
    return [{event,result}];
  });
}
const countAbsenceLabels = {
  filtered_count_requires_call_bound_execution_evidence: '缺少本次调用实际执行筛选条件的可信回执，无法核验筛选后的计数。',
  grouped_count_requires_grouped_result_contract: '缺少可核验的分组聚合回执，无法确认各组计数。',
  ordered_count_not_bound_by_count_receipt: '当前计数回执未绑定排序请求，无法核验该口径。',
  count_result_evidence_incomplete: '计数结果的必要回执信息不完整，无法核验计数。',
};
const businessFailureLabels = {
  HARNESS_MCP_TOOL_FAILED: '业务工具调用未成功，具体失败原因尚未确认。',
  HARNESS_MCP_TOOL_ERROR: '上游业务工具明确报告执行失败，本次未取得可核验的业务结果。',
  HARNESS_MCP_SCHEMA_CHANGED: '业务工具的目录或定义校验未通过；本次未取得可核验的业务结果。具体原因仍需核对。',
};
const upstreamFailureLabels: Record<string, string> = {
  QUERY_NOT_SUPPORTED: '上游不支持本次查询（QUERY_NOT_SUPPORTED）。',
  QUERY_EXECUTION_FAILED: '上游查询执行失败（QUERY_EXECUTION_FAILED）。',
  EXECUTION_FAILED: '上游执行失败（EXECUTION_FAILED）。',
};

function knownNotice(labels: Record<string, string>, key: unknown): string | undefined {
  return typeof key === 'string' && Object.hasOwn(labels, key) ? labels[key] : undefined;
}
/** A notice reports unavailable evidence, never a result card or a verified quantity. */
export function businessNoticesFromEvents(events: StreamEvent[], runId: string, status: RunStatus) {
  if (['cancelling','cancelled','interrupted'].includes(status)) return [];
  const scoped = events.filter(event => event.run_id === runId);
  const terminal = scoped.filter(event => event.type === 'run.completed').sort((a,b)=>a.id-b.id)[0];
  if (terminal && !['succeeded','failed'].includes(String(terminal.data.status))) return [];
  const discarded = new Set(scoped.filter(event => event.type === 'tool.discarded' && typeof event.data.tool_call_id === 'string').map(event => event.data.tool_call_id));
  const seen = new Set<number>();
  const dispatched = new Set(scoped.filter(event => event.type === 'tool.dispatched' && typeof event.data.tool_call_id === 'string').map(event => event.data.tool_call_id));
  // A rejected aggregate is not an unresolved business failure when the
  // same run has a successfully audited, complete paged-list calculation.
  // Preserve the failed tool event in the trace, and match it exactly.
  const recovered=new Set<string>();
  const starts=new Map(scoped.filter(e=>e.type==='tool.started'&&typeof e.data.tool_call_id==='string').map(e=>[e.data.tool_call_id,e]));
  const completions=scoped.filter(e=>e.type==='tool.completed');
  for(const end of completions){
    const p=end.data.paged_count_receipt;
    if(end.data.success!==true||!object(p)||p.kind!=='host_count_from_list_pages'||p.run_id!==runId
      ||p.has_more!==false||typeof p.aggregate_failure_call!=='string'||!Array.isArray(p.page_calls)
      ||p.page_calls.length===0||!parseBusinessResult(end.data.business_result)
      ||new Set(p.page_calls).size!==p.page_calls.length||p.page_calls[p.page_calls.length-1]!==end.data.tool_call_id
      ||discarded.has(end.data.tool_call_id)|| (terminal&&end.id>=terminal.id))continue;
    const failure=completions.find(e=>e.data.tool_call_id===p.aggregate_failure_call && e.data.success===false);
    const start=starts.get(p.aggregate_failure_call);
    if(!failure||!start||failure.id>=end.id||failure.data.tool_name!==end.data.tool_name
      ||!object(failure.data.upstream_error)||failure.data.upstream_error.code!=='QUERY_NOT_SUPPORTED'
      ||!object(start.data.arguments)||start.data.arguments.dataset!==p.dataset)continue;
    if(p.page_calls.every(id=>typeof id==='string'&&!discarded.has(id)&&completions.some(e=>
      e.data.tool_call_id===id&&e.id>failure.id&&e.id<=end.id&&e.data.success===true&&e.data.tool_name===end.data.tool_name
      &&object(starts.get(id)?.data.arguments)&& (starts.get(id)!.data.arguments as Record<string,unknown>).dataset===p.dataset)))
      recovered.add(p.aggregate_failure_call);
  }
  let validationNoticeAdded = false;
  return scoped.filter(event => event.type === 'tool.completed' && (!terminal || event.id < terminal.id)).sort((a,b)=>a.id-b.id).flatMap(event => {
    if (seen.has(event.id) || event.data.subagent_child_id || discarded.has(event.data.tool_call_id)
        || event.data.business_result != null || event.data.count_receipt != null || event.data.matrix_receipt != null) return [];
    seen.add(event.id);
    const absence = event.data.count_receipt_absence;
    if (event.data.success === true && object(absence) && absence.schema_version === 'huawi-count-receipt-absence/v1'
        && absence.status === 'unavailable' && absence.business_result_emitted === false) {
      const detail = knownNotice(countAbsenceLabels, absence.reason);
      if (detail) return [{eventId:event.id, title:'计数暂无法核验', detail:detail + ' 本次没有可核验的计数结果卡。'}];
    }
    if (event.data.success === false) {
      if(typeof event.data.tool_call_id==='string'&&recovered.has(event.data.tool_call_id))return [];
      if (event.data.error_code === 'HARNESS_ARGUMENTS_INVALID' && event.data.error_stage === 'argument_validation'
          && typeof event.data.tool_call_id === 'string' && event.data.tool_call_id
          && typeof event.data.tool_name === 'string' && /^mcp__c[0-9a-f]{32}__(query|describe)$/.test(event.data.tool_name)) {
        if (validationNoticeAdded || dispatched.has(event.data.tool_call_id)) return [];
        validationNoticeAdded = true;
        return [{eventId:event.id, title:'有一次业务请求未发送', detail:'参数格式未通过检查。此请求在提交审批前结束，业务系统未收到该请求。'}];
      }
      let detail = knownNotice(businessFailureLabels, event.data.error_code);
      const upstream = event.data.upstream_error;
      if (event.data.error_code === 'HARNESS_MCP_TOOL_ERROR' && object(upstream)) {
        const reason = knownNotice(upstreamFailureLabels, upstream.code);
        if (reason) {
          detail = reason + '本次未取得可核验的业务结果。';
          const requestId = upstream.request_id;
          if (typeof requestId === 'string' && requestId.length === 36
              && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(requestId)) {
            detail += ' 上游请求号：' + requestId;
          }
        }
      }
      if (detail) return [{eventId:event.id, title:'本次业务查询未完成', detail}];
    }
    return [];
  });
}

export function csvCell(value: unknown): string {
  let text=value===null||value===undefined?'':typeof value==='object'?JSON.stringify(value):String(value);
  // Excel/Sheets formulas must never be executable when a tool returns text.
  if(typeof value!=='number' && (/^[\s\uFEFF]*[=+\-@]/.test(text)||/^[\t\r\n]/.test(text))) text="'"+text;
  return '"'+text.replaceAll('"','""')+'"';
}
const scopeLabel:Record<string,string>={organization:'组织',region:'区域',customer:'客户',status:'状态',date:'日期',date_from:'开始日期',date_to:'结束日期',time_range:'时间范围',timezone:'时区',factory:'工厂',aggregation:'统计口径'};
/** Present source time without converting its zone, precision or date. */
export function displayBusinessTime(value: string | null | undefined) {
  if (!value) return '未提供';
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:\d{2})?$/.exec(value);
  if (!match) return value;
  const [, date, time, zone] = match;
  const zoneLabel = zone === 'Z' ? 'UTC' : zone === '-00:00' ? '时区未明确，-00:00' : zone ? `UTC${zone}` : '';
  return `${date} ${time}${zoneLabel ? `（${zoneLabel}）` : ''}`;
}
export function resultCSV(result: BusinessResult, runId: string, eventId: number, answerIncomplete = false) {
  const meta:unknown[][]=[['结果',result.title],['任务编号',runId],['结果事件',eventId],...(answerIncomplete?[['回答状态','业务数据已返回，回答未完成']]:[]),['数据性质',result.synthetic===true?'非生产数据':result.synthetic===false?'数据源标记为非合成':'工具未说明'],['数据时间',result.data_time||'未提供'],['导出范围','仅当前已返回的结果，不代表未取回的明细'],['已返回行数',result.rows.length],['数据源报告总行数',result.total_rows??'未提供'],['覆盖情况',result.truncated?'已截取':result.complete===true?'数据源标记为完整':result.complete===false?'部分结果':'完整性未说明'],...Object.entries(result.scope||{}).map(([k,v])=>[scopeLabel[k]||k,v]),...result.warnings.map(w=>['提示',w]),...(result.source_ids||[]).map(id=>['来源 ID',id]),[],result.columns.map(c=>c.label+(c.unit?`（${c.unit}）`:'')),...result.rows.map(row=>result.columns.map(c=>row[c.key]))];
  return '\uFEFF'+meta.map(row=>row.map(csvCell).join(',')).join('\r\n');
}
/** Preview returned fields only; never calculate a total from a partial result. */
export function objectPreview(result: BusinessResult, row: Record<string, Cell>, index: number) {
  const identity = result.columns.find(column => typeof row[column.key] === 'string' && row[column.key] !== '')
    || result.columns.find(column => /^(id|.*_id|code|.*编号)$/i.test(column.key) && row[column.key] !== null);
  return { title: identity ? `${identity.label}：${displayBusinessCell(row[identity.key],identity)}` : `结果 ${index + 1}`,
    fields: result.columns.filter(column => column.key !== identity?.key) };
}
/** A presentation preference only: never changes the result, aggregation, or export. */
function requestedMetricKey(columns: ResultColumn[], question: string): string | undefined {
  // Undefined means no field was named; an empty key means several fields matched.
  const normalize = (text: string) => text.toLocaleLowerCase().replace(/\s+/g, '');
  const text = normalize(question);
  const mentions = (label: string) => (label.length > 1 || /^[a-z]$/.test(label)) && text.split(/[，,。；;！？!?]/).some(clause => {
    for (let index=clause.indexOf(label);index>=0;index=clause.indexOf(label,index+label.length)) {
      if (/^[a-z0-9_]+$/.test(label) && (/[a-z0-9_]/.test(clause[index-1] || '') || /[a-z0-9_]/.test(clause[index+label.length] || ''))) continue;
      const before=clause.slice(0,index).split(/只看|只查|只要|而是|改为|改看|请看/).at(-1) || '';
      const after=clause.slice(index+label.length);
      if (/不需要|无需|不要|不用|不看|不查|不显示|不展示|不统计|忽略|排除|别看|别查/.test(before)) continue;
      if (/^(?:的)?(?:升序|降序|倒序|排序|大小排列|从高到低|从低到高|从大到小|从小到大)/.test(after)) continue;
      if (/(?:排序|升序|降序)(?:按|用|依据|使用)?$/.test(before)) continue;
      return true;
    }
    return false;
  });
  // Infer only an explicit quantity question using a returned unit. Keep
  // negation/sorting checks, and never pick between columns sharing that unit.
  const unitPhrases=[...new Set(columns.flatMap(column=>column.unit?.trim()?['多少','几'].map(prefix=>prefix+normalize(column.unit!)):[]))].filter(mentions);
  const exactUnitPhrases=unitPhrases.filter(phrase=>!unitPhrases.some(other=>other!==phrase&&other.startsWith(phrase)));
  const unitCandidates=columns.filter(column=>column.unit?.trim()&&['多少','几'].some(prefix=>exactUnitPhrases.includes(prefix+normalize(column.unit!))));
  const labeled = columns.map(column => ({ column, label: normalize(column.label).replace(/[（(][^）)]*[）)]/g, '') }));
  const matches = labeled.flatMap(({column, label}) =>
    [...new Set([label, normalize(column.key)])].filter(mentions).map(name => ({column, label: name})));
  const specific = matches.filter(item => !matches.some(other => other !== item && other.label.length > item.label.length && other.label.includes(item.label)));
  if (specific.length) {
    const unique = [...new Set(specific.map(item => item.column))];
    const selected = unique.length === 1 ? unique[0] : undefined;
    const asksOtherUnit=selected&&unitCandidates.some(column=>normalize(column.unit||'')!==normalize(selected.unit||''));
    return selected && !asksOtherUnit ? selected.key : '';
  }
  // A shorter, explicit metric term may identify a longer returned label, but
  // never choose between two monetary/quantity fields on the user's behalf.
  const terms=['金额','数量','记录数'].filter(mentions);
  const candidates=[...new Set([...labeled.filter(({label})=>terms.some(term=>label.includes(term))).map(({column})=>column),...unitCandidates])];
  if (!candidates.length) return undefined;
  return candidates.length === 1 ? candidates[0].key : '';
}
export function preferredChartMetric(columns: ResultColumn[], question = '') {
  return requestedMetricKey(columns, question) || columns[0]?.key || '';
}
export function questionForRun(messages: Message[], runId: string) {
  for (let index=messages.length-1;index>=0;index--) {
    if (messages[index].role==='user'&&messages[index].run_id===runId) return messages[index].text;
  }
  return '';
}
const chartRowLimit=20;
const chartGroupLabel=(value: Cell | undefined, column: ResultColumn | undefined) => {
  if (value===null||value===undefined) return '未提供';
  if (typeof value==='string') return value===''?'（空文本）':value;
  return displayBusinessCell(value,column);
};
/** Chart only the selected metric's actual numeric cells, in returned row order. */
export function chartSeries(result: BusinessResult, metricKey: string, grouping: string | readonly string[]) {
  const metricColumn=result.columns.find(column=>column.key===metricKey);
  const keys = typeof grouping === 'string' ? [grouping] : grouping;
  const dimensions = keys.flatMap(key => result.columns.filter(column => column.key === key));
  const invalidValue = result.rows.some(row => {
    const value = row[metricKey];
    return value != null && (typeof value !== 'number' || !Number.isFinite(value) || value < 0);
  });
  if (!metricColumn || !keys.length || dimensions.length !== keys.length || keys.includes(metricKey)
    || identifierColumn(metricKey) || invalidValue) {
    return {points: [] as {index: number; label: string; value: number}[], usable: 0, missing: 0,
      omitted: 0, zero: 0, max: 0, cap: chartRowLimit};
  }
  const usable:{index:number;value:number}[]=[];let missing=0;
  result.rows.forEach((row,index)=>{
    const value=row[metricKey];
    if(typeof value==='number'&&Number.isFinite(value)) usable.push({index,value}); else missing+=1;
  });
  const points = usable.slice(0, chartRowLimit).map(({index, value}) => {
    const label = dimensions.map(column => {
      const cell = chartGroupLabel(result.rows[index][column.key], column);
      return dimensions.length === 1 ? cell : `${column.label}：${cell}`;
    }).join(' · ');
    return {index, label, value};
  });
  return {points,usable:usable.length,missing,omitted:usable.length-points.length,zero:usable.filter(item=>item.value===0).length,max:Math.max(0,...points.map(point=>point.value)),cap:chartRowLimit};
}
/** Present only already-returned values; nulls stay missing instead of becoming zero. */
export function BusinessResultChart({result, metric, label, style = 'bar'}: {
  result: BusinessResult; metric: string; label: string | readonly string[]; style?: ComparisonStyle;
}) {
  const metricColumn = result.columns.find(column => column.key === metric);
  const units = unitContext(result, metricColumn);
  if (result.rows.some(row => typeof row[metric] === 'number' && Number(row[metric]) < 0)) {
    return <p className="br-empty" role="status">该指标包含负值，请在原表核对数值。</p>;
  }
  if (!units.comparable) return <p className="br-empty" role="status">返回行的币种或计量单位不一致或未提供，请按原表核对。</p>;
  const series=chartSeries(result,metric,label);
  const groupKeys = typeof label === 'string' ? [label] : label;
  if (style === 'line' && series.points.length >= 2 && !canShowDateTrend(result, groupKeys, series)) {
    return <p className="br-empty" role="status">当前分组无法绘制日期折线图，请选择其他图形或核对原表。</p>;
  }
  const coverage=result.truncated?'结果已截取':result.complete===true?'数据源标记为完整':result.complete===false?'部分结果':'完整性未说明';
  const countText=series.points.length<2
    ? `可用数值 ${series.usable} 条，不足 2 条，未绘制图表`
    : series.omitted>0
      ? `可用数值 ${series.usable} 条，仅显示前 ${series.points.length} 条（显示上限 ${series.cap} 条），另有 ${series.omitted} 条可用数值未显示`
      : `可用数值 ${series.usable} 条，全部显示`;
  const caption=[`${metricColumn?.label||'指标'}${metricColumn?.unit?`（${metricColumn.unit}）`:''}`,...units.labels,'零起点','仅按当前已返回结果绘制，按返回顺序，不重新聚合，不代表业务总量',countText,series.missing>0?`${series.missing} 行该指标为空或未提供数值，未按零绘制`:'',series.zero>0?`可用数值中零值 ${series.zero} 条`:'',`覆盖状态：${coverage}`].filter(Boolean).join(' · ');
  let plot;
  if (series.points.length < 2) {
    plot = <p className="br-empty" role="status">当前指标可用数值不足 2 条，未绘制图表。请选择其他指标或在表格中查看。</p>;
  } else if (style === 'line' && metricColumn) {
    plot = <BusinessTrendChart result={result} groupKeys={groupKeys} series={series} metricColumn={metricColumn}/>;
  } else if (style === 'column') {
    plot = <BusinessColumns points={series.points} metricColumn={metricColumn}/>;
  } else {
    plot = series.points.map(point => <div className="br-bar-row" key={point.index}>
      <span title={point.label}>{point.label}</span>
      <div className="br-bar-track"><div style={{width: `${series.max ? point.value / series.max * 100 : 0}%`}}/></div>
      <strong>{displayBusinessCell(point.value, metricColumn)}</strong>
    </div>);
  }
  return <><p className="br-chart-caption">{caption}</p>{plot}</>;
}
export function BusinessResultCard({result, runId, eventId, question = '', answerIncomplete = false, pageLabel, dashboard = false, groupBy, requestedChart, requestedShare = false, share, categoryCounts, suppressChart = false, preferTable = false, requestEvidence}: {
  result: BusinessResult; runId: string; eventId: number; question?: string; answerIncomplete?: boolean; pageLabel?: string;
  dashboard?: boolean; groupBy?: string[]; requestedChart?: ComparisonStyle | 'auto'; requestedShare?: boolean; share?: GroupCounts; categoryCounts?: GroupCounts; suppressChart?: boolean; preferTable?: boolean;
  requestEvidence?: RequestEvidence;
}) {
  const measureColumns = result.columns.filter(column => !identifierColumn(column.key) && !groupBy?.includes(column.key));
  const numeric = measureColumns.filter(column => (column.type === 'number' || result.rows.some(row => typeof row[column.key] === 'number'))
    && result.rows.every(row => row[column.key] === null || typeof row[column.key] === 'number'));
  // A canonical card has no host-bound group keys. Its numeric columns may
  // include dimensions (e.g. quarter); scalar type alone cannot define a measure.
  const chartMetrics = groupBy ? numeric : numeric.filter(column =>
    column.unit?.trim() || unitContext(result, column).labels.length > 0);
  const requestedMetric = requestedMetricKey(measureColumns, question);
  const labels=result.columns.filter(c=>result.rows.some(r=>typeof r[c.key]==='string'));
  const [selectedView, setView] = useState<'objects' | 'table' | 'chart'>();
  const [chosenStyle, setChartStyle] = useState<ComparisonStyle>();
  const chartStyle = chosenStyle ?? (requestedChart === 'auto' ? 'bar' : requestedChart) ?? 'bar';
  const [visibleObjects,setVisibleObjects]=useState(6);const [visibleTableRows,setVisibleTableRows]=useState(20);
  const [selectedMetric, setMetric] = useState<string>();
  const [selectedLabel, setLabel] = useState<string>();
  const metric = selectedMetric ?? requestedMetric ?? chartMetrics[0]?.key ?? numeric[0]?.key ?? '';
  const selectedColumn = result.columns.find(column => column.key === metric);
  const emptyMetric = !!selectedColumn && result.rows.every(row => row[metric] === null);
  const metricOptions = selectedColumn && !chartMetrics.includes(selectedColumn)
    ? [selectedColumn, ...chartMetrics] : chartMetrics;
  const label = selectedLabel ?? labels[0]?.key ?? '';
  const [source,setSource]=useState<string|null>(null);const [notice,setNotice]=useState('');
  // Do not silently replace the requested metric when it has sparse values.
  // Keep the chart selector available if another returned metric can be plotted.
  const grouping = groupBy ?? label;
  const units = unitContext(result, selectedColumn);
  const completeLabel = !!groupBy || new Set(result.rows.map(row => row[label])).size === result.rows.length;
  const canChart = completeLabel && chartMetrics.some(column => unitContext(result, column).comparable && chartSeries(result, column.key, grouping).usable >= 2);
  const dimensionKeys = typeof grouping === 'string' ? [grouping] : grouping;
  const canTrend = canChart && canShowDateTrend(result, dimensionKeys, chartSeries(result, metric, grouping));
  const compactView = result.rows.length === 1 ? 'objects' : 'table';
  const onlyOneMeasure = chartMetrics.length === 1 && numeric.length === 1;
  const namedOrUnambiguous = !!groupBy || !!requestedMetric || !!selectedMetric || onlyOneMeasure;
  const safeMetric = !!selectedColumn && (emptyMetric || chartMetrics.includes(selectedColumn));
  const mayPlot = requestedShare ? !!share : !!categoryCounts || safeMetric && namedOrUnambiguous && units.comparable && canChart;
  const readyToPlot = !suppressChart && mayPlot && (chartStyle !== 'line' || canTrend);
  const defaultView = preferTable ? 'table' : categoryCounts ? 'chart' : requestedShare ? (readyToPlot ? 'chart' : 'table') : dashboard || requestedChart ? (readyToPlot ? 'chart' : compactView) : 'objects';
  const view = selectedView === 'chart' && !mayPlot ? 'table' : selectedView ?? defaultView;
  const scope=Object.entries(result.scope||{});
  const timeScope=scope.filter(([key])=>['date','date_from','date_to','time_range'].includes(key));
  const objectScope=['organization','region','customer','status','factory'].flatMap(key=>scope.filter(([field])=>field===key)).slice(0,2);
  const primaryScope=[...objectScope,...timeScope];
  const scopeText=(value:unknown)=>value===null||value===undefined?'未提供':typeof value==='object'?JSON.stringify(value):String(value);
  const field=(column:ResultColumn,row:Record<string,Cell>)=><div key={column.key}><dt>{column.label}{column.unit&&<small> · {column.unit}</small>}</dt><dd className={typeof row[column.key]==='number'?'br-number':''}>{displayBusinessCell(row[column.key],column)}</dd></div>;
  const download=()=>{const blob=new Blob([resultCSV(result,runId,eventId,answerIncomplete)],{type:'text/csv;charset=utf-8;'});const href=URL.createObjectURL(blob);const a=document.createElement('a');a.href=href;a.download=`业务结果-${runId.replace(/[^A-Za-z0-9_-]/g,'').slice(0,50)}-${eventId}.csv`;a.click();setTimeout(()=>URL.revokeObjectURL(href),1000);setNotice('已生成 CSV，包含查询范围与单位。CSV 不保存列类型；编号、日期等列请按文本导入。');};
  const downloadXLSX=()=>{const blob=new Blob([businessResultXLSX(result,runId,eventId,answerIncomplete)],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});const href=URL.createObjectURL(blob);const a=document.createElement('a');a.href=href;a.download=`业务结果-${runId.replace(/[^A-Za-z0-9_-]/g,'').slice(0,50)}-${eventId}.xlsx`;a.click();setTimeout(()=>URL.revokeObjectURL(href),1000);setNotice('已生成 Excel，数值列保留数值类型，空值保持为空，编号按文本保存。');};
  return <section className="business-result br-object-result" aria-label={result.title}>
    <header className="business-result-heading"><div><span className="br-eyebrow"><Database size={14}/>业务查询结果</span><h3>{result.title}</h3></div>{result.synthetic===true&&<span className="br-synthetic">非生产数据</span>}</header>
    {answerIncomplete&&<div className="br-warnings" role="status"><p><strong>业务数据已返回，回答未完成。</strong> 可核对下方数据与来源，或导出当前结果。</p></div>}
    {!!primaryScope.length&&<div className="br-condition-tags" aria-label="主要查询条件">{primaryScope.map(([key,value])=><span key={key}><small>{scopeLabel[key]||key}</small>{scopeText(value)}</span>)}</div>}
    {result.summary&&<p className="br-summary">{result.summary}</p>}
    <p className="br-coverage">{pageLabel && <>{pageLabel} · </>}已返回 {result.rows.length} 行{result.total_rows!==null?` · 数据源报告共 ${result.total_rows} 行`:' · 结果总行数未提供'} · {result.truncated?'结果已截取':result.complete===true?'数据源标记为完整':result.complete===false?'部分结果':'完整性未说明'}</p>
    {!!result.warnings.length && (view==='chart'
      ? <details className="br-share-notes"><summary>查看数据源的查询说明（{result.warnings.length}）</summary><div className="br-warnings">{result.warnings.map((w,i)=><p key={i}>{w}</p>)}</div></details>
      : <div className="br-warnings">{result.warnings.map((w,i)=><p key={i}>{w}</p>)}</div>)}
    {requestedShare && !share && !preferTable && !suppressChart && result.rows.length>0 && <p className="br-coverage">当前回执不能核实可绘制的构成。环形图需要同一次查询的一组或多组记录数，最多 12 组，合计须大于零。请按原表核对。</p>}
    {!requestedShare && !suppressChart && (dashboard || requestedChart) && (!mayPlot || (chartStyle === 'line' && !canTrend)) && result.rows.length > 1 && <p className="br-coverage">{
      selectedColumn && !units.comparable ? '返回行的币种或计量单位不一致或未提供，请按原表核对。'
      : groupBy?.length === 0 || !completeLabel || !namedOrUnambiguous ? '这份回执未提供完整分组列，显示原表。'
      : requestedMetric && !safeMetric ? `所选字段 ${selectedColumn?.label || requestedMetric} 无法作为可比较的数值指标，显示原表。`
      : chartStyle === 'line' && !canTrend ? '折线图需要按日期递增的单一分组和至少两个有效数值，请核对原表。'
      : '当前结果缺少可比较的分组或数值，显示原表。'
    }</p>}
    <div className="br-toolbar"><div className="br-tabs" aria-label="结果视图"><button type="button" aria-pressed={view==='objects'} onClick={()=>setView('objects')}><LayoutList size={15}/>摘要</button><button type="button" aria-pressed={view==='table'} onClick={()=>setView('table')}><Table2 size={15}/>表格</button>{mayPlot&&<button type="button" aria-pressed={view==='chart'} onClick={()=>setView('chart')}><BarChart3 size={15}/>图表</button>}</div><button type="button" className="br-export" title="下载当前结果CSV，编号类字段请按文本导入" onClick={download}><Download size={15}/>导出当前结果 CSV</button><button type="button" className="br-export" title="下载当前结果Excel，数值保持数值类型，编号按文本保存" onClick={downloadXLSX}><Download size={15}/>导出当前结果 Excel</button></div>
    {!result.rows.length?<p className="br-empty">本次查询未返回记录。请核对下方查询范围与依据，调整条件后重新查询。</p>:view==='objects'?<>
      <div className={`br-objects${result.rows.length===1?' br-single-object':''}`}>{result.rows.slice(0,visibleObjects).map((row,index)=>{
        const preview=objectPreview(result,row,index);
        return <article className="br-object" key={index}><h4>{preview.title}</h4><dl className="br-object-fields">{preview.fields.slice(0,3).map(column=>field(column,row))}</dl>{preview.fields.length>3&&<details className="br-field-details"><summary>查看全部 {result.columns.length} 个字段<ChevronDown size={14}/></summary><dl className="br-object-fields">{result.columns.map(column=>field(column,row))}</dl></details>}</article>;
      })}</div>
      {result.rows.length>visibleObjects&&<div className="br-more"><span>已显示 {visibleObjects} / {result.rows.length} 行已返回结果</span><button type="button" onClick={()=>setVisibleObjects(count=>count+6)}>再显示 {Math.min(6,result.rows.length-visibleObjects)} 行<ChevronDown size={14}/></button></div>}
    </>:view==='table'?<><div className="br-table-scroll" tabIndex={0} aria-label="业务结果表格，可横向滚动"><table><thead><tr>{result.columns.map(c=><th key={c.key} scope="col">{c.label}{c.unit&&<small>（{c.unit}）</small>}</th>)}</tr></thead><tbody>{result.rows.slice(0,visibleTableRows).map((row,i)=><tr key={i}>{result.columns.map(c=><td key={c.key} className={typeof row[c.key]==='number'?'br-number':''}>{displayBusinessCell(row[c.key],c)}</td>)}</tr>)}</tbody></table></div>{result.rows.length>visibleTableRows&&<div className="br-more"><span>已显示 {visibleTableRows} / {result.rows.length} 行已返回结果</span><button type="button" onClick={()=>setVisibleTableRows(count=>count+20)}>再显示 {Math.min(20,result.rows.length-visibleTableRows)} 行<ChevronDown size={14}/></button></div>}</>:categoryCounts ? <BusinessCategoryCounts data={categoryCounts}/> : requestedShare && share ? <BusinessShareChart data={share}/> : <div className="br-chart"><div className="br-chart-options">{groupBy ? <span className="br-fixed-group">分组 · {groupBy.map(key => result.columns.find(column => column.key === key)?.label).join(' / ')}</span> : <label>分组<select aria-label="图表分组" value={label} onChange={e=>setLabel(e.target.value)}>{labels.map(c=><option value={c.key} key={c.key}>{c.label}</option>)}</select></label>}<label>指标<select aria-label="图表指标" value={metric} onChange={e=>setMetric(e.target.value)}>{metricOptions.map(c=><option value={c.key} key={c.key}>{c.label}{c.unit?`（${c.unit}）`:''}</option>)}</select></label>
      <label>图形<select aria-label="图表类型" value={chartStyle} onChange={e => setChartStyle(e.target.value as ComparisonStyle)}>
        <option value="bar">条形图</option><option value="column">柱状图</option>
        {(canTrend || chartStyle === 'line') && <option value="line" disabled={!canTrend}>日期折线图</option>}
      </select></label>
    </div><BusinessResultChart result={result} metric={metric} label={grouping} style={chartStyle}/></div>}
    <details className="br-evidence" open={!result.rows.length || undefined}><summary><span><Database size={15}/>查询范围与依据{result.source_ids?.length?` · ${result.source_ids.length}`:''}</span><ChevronDown size={15}/></summary><div className="br-evidence-body"><dl className="br-evidence-scope">{requestEvidence && queryEvidenceFields(requestEvidence).map(([label, value]) =>
      <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
    )}{scope.map(([key,value])=><div key={key}><dt>{scopeLabel[key]||key}</dt><dd>{scopeText(value)}</dd></div>)}<div><dt>数据时间</dt><dd title={result.data_time||undefined}>{displayBusinessTime(result.data_time)}</dd></div></dl><div className="br-source-actions">{result.source_ids?.length?result.source_ids.map((id,i)=><button type="button" key={id} onClick={()=>setSource(id)}><Database size={14}/>查看依据 {i+1}</button>):<span>本次结果未提供来源详情。</span>}</div><p>仅展示本次返回的数据。摘要、表格、图表和导出使用同一份结果。</p></div></details>
    <footer className="br-footer"><span>结果编号 {eventId} · {pageLabel ? '本次工具回执' : '当前结果版本'}</span><span title={result.data_time||undefined}>数据时间：{displayBusinessTime(result.data_time)}</span></footer>
    {notice&&<p className="br-coverage" role="status">{notice}</p>}{source&&<SourceDialog id={source} onClose={()=>setSource(null)}/>}
  </section>;
}

function BusinessResults({events,runId,status,question=''}:{events:StreamEvent[];runId:string;status:RunStatus;question?:string}) {
  const results=useMemo(()=>resultsFromEvents(events,runId,status),[events,runId,status]);
  const pageLabels=useMemo(()=>matrixPageLabels(events,runId,results),[events,runId,results]);
  const answerIncomplete=status==='failed'||events.some(event=>event.run_id===runId&&event.type==='run.completed'&&event.data.status==='failed');
  const notices=useMemo(()=>businessNoticesFromEvents(events,runId,status),[events,runId,status]);
  const descriptions = useMemo(() => datasetDescriptionsFromEvents(events, runId, status), [events, runId, status]);
  if (!results.length && !notices.length && !descriptions.length) return null;
  const fields=descriptions.map(description => <DatasetDescription key={'description-' + description.eventId} description={description}/>);
  return <div id={'business-results-'+runId}>
    {!results.length && fields}
    {notices.map(notice => <section key={`notice-${notice.eventId}`} className="br-business-notice" role="status" aria-label={notice.title}><strong>{notice.title}</strong><p>{notice.detail}</p><small>工具事件 {notice.eventId} · 未核验不代表数量为零。</small></section>)}
    {results.length > 0 && <RunResultViews key={runId} runId={runId} events={events} results={results} pageLabels={pageLabels} question={question} answerIncomplete={answerIncomplete}/>}
    {results.length>0 && descriptions.length>0 && <details className="query-process"><summary>查看数据字段说明</summary>{fields}</details>}
  </div>;
}

function RunResultViews({runId, events, results, pageLabels, question, answerIncomplete}: {
  runId: string; events: StreamEvent[]; results: ReturnType<typeof resultsFromEvents>; pageLabels: Map<number, string>; question: string; answerIncomplete: boolean;
}) {
  const [selectedDashboard, setDashboard] = useState<boolean>();
  const display = requestedDisplay(question);
  const dashboard = selectedDashboard ?? display.dashboard;
  const wantsShare = display.chart === 'donut' && !display.table && !display.suppressChart;
  const countView = wantsShare ? 'share' : display.categoryCounts ? 'categories' : undefined;
  const counts = useMemo(() => countView ? groupCountResults(events,runId,results,countView) : new Map<number,GroupCounts>(),[countView,events,runId,results]);
  const board = useMemo(()=>settledDashboard(events,runId),[events,runId]);
  const showBoard = dashboard && !!board;
  const queryEvidence = useMemo(() => queryEvidenceByEvent(events, runId, results), [events, runId, results]);
  const cards = results.map(({event, result}) => <BusinessResultCard key={event.id} requestEvidence={queryEvidence.get(event.id)}
    result={result} runId={runId} eventId={event.id} pageLabel={pageLabels.get(event.id)} question={question} answerIncomplete={answerIncomplete}
    dashboard={dashboard} requestedChart={display.chart==='donut'?undefined:display.chart} requestedShare={wantsShare} share={wantsShare ? counts.get(event.id) : undefined} categoryCounts={display.categoryCounts ? counts.get(event.id) : undefined} suppressChart={display.suppressChart} preferTable={display.table || (display.categoryCounts && !counts.has(event.id) && !!receiptGrouping(event.data.matrix_receipt,result.columns))} groupBy={receiptGrouping(event.data.matrix_receipt, result.columns)}/>);
  const views = <>
    <div className="br-view-controls">
      {dashboard && display.dashboard && !board && <p className="br-coverage">看板需要至少两项分别有查询回执的已结算计数。以下为本次返回的结果。</p>}
      <button type="button" aria-pressed={dashboard} onClick={() => setDashboard(!dashboard)}>
        {dashboard ? '返回结果列表' : board ? '查看看板' : '并排查看结果'}
      </button>
    </div>
    {showBoard && <PrivateMetricDashboard board={board} question={question}/>}
    {showBoard ? <details><summary>查看原始查询结果</summary>{cards}</details>
      : dashboard ? <section className="br-dashboard" aria-label="查询结果列表">{cards}</section> : cards}
  </>;
  return !dashboard && !answerIncomplete && display.chart==='auto'
    ? <MetricComparison events={events} runId={runId}>{views}</MetricComparison> : views;
}
export default memo(BusinessResults);
