import { useState } from 'react';
import { api, errorText, post } from './api';
import { Button, ErrorNotice, Field, Modal } from './components';

interface RuleTopic {
  id: string;
  label: string;
  choices: Record<string, string>;
  revision: number;
  approved_at: string | null;
  current: string | null;
}
interface Review {
  assistant_name: string;
  assistant_revision: number;
  topics: RuleTopic[];
}

export function trainingRequest(text: string) {
  return /^(?:请(?:帮我)?)?(?:把(?:以下|下面|这条)?(?:偏好|要求)?(?:保存|记)(?:为|成)(?:私有|长期|个人)?规则|(?:保存|记)(?:为|成)(?:私有|长期|个人)?规则)(?:[：:，,。！!\s]|$)/.test(text.trim())
    || /[。；;！!\n]\s*(?:请(?:帮我)?)?(?:记成|保存为)(?:长期|个人)?规则[。！!]?\s*$/.test(text);
}

export default function TrainingRuleAction({ conversationId, messageId }: { conversationId: string; messageId: string }) {
  const [review, setReview] = useState<Review | null>(null);
  const [topicId, setTopicId] = useState('');
  const [choice, setChoice] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState('');
  const path = '/conversations/' + encodeURIComponent(conversationId) + '/messages/' + encodeURIComponent(messageId) + '/training-rule';
  const topic = review?.topics.find(item => item.id === topicId);
  async function open() {
    setBusy(true); setError('');
    try {
      const value = await api<Review>(path);
      setReview(value); setTopicId(''); setChoice('');
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }
  async function save() {
    if (!review || !topic || !choice) return;
    setBusy(true); setError('');
    try {
      const result = await post<{ revision: number; rule: string }>(path, {
        topic: topic.id, choice, confirmed: true,
        expected_revision: topic.revision, expected_assistant_revision: review.assistant_revision,
      });
      setSaved('已保存到' + review.assistant_name + '（第 ' + result.revision + ' 版）。' + result.rule);
      setReview(null);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }
  return <>
    <Button variant="ghost" busy={busy && !review} onClick={() => void open()}>保存为个人规则</Button>
    {saved && <p role="status">{saved}</p>}
    {error && !review && <ErrorNotice message={error}/>}
    {review && <Modal title="确认个人答复规则" onClose={() => !busy && setReview(null)}>
      <p>在「{review.assistant_name}」的新对话中使用。你可以在技能管理中停用。</p>
      <Field label="适用场景"><select value={topicId} onChange={e => { setTopicId(e.target.value); setChoice(''); }}>
        <option value="">请选择</option>
        {review.topics.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select></Field>
      {topic && <Field label="保存的规则"><select value={choice} onChange={e => setChoice(e.target.value)}>
        <option value="">请选择</option>
        {Object.entries(topic.choices).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select></Field>}
      {topic?.current && <p>现行第 {topic.revision} 版：{topic.choices[topic.current]} {topic.approved_at?.slice(0, 10)}</p>}
      {error && <ErrorNotice message={error}/>}
      <Button busy={busy} disabled={!choice} onClick={() => void save()}>确认保存</Button>
    </Modal>}
  </>;
}
