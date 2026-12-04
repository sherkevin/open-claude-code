import {useRef,useState,type FormEvent} from 'react';
import {Bell,Check,Clock3} from 'lucide-react';
import './personal-reminder.css';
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
  const zone=Intl.DateTimeFormat().resolvedOptions().timeZone;
  const close=()=>{if(!pending.current)setOpen(false);};
  return <>
    <Button variant="ghost" onClick={start}><Bell size={15}/>提醒我</Button>
    {open&&<Modal title={saved?'提醒已创建':'提醒我'} onClose={close}
      icon={<span className="reminder-icon" aria-hidden="true">{saved?<Check size={22}/>:<Bell size={22}/>}</span>}
      description="到时请在「我的提醒」查看。">
      {saved?<div className="modal-body reminder-body" role="status">
        <strong><Clock3 size={16}/> {formatReminderTime(saved.scheduled_at)}</strong>
        <p>{saved.text}</p>
        <div className="reminder-actions"><Button onClick={close}>完成</Button></div>
      </div>:<form className="modal-body reminder-body" onSubmit={submit}>
        <label>提醒内容
          <textarea required maxLength={2000} value={text} disabled={busy} onChange={e=>setText(e.target.value)}
            placeholder="例如，跟进今天的采购订单" rows={3}/>
        </label>
        <label><span>提醒时间<small><Clock3 size={14}/>{zone==='Asia/Shanghai'?'北京时间':zone}</small></span>
          <input type="datetime-local" required value={when} disabled={busy} onChange={e=>setWhen(e.target.value)}/>
        </label>
        <ErrorNotice message={error}/>
        <div className="reminder-actions">
          <Button variant="secondary" disabled={busy} onClick={close}>取消</Button>
          <Button type="submit" busy={busy}>创建提醒</Button>
        </div>
      </form>}
    </Modal>}
  </>;
}
