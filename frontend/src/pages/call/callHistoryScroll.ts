/**
 * 历史工单列表 ↔ 详情往返的滚动位置记忆（ORS-1447）。
 *
 * 滚动容器是 PullToRefresh 渲染的 `.history-tickets__viewport`（overflow:auto，
 * 见 HistoryTickets.tsx 与 global.css），列表（/call/history）与详情
 * （/call/ticket/:id）是同级路由，SPA 切换会互相卸载；PC 微信还是整页跳转。
 *
 * 除 scrollTop 外还记「进详情时列表已加载的条数」：这是触底加载的列表，
 * 返回后若不补拉到原深度，列表高度撑不起旧 scrollTop，位置恢复不上去。
 */
import { createListScrollStore } from '@/shared/utils/listScroll';

export const CALL_HISTORY_SCROLL_KEY = 'ors:call-history-scroll';
/** 历史工单页唯一纵向滚动容器（PullToRefresh 的 className，见 global.css） */
export const CALL_HISTORY_SCROLL_SELECTOR = '.history-tickets__viewport';

export const callHistoryScroll = createListScrollStore({
  storageKey: CALL_HISTORY_SCROLL_KEY,
  scrollSelector: CALL_HISTORY_SCROLL_SELECTOR,
});

/** extra 里存「进详情时已加载条数」的键名 */
export const LOADED_COUNT_EXTRA_KEY = 'loadedCount';

/** 点进详情前调用：抓当前 scrollTop + 已加载条数（force，含滚在顶部的 0） */
export function captureHistoryScrollFromDom(loadedCount: number): void {
  callHistoryScroll.captureFromDom({ [LOADED_COUNT_EXTRA_KEY]: loadedCount });
}

/** 读回存档（含已加载条数）；无存档/条数不可用时 loadedCount 为 null */
export function readHistoryScrollEntry(): { scrollTop: number; loadedCount: number | null } | null {
  const entry = callHistoryScroll.read();
  if (!entry) return null;
  const raw = entry.extra?.[LOADED_COUNT_EXTRA_KEY];
  const loaded = typeof raw === 'number' ? raw : Number(raw);
  return {
    scrollTop: entry.scrollTop,
    loadedCount: Number.isFinite(loaded) && loaded > 0 ? loaded : null,
  };
}
