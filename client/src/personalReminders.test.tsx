import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,describe,expect,it,vi} from 'vitest';
import SchedulesPage from './SchedulesPage';
import {CreatePersonalReminder,futureReminderInstant} from './CreatePersonalReminder';
import {reminderListPath,reminderCapability} from './personalReminders';

afterEach(()=>vi.unstubAllGlobals());
describe('member reminders',()=>{
  it('keeps the old task center when entitlement is missing, exposes a separate private area when granted',()=>{
    const off=renderToStaticMarkup(<SchedulesPage onOpen={()=>{}}/>);
    expect(off).toContain('定时任务中心');expect(off).not.toContain('我的提醒');
    const on=renderToStaticMarkup(<SchedulesPage onOpen={()=>{}} remindersEnabled/>);
    expect(on).toContain('我的提醒');expect(on).toContain('执行历史');
    expect(renderToStaticMarkup(<CreatePersonalReminder conversationId="fixture"/>)).toContain('提醒我');
  });
  it('includes owner-side search and filters exactly once, without applying the unread filter to plans',()=>{
    const url=reminderListPath('messages','  批次 & +  ',true);
    const p=new URLSearchParams(url.split('?')[1]);expect(p.get('q')).toBe('批次 & +');expect(p.get('unread_only')).toBe('true');
    expect(new URLSearchParams(reminderListPath('plans','',true).split('?')[1]).get('unread_only')).toBe('false');
  });
  it('transmits an explicit instant and refuses invalid or past dates and dates more than a year away',()=>{
    const start=new Date(2040,0,1,9).getTime();
    expect(futureReminderInstant('2040-01-01T10:00',start)).toBe(new Date(2040,0,1,10).toISOString());
    for(const invalid of ['2040-02-31T12:00','2040-01-01T08:30','2042-01-01T12:00',''])expect(futureReminderInstant(invalid,start)).toBeNull();
  });
  it('does not probe when the feature is unavailable; treats only an explicit boolean grant as enabled',async()=>{
    const fetch=vi.fn().mockResolvedValue(new Response(JSON.stringify({enabled:false})));vi.stubGlobal('fetch',fetch);
    const signal=new AbortController().signal;
    await expect(reminderCapability(undefined,signal)).resolves.toBe(false);expect(fetch).not.toHaveBeenCalled();
    await expect(reminderCapability('/reminders/capability',signal)).resolves.toBe(false);expect(fetch.mock.calls[0][0]).toContain('/reminders/capability');
  });
});