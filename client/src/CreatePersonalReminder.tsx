import {useRef,useState,type FormEvent} from 'react';
import {Bell} from 'lucide-react';
import {clientRequestId,errorText,post} from './api';
import {Button,ErrorNotice,Modal} from './components';
import {formatReminderTime,type Reminder} from './personalReminders';

export function futureReminderInstant(input:string,now=Date.now()){
  if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(input))return null;
  const date=new Date(input),time=date.getTime();
  if(!Number.isFinite(time)||time<=now||time-now>365*24*60*60*1000)return null;
  const local=new Date(time-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
  return local===input?date.toISOString():null;
}
export function CreatePersonalReminder({conversationId}:{conversationId:string}){
  const [open,setOpen]=useState(false);
  const [text,setText]=useState(''),[when,setWhen]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [saved,setSaved]=useState<Reminder|null>(null);
  const pending=useRef(false),attempt=useRef<{key:string;id:string}|null>(null);
  function start(){
    if(!attempt.current||saved){setText('');setWhen('');setError('');setSaved(null);attempt.current=null;}
    setOpen(true);
  }
  async function submit(e:FormEvent) {
    e.preventDefault();if(pending.current)return;
    const message=text.trim(),scheduled=futureReminderInstant(when);
    if(!message||!scheduled){setError('请输入提醒内容，并选择本地时区未来 365 天内的有效时间。');return;}
    const key=JSON.stringify([conversationId,message,scheduled]);
    if(attempt.current?.key!==key)attempt.current={key,id:clientRequestId()};
    pending.current=true;setBusy(true);setError('');
    try{
      const result=await post<Reminder>('/conversations/'+encodeURIComponent(conversationId)+'/reminders',
        {text:message,scheduled_at:scheduled,request_id:attempt.current.id});
      setSaved(result);
    }catch(err){setError(errorText(err));}
    finally{pending.current=false;setBusy(false);}
  }
  return <><Button variant="ghost" onClick={start}><Bell size={15}/>提醒我</Button>{open&&<Modal title="提醒我" description="到时会在本站的“我的提醒”中收到消息。" onClose={()=>{if(!pending.current)setOpen(false);}}>
    {saved?<div className="modal-body" role="status"><p>提醒已创建 · {formatReminderTime(saved.scheduled_at)}</p><p>{saved.text}</p><Button onClick={()=>setOpen(false)}>完成</Button></div>:
      <form className="modal-body form-stack" onSubmit={submit}><label>提醒内容<textarea required maxLength={2000} value={text} disabled={busy} onChange={e=>setText(e.target.value)} rows={3}/></label>
        <label>提醒时间（{Intl.DateTimeFormat().resolvedOptions().timeZone}）<input type="datetime-local" required value={when} disabled={busy} onChange={e=>setWhen(e.target.value)}/></label>
        <ErrorNotice message={error}/><div className="checkbox-row"><Button type="submit" busy={busy}>创建提醒</Button><Button variant="secondary" disabled={busy} onClick={()=>setOpen(false)}>取消</Button></div>
      </form>}
  </Modal>}</>;
}
