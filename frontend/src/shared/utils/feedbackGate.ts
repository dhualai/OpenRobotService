/**
 * 回答反馈入口的展示判定（1203 v1）。
 *
 * 纯函数：只有「正常回答 + 开关开着 + 概率命中 + 同会话冷却结束」才展示。
 * 提取出来便于单测覆盖概率/冷却边界，ChatPanel 只负责把状态喂进来。
 */
export interface FeedbackGateInput {
  enabled: boolean;
  /** 展示概率 [0,1]，由后端 /api/call/feedback/config 下发 */
  rate: number;
  /** 本轮 AI 回答的 action（answer/ask/submit…），只对 answer 展示 */
  action: string;
  /** 上次展示时间戳（毫秒），0 表示从未展示 */
  lastPromptAt: number;
  /** 当前时间戳（毫秒） */
  now: number;
  /** 冷却时长（默认 10 分钟） */
  cooldownMs?: number;
  /** 随机数 [0,1)，默认 Math.random（测试时可注入固定值） */
  random?: number;
}

export const FEEDBACK_COOLDOWN_MS = 10 * 60 * 1000;

export function shouldOfferAnswerFeedback(input: FeedbackGateInput): boolean {
  const {
    enabled, rate, action, lastPromptAt, now,
    cooldownMs = FEEDBACK_COOLDOWN_MS,
    random,
  } = input;
  if (!enabled || rate <= 0) return false;
  if (action !== 'answer') return false;
  if (now - lastPromptAt < cooldownMs) return false;
  const r = random ?? Math.random();
  return r < rate;
}
