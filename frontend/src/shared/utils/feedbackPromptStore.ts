/**
 * 回答反馈入口的跨挂载持久化（1204 修复）。
 *
 * 背景：反馈入口由前端按概率决定（后端只存「已提交的反馈」，不知道入口展示过没有），
 * 状态原先只挂在 ChatPanel 的 messages state 上。切到「系统任务」再切回、或刷新页面时，
 * ChatPanel 重新挂载并从 DB 重建消息 → feedbackPrompt 丢失，入口消失。
 *
 * 这里按「消息 DB id」把展示状态记在 localStorage：
 *   prompt = 展示过但未提交（重建消息时恢复入口）
 *   done   = 已提交（重建消息时不再展示）
 * 只记最近 30 天、最多 300 条；localStorage 不可用时静默降级（入口仅本次挂载可见）。
 *
 * key 带环境前缀（t_/p_），测试与生产同源不互相串。
 */
import { ENV_PREFIX } from '@/config/api';

export type FeedbackPromptState = 'prompt' | 'done';

interface Entry {
  /** 状态 */
  s: FeedbackPromptState;
  /** 写入时间戳（毫秒），用于 TTL 清理 */
  t: number;
}

type Store = Record<string, Entry>;

const NS = ENV_PREFIX.replace(/[^a-z0-9]/gi, '').toLowerCase();
const KEY = `${NS ? `${NS}_` : ''}feedback_prompt_state_v1`;
const MAX_ENTRIES = 300;
const TTL_MS = 30 * 24 * 60 * 60 * 1000;

function read(): Store {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return {};
    const obj: unknown = JSON.parse(raw);
    return obj && typeof obj === 'object' ? (obj as Store) : {};
  } catch {
    return {};
  }
}

function prune(store: Store): Store {
  const now = Date.now();
  for (const id of Object.keys(store)) {
    const e = store[id];
    if (!e || typeof e.t !== 'number' || now - e.t > TTL_MS) delete store[id];
  }
  const ids = Object.keys(store);
  if (ids.length > MAX_ENTRIES) {
    ids.sort((a, b) => store[a].t - store[b].t);
    ids.slice(0, ids.length - MAX_ENTRIES).forEach((id) => delete store[id]);
  }
  return store;
}

function write(store: Store): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(prune(store)));
  } catch {
    /* 隐私模式/配额满：静默降级 */
  }
}

/** 只认消息 DB id（纯数字）；本地临时气泡 id 不落，重建后本来就匹配不上 */
function normalize(msgId?: string | null): string {
  const id = String(msgId ?? '').trim();
  return /^\d+$/.test(id) ? id : '';
}

/** 记录「入口已展示、未提交」 */
export function markFeedbackPrompt(msgId?: string | null): void {
  const id = normalize(msgId);
  if (!id) return;
  const store = read();
  store[id] = { s: 'prompt', t: Date.now() };
  write(store);
}

/** 记录「已提交反馈」——重建消息后不再展示入口 */
export function markFeedbackDone(msgId?: string | null): void {
  const id = normalize(msgId);
  if (!id) return;
  const store = read();
  store[id] = { s: 'done', t: Date.now() };
  write(store);
}

/** 读取某条消息的入口状态；无记录/过期返回 null */
export function getFeedbackPromptState(msgId?: string | null): FeedbackPromptState | null {
  const id = normalize(msgId);
  if (!id) return null;
  const store = read();
  const e = store[id];
  if (!e || (e.s !== 'prompt' && e.s !== 'done')) return null;
  if (typeof e.t !== 'number' || Date.now() - e.t > TTL_MS) return null;
  return e.s;
}

/** 单测清理用 */
export function clearFeedbackPromptStore(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
}
