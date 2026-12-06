import {useId, useState} from 'react';
import type {GroupCounts} from './businessGroupShares';
import './business-share-chart.css';

const colors = ['#186b77','#bb5928','#476ca4','#8a57a0','#54834c','#b77c1b',
  '#7263ae','#208176','#b64f69','#55788c','#7d793e','#995441'];
const number = new Intl.NumberFormat('zh-CN');
const proportion = new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:2});
const compact = new Intl.NumberFormat('zh-CN',{notation:'compact',maximumFractionDigits:1});
const percent = (value: number,total: number) => value > 0 && value/total < 0.00005 ? '<0.01%'
  : value < total && value/total >= 0.99995 ? '>99.99%' : proportion.format(value/total);

export function BusinessShareChart({data}:{data: GroupCounts}) {
  const titleId = useId();
  const [active,setActive] = useState<number | null>(null);
  const caption = data.complete ? '本次查询完整结果' : data.noFurtherPages ? '本次查询返回结果' : data.page ? `第 ${data.page} 页返回记录` : '本次返回记录';
  let cumulative = 0;
  return <figure className="br-share-chart" aria-labelledby={titleId}>
    <figcaption id={titleId}><strong>分组记录数构成</strong><span>{caption} · 合计 {number.format(data.total)} 条</span></figcaption>
    <div className="br-share-body">
      <svg viewBox="0 0 180 180" className="br-share-ring" role="group" aria-label="分组记录数环形图">
        {data.slices.map((slice,i) => {
          const before = cumulative;
          cumulative += slice.value;
          if (!slice.value) return null;
          const fraction = slice.value/data.total;
          const tip = `${slice.label}，${number.format(slice.value)} 条，占 ${percent(slice.value,data.total)}`;
          return <circle key={i} cx="90" cy="90" r="66" fill="none" stroke={colors[i]} strokeWidth={i===active?30:25}
            pathLength="100" strokeDasharray={`${fraction*100} ${100-fraction*100}`} strokeDashoffset={-before/data.total*100}
            transform="rotate(-90 90 90)" tabIndex={0} role="img" aria-label={tip}
            onFocus={()=>setActive(i)} onBlur={()=>setActive(null)} onMouseEnter={()=>setActive(i)} onMouseLeave={()=>setActive(null)}>
            <title>{tip}</title>
          </circle>;
        })}
        <text x="90" y="88" textAnchor="middle" className="br-share-total">{data.total<1_000_000?number.format(data.total):compact.format(data.total)}</text>
        <text x="90" y="108" textAnchor="middle" className="br-share-unit">条记录</text>
      </svg>
      <table className="br-share-legend" aria-label="分组记录数和占比"><thead><tr><th scope="col">分组</th><th scope="col">记录数</th><th scope="col">占比</th></tr></thead>
        <tbody>{data.slices.map((slice,i)=><tr key={i} className={active===i?'br-share-active':undefined}
          onMouseEnter={()=>setActive(i)} onMouseLeave={()=>setActive(null)}>
          <th scope="row"><span className="br-share-swatch" aria-hidden="true" style={{backgroundColor:colors[i]}}/>{slice.label}</th>
          <td>{number.format(slice.value)}</td><td>{percent(slice.value,data.total)}</td></tr>)}</tbody>
      </table>
    </div>
    <p>{data.complete?'占比以数据源标明完整的本次查询结果为分母。':data.noFurtherPages?'占比以本次查询返回的各组记录数之和为分母。':'占比仅以这张结果卡中各组记录数之和为分母，未核实全部分组。'}</p>
  </figure>;
}
