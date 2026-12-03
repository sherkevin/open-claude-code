import {useEffect,useState} from 'react';
import {api} from './api';

export type Reminder = {
  reminder_code:string; text:string; status:'scheduled'|'delivered'|'cancelled'|'failed';
  scheduled_at:string; delivered_at?:string|null; read_at?:string|null; title?:string;
};
export type ReminderView='plans'|'messages';
export function reminderListPath(view:ReminderView,query:string,unreadOnly:boolean) {
  const params=new URLSearchParams({view,q:query.trim(),unread_only:String(view==='messages'&&unreadOnly)});
  return '/reminders?'+params;
}
export function reminderCapability(path:string|undefined,signal:AbortSignal) {
  return path?api<{enabled:boolean}>(path,{signal,cache:'no-store'}).then(result=>result.enabled===true):Promise.resolve(false);
}
// Hide a previous owner's outcome immediately when identity or conversation changes.
export function useReminderCapability(path:string|undefined,owner:string|undefined) {
  const [state,setState]=useState({path:'',owner:'',enabled:false});
  useEffect(()=>{
    if(!path||!owner)return;
    let pending:AbortController;
    const update=()=>{
      pending?.abort();
      const controller=new AbortController();pending=controller;
      void reminderCapability(path,controller.signal).then(enabled=>{
        if(!controller.signal.aborted)setState({path,owner,enabled});
      }).catch(()=>{if(!controller.signal.aborted)setState({path,owner,enabled:false});});
    };
    update();window.addEventListener('focus',update);
    return ()=>{pending?.abort();window.removeEventListener('focus',update);};
  },[path,owner]);
  return !!(owner&&path&&state.owner===owner&&state.path===path&&state.enabled);
}
const displayedTime=new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'short'});
export function formatReminderTime(value:string){
  const date=new Date(value);
  return Number.isFinite(date.getTime())?displayedTime.format(date):'时间未提供';
}
