import {
  clearFeedbackPromptStore,
  getFeedbackPromptState,
  markFeedbackDone,
  markFeedbackPrompt,
} from '../feedbackPromptStore';

const TTL_MS = 30 * 24 * 60 * 60 * 1000;

describe('feedbackPromptStore（反馈入口跨挂载持久化）', () => {
  beforeEach(() => {
    clearFeedbackPromptStore();
    vi.useRealTimers();
  });

  it('记录展示后返回 prompt，提交后返回 done', () => {
    markFeedbackPrompt('1001');
    expect(getFeedbackPromptState('1001')).toBe('prompt');
    markFeedbackDone('1001');
    expect(getFeedbackPromptState('1001')).toBe('done');
  });

  it('未记录/空 id/本地临时 id 一律返回 null（不落库）', () => {
    expect(getFeedbackPromptState('9999')).toBeNull();
    expect(getFeedbackPromptState('')).toBeNull();
    expect(getFeedbackPromptState(undefined)).toBeNull();
    markFeedbackPrompt('local-uid-abc');
    expect(getFeedbackPromptState('local-uid-abc')).toBeNull();
  });

  it('超过 30 天的记录视为过期', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-04T10:00:00+08:00'));
    markFeedbackPrompt('2002');
    expect(getFeedbackPromptState('2002')).toBe('prompt');
    vi.setSystemTime(new Date(Date.now() + TTL_MS + 1000));
    expect(getFeedbackPromptState('2002')).toBeNull();
    vi.useRealTimers();
  });
});
