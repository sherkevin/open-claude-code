import {useId,useRef,useState, type CSSProperties} from 'react';
import themes from './dashboardThemes.json';
import type {MetricBoard} from './settledDashboard';
import './private-metric-dashboard.css';

const numbers=new Intl.NumberFormat('zh-CN');
export function PrivateMetricDashboard({board,question}:{board:MetricBoard;question:string}) {
  const wanted=themes.find(t=>question.includes(t.name)||question.includes(t.id));
  const initial=wanted?.id??(/浅色|白底|留白/.test(question)?'minimal-white':'deep-night');
  const [chosen,setChosen]=useState(initial);
  const [message,setMessage]=useState('');
  const selected=themes.find(t=>t.id===chosen)??themes[0];
  const panel=useRef<HTMLElement>(null);
  const title=useId();
  const vars={'--board-page':selected.page,'--board-bg':selected.background,'--board-card':selected.panel,'--board-ink':selected.ink,
    '--board-muted':selected.muted,'--board-border':selected.border,'--board-accent':selected.accent,'--board-radius':selected.radius+'px',
    '--board-gap':selected.gap+'px','--board-shadow':selected.shadow} as CSSProperties;
  async function fullscreen(){
    try{
      if(document.fullscreenElement===panel.current)await document.exitFullscreen();
      else if(panel.current?.requestFullscreen)await panel.current.requestFullscreen();
      else setMessage('此浏览器仅支持页内看板。');
    }catch{setMessage('此浏览器仅支持页内看板。');}
  }
  return <section ref={panel} className="br-private-dashboard" data-family={selected.family} style={vars} aria-labelledby={title}>
    <header><h3 id={title}>业务指标看板</h3><div className="br-board-controls">
      <label>风格 <select value={chosen} onChange={e=>setChosen(e.target.value)}>{themes.map(t=><option value={t.id} key={t.id}>{t.name}</option>)}</select></label>
      <button type="button" onClick={fullscreen}>切换全屏</button>
    </div></header>
    <div className="br-board-panels">{board.metrics.map(item=><article key={item.receiptId} className="br-board-panel">
      <h4>{item.label}</h4><p className="br-board-value">{numbers.format(item.value)}<span> 条</span></p>
      <p>查询回执 {item.receiptId}</p>{item.filterUnconfirmed&&<p>数据源未回显筛选条件的执行情况。</p>}
    </article>)}</div>
    {!board.scopeVerified&&<p className="br-board-note">数字来自本次查询。账套、组织与可见范围尚未另行核实。</p>}
    {board.omitted>0&&<p className="br-board-note">另有 {board.omitted} 项未取得可核实的数字。</p>}
    {message&&<p role="status">{message}</p>}
  </section>;
}
