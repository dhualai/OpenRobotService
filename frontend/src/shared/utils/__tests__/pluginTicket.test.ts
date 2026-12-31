import { describe, expect, it } from 'vitest';
import { buildTicketRequirement } from '../pluginTicket';

describe('buildTicketRequirement', () => {
  it('拼接工单号、标题、描述和最近 3 条讨论', () => {
    const text = buildTicketRequirement({
      id: 42,
      title: '任务完成后语音播报',
      description: '现场希望任务完成后在浏览器播报。',
      comments: [
        { created_by_name: '甲', content: '第一条' },
        { created_by_name: '乙', content: '第二条' },
        { created_by_name: '', content: '第三条' },
        { created_by_name: '丙', content: '第四条' },
      ],
    });
    expect(text).toContain('引用工单 #42《任务完成后语音播报》');
    expect(text).toContain('工单描述：\n现场希望任务完成后在浏览器播报。');
    expect(text).toContain('最近讨论：\n- 乙：第二条\n- 第三条\n- 丙：第四条');
    expect(text).not.toContain('第一条');
  });

  it('无描述时只用标题，并缺省标题兜底', () => {
    expect(buildTicketRequirement({ id: 7 }, '兜底标题')).toContain('引用工单 #7《兜底标题》');
    expect(buildTicketRequirement({ id: 8, title: '仅标题' })).not.toContain('工单描述：');
  });

  it('超长需求截断到 3800 字以内', () => {
    const text = buildTicketRequirement({ id: 9, title: '长单', description: '长'.repeat(5000) });
    expect(text.length).toBeLessThanOrEqual(3800);
  });
});
