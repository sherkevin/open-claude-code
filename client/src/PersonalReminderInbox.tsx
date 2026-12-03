import {useEffect,useRef,useState,type FormEvent} from 'react';
import {Bell,RefreshCw,Search} from 'lucide-react';
import {api,errorText,post} from './api';
import {Button,EmptyState,ErrorNotice,Loader} from './components';
import {formatReminderTime,reminderListPath,type Reminder,type ReminderView} from './personalReminders';
type Page={items:Reminder[];next_offset:number|null};
const statuses={scheduled:'待提醒',delivered:'已送达',cancelled:'已撤销',failed:'送达失败'};

export default function PersonalReminderInbox(){
  const [view,setView]=useState<ReminderView>('messages'),[draft,setDraft]=useState(''),[query,setQuery]=useState('');
  const [unread,setUnread]=useState(false),[refresh,setRefresh]=useState(0);
  const [page,setPage]=useState<Page|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const request=useRef<AbortController|null>(null),lock=useRef(false);
  const path=reminderListPath(view,query,unread);
  useEffect(()=>{
    const controller=new AbortController();request.current=controller;
    setPage(null);setError('');setBusy(false);lock.current=false;
    void api<Page>(path,{signal:controller.signal,cache:'no-store'}).then(data=>{
      if(!controller.signal.aborted)setPage(data);
    }).catch(err=>{if(!controller.signal.aborted)setError(errorText(err));});
    return ()=>controller.abort();
  },[path,refresh]);
  function submit(e:FormEvent){e.preventDefault();setQuery(draft.trim());if(draft.trim()===query)setRefresh(n=>n+1);}
  async function action(row:Reminder,kind:'cancel'|'read'){
    if(lock.current||!request.current)return;
    if(kind==='cancel'&&!window.confirm('撤销这条尚未送达的提醒？'))return;
    const signal=request.current.signal;lock.current=true;setBusy(true);setError('');
    try{
      await post('/reminders/'+encodeURIComponent(row.reminder_code)+'/'+kind,{},signal);
      if(!signal.aborted)setRefresh(n=>n+1);
    }catch(err){if(!signal.aborted)setError(errorText(err));}
    finally{if(!signal.aborted){lock.current=false;setBusy(false);}}
  }
  async function more(){
    if(lock.current||!request.current||page?.next_offset==null)return;
    const signal=request.current.signal;lock.current=true;setBusy(true);setError('');
    try{
      const next=await api<Page>(path+'&offset='+page.next_offset,{signal,cache:'no-store'});
      if(!signal.aborted)setPage(old=>old?{items:[...old.items,...next.items.filter(r=>!old.items.some(row=>row.reminder_code===r.reminder_code))],next_offset:next.next_offset}:next);
    }catch(err){if(!signal.aborted)setError(errorText(err));}
    finally{if(!signal.aborted){lock.current=false;setBusy(false);}}
  }
  return <section aria-label="我的提醒">
    <div className="checkbox-row" role="group" aria-label="提醒范围">
      <Button variant={view==='messages'?'primary':'secondary'} aria-pressed={view==='messages'} onClick={()=>setView('messages')}>提醒消息</Button>
      <Button variant={view==='plans'?'primary':'secondary'} aria-pressed={view==='plans'} onClick={()=>setView('plans')}>提醒计划</Button>
      <Button variant="ghost" onClick={()=>setRefresh(n=>n+1)} disabled={busy}><RefreshCw size={15}/>刷新</Button>
    </div>
    <form className="checkbox-row" onSubmit={submit}><label>搜索提醒 <input type="search" value={draft} maxLength={200} onChange={e=>setDraft(e.target.value)} placeholder="输入关键词"/></label><Button type="submit" variant="secondary"><Search size={15}/>搜索</Button>
      {view==='messages'&&<label><input type="checkbox" checked={unread} onChange={e=>setUnread(e.target.checked)}/>只看未读</label>}
    </form>
    <ErrorNotice message={error}/>
    {!page?(error?null:<Loader text="正在读取你的提醒…"/>):!page.items.length?<EmptyState icon={<Bell size={26}/>} title={query?'没有匹配的提醒':view==='plans'?'暂无提醒计划':unread?'暂无未读提醒':'暂无提醒消息'} description={query?'可以更换关键词或清空搜索。':'在对应聊天的标题栏点击“提醒我”即可新建。'}/>:
      <ul className="task-sidebar-list" aria-label={view==='plans'?'本人提醒计划':'本人提醒消息'}>{page.items.map(row=><li key={row.reminder_code} className="approval-card">
        <div className="approval-title"><Bell size={15}/><strong>{view==='messages'?(row.title||'提醒消息'):statuses[row.status]}</strong><span>{view==='messages'?(row.read_at?'已读':'未读'):row.reminder_code}</span></div>
        <p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{row.text}</p>
        <p className="section-help">{view==='messages'?'送达时间':'计划时间'} · {formatReminderTime(view==='messages'&&row.delivered_at?row.delivered_at:row.scheduled_at)}</p>
        {view==='plans'&&row.status==='scheduled'&&<Button variant="ghost" disabled={busy} onClick={()=>void action(row,'cancel')}>撤销提醒</Button>}
        {view==='messages'&&!row.read_at&&<Button variant="ghost" disabled={busy} onClick={()=>void action(row,'read')}>标为已读</Button>}
      </li>)}</ul>}
    {page?.next_offset!=null&&<Button variant="secondary" busy={busy} onClick={()=>void more()}>加载更多</Button>}
  </section>;
}
