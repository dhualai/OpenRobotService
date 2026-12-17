import { FEEDBACK_COOLDOWN_MS, shouldOfferAnswerFeedback } from '../feedbackGate';

const BASE = {
  enabled: true,
  rate: 0.3,
  action: 'answer',
  lastPromptAt: 0,
  now: 1_000_000,
};

describe('shouldOfferAnswerFeedback', () => {
  it('开关关闭 / 概率为 0 时不展示', () => {
    expect(shouldOfferAnswerFeedback({ ...BASE, enabled: false, random: 0 })).toBe(false);
    expect(shouldOfferAnswerFeedback({ ...BASE, rate: 0, random: 0 })).toBe(false);
  });

  it('只对 action=answer 展示（追问/提单不展示）', () => {
    expect(shouldOfferAnswerFeedback({ ...BASE, action: 'ask', random: 0 })).toBe(false);
    expect(shouldOfferAnswerFeedback({ ...BASE, action: 'submit', random: 0 })).toBe(false);
    expect(shouldOfferAnswerFeedback({ ...BASE, action: 'answer', random: 0 })).toBe(true);
  });

  it('按概率命中：random < rate 才展示', () => {
    expect(shouldOfferAnswerFeedback({ ...BASE, rate: 0.3, random: 0.299 })).toBe(true);
    expect(shouldOfferAnswerFeedback({ ...BASE, rate: 0.3, random: 0.3 })).toBe(false);
    expect(shouldOfferAnswerFeedback({ ...BASE, rate: 0.3, random: 0.9 })).toBe(false);
  });

  it('同会话冷却 10 分钟', () => {
    const last = BASE.now - 1000;
    expect(shouldOfferAnswerFeedback({ ...BASE, lastPromptAt: last, random: 0 })).toBe(false);
    const cooled = BASE.now - FEEDBACK_COOLDOWN_MS;
    expect(shouldOfferAnswerFeedback({ ...BASE, lastPromptAt: cooled, random: 0 })).toBe(true);
  });

  it('冷却时长可注入（便于测试/调参）', () => {
    expect(shouldOfferAnswerFeedback({
      ...BASE, lastPromptAt: BASE.now - 500, cooldownMs: 100, random: 0,
    })).toBe(true);
  });
});
