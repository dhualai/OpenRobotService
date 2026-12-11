import { describe, expect, it } from 'vitest';
import { pickSupplementAnswer, type SupplementDraftLike } from '../kbSupplementAnswer';

const draft = (over: Partial<SupplementDraftLike> = {}): SupplementDraftLike => ({
  author_id: 'u-jiang',
  author_name: '姜钦阳',
  content_md: '答案正文',
  is_merged: false,
  updated_at: '2026-12-10T03:32:50',
  ...over,
});

describe('pickSupplementAnswer', () => {
  it('审核人（管理员也带填写权）在审核中能看到接单人提交的答案', () => {
    const view = pickSupplementAnswer({
      drafts: [draft()],
      status: 'reviewing',
      canWrite: true,
      closed: false,
      meUserId: 'u-hu',
    });
    expect(view).toEqual({ content: '答案正文', authorName: '姜钦阳', editable: false });
  });

  it('接单人编辑中只预填自己的草稿，不把别人的答案塞进编辑器', () => {
    const view = pickSupplementAnswer({
      drafts: [draft({ author_id: 'u-other', author_name: '张三' })],
      status: 'drafting',
      canWrite: true,
      closed: false,
      meUserId: 'u-jiang',
    });
    expect(view).toEqual({ content: '', authorName: '', editable: true });
  });

  it('接单人继续编辑时展示自己的草稿', () => {
    const view = pickSupplementAnswer({
      drafts: [draft({ author_id: 'u-other', content_md: '别人的' }), draft()],
      status: 'merged',
      canWrite: true,
      closed: false,
      meUserId: 'u-jiang',
    });
    expect(view.content).toBe('答案正文');
    expect(view.editable).toBe(true);
  });

  it('AI 汇总稿优先于人工草稿', () => {
    const view = pickSupplementAnswer({
      drafts: [
        draft({ content_md: '人工草稿', updated_at: '2026-12-10T04:00:00' }),
        draft({ author_id: '__ai__', author_name: 'AI 汇总', content_md: '汇总稿', is_merged: true }),
      ],
      status: 'reviewing',
      canWrite: false,
      closed: false,
      meUserId: 'u-jiang',
    });
    expect(view.content).toBe('汇总稿');
    expect(view.authorName).toBe('AI 汇总');
  });

  it('已入库后仍能回看答案', () => {
    const view = pickSupplementAnswer({
      drafts: [draft()],
      status: 'approved',
      canWrite: true,
      closed: true,
      meUserId: 'u-hu',
    });
    expect(view.content).toBe('答案正文');
    expect(view.editable).toBe(false);
  });

  it('完全没有草稿时返回空内容', () => {
    const view = pickSupplementAnswer({
      drafts: [],
      status: 'reviewing',
      canWrite: true,
      closed: false,
      meUserId: 'u-hu',
    });
    expect(view).toEqual({ content: '', authorName: '', editable: false });
  });
});
