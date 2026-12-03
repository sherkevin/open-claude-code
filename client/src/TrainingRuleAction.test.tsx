import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import TrainingRuleAction, { trainingRequest } from './TrainingRuleAction';

describe('personal rule confirmation', () => {
  it('recognizes a dedicated user instruction and an explicit closing sentence', () => {
    expect(trainingRequest('记成规则：以后比较时先用表格。')).toBe(true);
    expect(trainingRequest('以后比较时先用表格。请记成规则。')).toBe(true);
    expect(trainingRequest('不要把这份查询结果记成规则。')).toBe(false);
    expect(trainingRequest('举例：“记成规则：”是什么意思？')).toBe(false);
  });
  it('only offers review before the member chooses a rule', () => {
    const html = renderToStaticMarkup(<TrainingRuleAction conversationId="c" messageId="m"/>);
    expect(html).toContain('保存为个人规则');
    expect(html).not.toContain('确认保存');
    expect(html).not.toContain('已保存到');
  });
});
