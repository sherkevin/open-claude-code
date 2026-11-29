import { memo, useMemo, useState } from 'react';
import { BarChart3, ChevronDown, Database, Download, LayoutList, Table2 } from 'lucide-react';
import type { Message, RunStatus, StreamEvent } from './types';
import { SourceDialog } from './Sources';
import './business-result.css';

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
// Display known monetary units consistently, without converting cents or rounding
// away a source's finer precision. CSV retains the exact returned scalar values.
const moneyNumberFormat=new Intl.NumberFormat('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:20});
const preciseNumberFormat=new Intl.NumberFormat('zh-CN',{maximumSignificantDigits:21});
export const displayBusinessCell=(v:Cell,column?:ResultColumn)=>{
  if(v===null)return '—';
  if(typeof v==='boolean')return v?'是':'否';
  if(typeof v!=='number')return v;
  if(v!==0&&Math.abs(v)<0.000001)return String(v);
  const monetary=/^(CNY|RMB|USD|EUR|GBP|HKD|人民币|元|美元|欧元|英镑|港元|港币|¥|￥|\$|€|£)$/i.test(column?.unit?.trim()||'');
  return (monetary?moneyNumberFormat:preciseNumberFormat).format(v);
};
/** Preview returned fields only; never calculate a total from a partial result. */
export function objectPreview(result: BusinessResult, row: Record<string, Cell>, index: number) {
  const identity = result.columns.find(column => typeof row[column.key] === 'string' && row[column.key] !== '')
    || result.columns.find(column => /^(id|.*_id|code|.*编号)$/i.test(column.key) && row[column.key] !== null);
  return { title: identity ? `${identity.label}：${displayBusinessCell(row[identity.key],identity)}` : `结果 ${index + 1}`,
    fields: result.columns.filter(column => column.key !== identity?.key) };
}
/** A presentation preference only: never changes the result, aggregation, or export. */
export function preferredChartMetric(columns: ResultColumn[], question = '') {
  const normalize = (text: string) => text.toLocaleLowerCase().replace(/\s+/g, '');
  const text = normalize(question);
  const mentions = (label: string) => label.length > 1 && text.split(/[，,。；;！？!?]/).some(clause => {
    for (let index=clause.indexOf(label);index>=0;index=clause.indexOf(label,index+label.length)) {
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
  const matches = labeled.filter(({ label }) => mentions(label));
  const specific = matches.filter(item => !matches.some(other => other !== item && other.label.length > item.label.length && other.label.includes(item.label)));
  if (specific.length) {
    const selected=specific.length===1?specific[0].column:undefined;
    const asksOtherUnit=selected&&unitCandidates.some(column=>normalize(column.unit||'')!==normalize(selected.unit||''));
    return (selected&&!asksOtherUnit?selected:columns[0])?.key || '';
  }
  // A shorter, explicit metric term may identify a longer returned label, but
  // never choose between two monetary/quantity fields on the user's behalf.
  const terms=['金额','数量','记录数'].filter(mentions);
  const candidates=[...new Set([...labeled.filter(({label})=>terms.some(term=>label.includes(term))).map(({column})=>column),...unitCandidates])];
  return (candidates.length===1?candidates[0]:columns[0])?.key || '';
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
export function chartSeries(result: BusinessResult, metricKey: string, labelKey: string) {
  const metricColumn=result.columns.find(column=>column.key===metricKey);
  const labelColumn=result.columns.find(column=>column.key===labelKey);
  if(!metricColumn||!labelColumn||metricKey===labelKey||/^(id|.*_id|code|.*编号)$/i.test(metricKey)||result.rows.some(row=>row[metricKey]!==null&&row[metricKey]!==undefined&&(typeof row[metricKey]!=='number'||!Number.isFinite(row[metricKey])||Number(row[metricKey])<0))) return {points:[] as {index:number;label:string;value:number}[],usable:0,missing:0,omitted:0,zero:0,max:0,cap:chartRowLimit};
  const usable:{index:number;value:number}[]=[];let missing=0;
  result.rows.forEach((row,index)=>{
    const value=row[metricKey];
    if(typeof value==='number'&&Number.isFinite(value)) usable.push({index,value}); else missing+=1;
  });
  const points=usable.slice(0,chartRowLimit).map(({index,value})=>({index,label:chartGroupLabel(result.rows[index][labelKey],labelColumn),value}));
  return {points,usable:usable.length,missing,omitted:usable.length-points.length,zero:usable.filter(item=>item.value===0).length,max:Math.max(0,...points.map(point=>point.value)),cap:chartRowLimit};
}
/** Present only already-returned values; nulls stay missing instead of becoming zero. */
export function BusinessResultChart({result,metric,label}:{result:BusinessResult;metric:string;label:string}) {
  const series=chartSeries(result,metric,label);
  const metricColumn=result.columns.find(column=>column.key===metric);
  const coverage=result.truncated?'结果已截取':result.complete===true?'数据源标记为完整':result.complete===false?'部分结果':'完整性未说明';
  const countText=series.points.length<2
    ? `可用数值 ${series.usable} 条，不足 2 条，未绘制图表`
    : series.omitted>0
      ? `可用数值 ${series.usable} 条，仅显示前 ${series.points.length} 条（显示上限 ${series.cap} 条），另有 ${series.omitted} 条可用数值未显示`
      : `可用数值 ${series.usable} 条，全部显示`;
  const caption=[`${metricColumn?.label||'指标'}${metricColumn?.unit?`（${metricColumn.unit}）`:''}`,'零起点','仅按当前已返回结果绘制，按返回顺序，不重新聚合，不代表业务总量',countText,series.missing>0?`${series.missing} 行该指标为空或未提供数值，未按零绘制`:'',series.zero>0?`可用数值中零值 ${series.zero} 条`:'',`覆盖状态：${coverage}`].filter(Boolean).join(' · ');
  return <>
    <p className="br-chart-caption">{caption}</p>
    {series.points.length<2
      ? <p className="br-empty" role="status">当前指标可用数值不足 2 条，未绘制图表。请选择其他指标或在表格中查看。</p>
      : series.points.map(point=><div className="br-bar-row" key={point.index}><span title={point.label}>{point.label}</span><div className="br-bar-track"><div style={{width:`${series.max>0?point.value/series.max*100:0}%`}}/></div><strong>{displayBusinessCell(point.value,metricColumn)}</strong></div>)}
  </>;
}
export function BusinessResultCard({result,runId,eventId,question='',answerIncomplete=false}:{result:BusinessResult;runId:string;eventId:number;question?:string;answerIncomplete?:boolean}) {
  const numeric=result.columns.filter(c=>!/^(id|.*_id|code|.*编号)$/i.test(c.key)&&result.rows.some(r=>typeof r[c.key]==='number')&&result.rows.every(r=>r[c.key]===null||(typeof r[c.key]==='number'&&Number(r[c.key])>=0)));
  const labels=result.columns.filter(c=>result.rows.some(r=>typeof r[c.key]==='string'));
  const [view,setView]=useState<'objects'|'table'|'chart'>('objects');
  const [visibleObjects,setVisibleObjects]=useState(6);const [visibleTableRows,setVisibleTableRows]=useState(20);
  const [metric,setMetric]=useState(()=>preferredChartMetric(numeric,question));const [label,setLabel]=useState(labels[0]?.key||'');
  const [source,setSource]=useState<string|null>(null);const [notice,setNotice]=useState('');
  // Do not silently replace the requested metric when it has sparse values.
  // Keep the chart selector available if another returned metric can be plotted.
  const canChart=labels.length>0&&numeric.some(column=>chartSeries(result,column.key,label).usable>=2);
  const scope=Object.entries(result.scope||{});
  const timeScope=scope.filter(([key])=>['date','date_from','date_to','time_range'].includes(key));
  const objectScope=['organization','region','customer','status','factory'].flatMap(key=>scope.filter(([field])=>field===key)).slice(0,2);
  const primaryScope=[...objectScope,...timeScope];
  const scopeText=(value:unknown)=>value===null||value===undefined?'未提供':typeof value==='object'?JSON.stringify(value):String(value);
  const field=(column:ResultColumn,row:Record<string,Cell>)=><div key={column.key}><dt>{column.label}{column.unit&&<small> · {column.unit}</small>}</dt><dd className={typeof row[column.key]==='number'?'br-number':''}>{displayBusinessCell(row[column.key],column)}</dd></div>;
  const download=()=>{const blob=new Blob([resultCSV(result,runId,eventId,answerIncomplete)],{type:'text/csv;charset=utf-8;'});const href=URL.createObjectURL(blob);const a=document.createElement('a');a.href=href;a.download=`业务结果-${runId.replace(/[^A-Za-z0-9_-]/g,'').slice(0,50)}-${eventId}.csv`;a.click();setTimeout(()=>URL.revokeObjectURL(href),1000);setNotice('已生成 CSV，包含查询范围与单位。CSV 不保存列类型；编号、日期等列请按文本导入。');};
  return <section className="business-result br-object-result" aria-label={result.title}>
    <header className="business-result-heading"><div><span className="br-eyebrow"><Database size={14}/>业务查询结果</span><h3>{result.title}</h3></div>{result.synthetic===true&&<span className="br-synthetic">非生产数据</span>}</header>
    {answerIncomplete&&<div className="br-warnings" role="status"><p><strong>业务数据已返回，回答未完成。</strong> 可核对下方数据与来源，或导出当前结果。</p></div>}
    {!!primaryScope.length&&<div className="br-condition-tags" aria-label="主要查询条件">{primaryScope.map(([key,value])=><span key={key}><small>{scopeLabel[key]||key}</small>{scopeText(value)}</span>)}</div>}
    {result.summary&&<p className="br-summary">{result.summary}</p>}
    <p className="br-coverage">已返回 {result.rows.length} 行{result.total_rows!==null?` · 数据源报告共 ${result.total_rows} 行`:' · 结果总行数未提供'} · {result.truncated?'结果已截取':result.complete===true?'数据源标记为完整':result.complete===false?'部分结果':'完整性未说明'}</p>
    {!!result.warnings.length&&<div className="br-warnings">{result.warnings.map((w,i)=><p key={i}>{w}</p>)}</div>}
    <div className="br-toolbar"><div className="br-tabs" aria-label="结果视图"><button type="button" aria-pressed={view==='objects'} onClick={()=>setView('objects')}><LayoutList size={15}/>摘要</button><button type="button" aria-pressed={view==='table'} onClick={()=>setView('table')}><Table2 size={15}/>表格</button>{canChart&&<button type="button" aria-pressed={view==='chart'} onClick={()=>setView('chart')}><BarChart3 size={15}/>图表</button>}</div><button type="button" className="br-export" title="下载当前结果CSV，编号类字段请按文本导入" onClick={download}><Download size={15}/>导出当前结果 CSV</button></div>
    {!result.rows.length?<p className="br-empty">本次查询未返回记录。请核对下方查询范围与依据，调整条件后重新查询。</p>:view==='objects'?<>
      <div className={`br-objects${result.rows.length===1?' br-single-object':''}`}>{result.rows.slice(0,visibleObjects).map((row,index)=>{
        const preview=objectPreview(result,row,index);
        return <article className="br-object" key={index}><h4>{preview.title}</h4><dl className="br-object-fields">{preview.fields.slice(0,3).map(column=>field(column,row))}</dl>{preview.fields.length>3&&<details className="br-field-details"><summary>查看全部 {result.columns.length} 个字段<ChevronDown size={14}/></summary><dl className="br-object-fields">{result.columns.map(column=>field(column,row))}</dl></details>}</article>;
      })}</div>
      {result.rows.length>visibleObjects&&<div className="br-more"><span>已显示 {visibleObjects} / {result.rows.length} 行已返回结果</span><button type="button" onClick={()=>setVisibleObjects(count=>count+6)}>再显示 {Math.min(6,result.rows.length-visibleObjects)} 行<ChevronDown size={14}/></button></div>}
    </>:view==='table'?<><div className="br-table-scroll" tabIndex={0} aria-label="业务结果表格，可横向滚动"><table><thead><tr>{result.columns.map(c=><th key={c.key} scope="col">{c.label}{c.unit&&<small>（{c.unit}）</small>}</th>)}</tr></thead><tbody>{result.rows.slice(0,visibleTableRows).map((row,i)=><tr key={i}>{result.columns.map(c=><td key={c.key} className={typeof row[c.key]==='number'?'br-number':''}>{displayBusinessCell(row[c.key],c)}</td>)}</tr>)}</tbody></table></div>{result.rows.length>visibleTableRows&&<div className="br-more"><span>已显示 {visibleTableRows} / {result.rows.length} 行已返回结果</span><button type="button" onClick={()=>setVisibleTableRows(count=>count+20)}>再显示 {Math.min(20,result.rows.length-visibleTableRows)} 行<ChevronDown size={14}/></button></div>}</>:<div className="br-chart"><div className="br-chart-options"><label>分组<select aria-label="图表分组" value={label} onChange={e=>setLabel(e.target.value)}>{labels.map(c=><option value={c.key} key={c.key}>{c.label}</option>)}</select></label><label>指标<select aria-label="图表指标" value={metric} onChange={e=>setMetric(e.target.value)}>{numeric.map(c=><option value={c.key} key={c.key}>{c.label}{c.unit?`（${c.unit}）`:''}</option>)}</select></label></div><BusinessResultChart result={result} metric={metric} label={label}/></div>}
    <details className="br-evidence" open={!result.rows.length || undefined}><summary><span><Database size={15}/>查询范围与依据{result.source_ids?.length?` · ${result.source_ids.length}`:''}</span><ChevronDown size={15}/></summary><div className="br-evidence-body"><dl className="br-evidence-scope">{scope.map(([key,value])=><div key={key}><dt>{scopeLabel[key]||key}</dt><dd>{scopeText(value)}</dd></div>)}<div><dt>数据时间</dt><dd title={result.data_time||undefined}>{displayBusinessTime(result.data_time)}</dd></div></dl><div className="br-source-actions">{result.source_ids?.length?result.source_ids.map((id,i)=><button type="button" key={id} onClick={()=>setSource(id)}><Database size={14}/>查看依据 {i+1}</button>):<span>本次结果未提供来源详情。</span>}</div><p>仅展示本次返回的数据。摘要、表格、图表和导出使用同一份结果。</p></div></details>
    <footer className="br-footer"><span>结果编号 {eventId} · 当前结果版本</span><span title={result.data_time||undefined}>数据时间：{displayBusinessTime(result.data_time)}</span></footer>
    {notice&&<p className="br-coverage" role="status">{notice}</p>}{source&&<SourceDialog id={source} onClose={()=>setSource(null)}/>}
  </section>;
}

function BusinessResults({events,runId,status,question=''}:{events:StreamEvent[];runId:string;status:RunStatus;question?:string}) {
  const results=useMemo(()=>resultsFromEvents(events,runId,status),[events,runId,status]);
  const answerIncomplete=status==='failed'||events.some(event=>event.run_id===runId&&event.type==='run.completed'&&event.data.status==='failed');
  return <>{results.map(({event,result})=><BusinessResultCard key={`${runId}-${event.id}`} result={result} runId={runId} eventId={event.id} question={question} answerIncomplete={answerIncomplete}/>)}</>;
}
export default memo(BusinessResults);
