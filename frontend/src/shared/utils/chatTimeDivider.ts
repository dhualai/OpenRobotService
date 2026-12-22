// 聊天消息流居中时间节点（讨论区 / 我要摇人对话共用）
// 规则：首条消息或与上一条时间间隔 ≥ 阈值时，在消息前插入居中时间节点；
// 时间文案：当天 HH:mm，非当天 M月D日 HH:mm（与讨论区一致）。

import { parseUtcDate } from '@/shared/utils/url';

/** 聊天时间节点格式化：当天显示 HH:MM，非当天显示 M月D日 HH:MM */
export function formatChatDividerTime(dateString: string | null | undefined): string {
  const date = parseUtcDate(dateString ?? '');
  if (!date) return '';
  const now = new Date();
  const isSameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  const pad = (n: number) => String(n).padStart(2, '0');
  const hh = pad(date.getHours());
  const mm = pad(date.getMinutes());
  if (isSameDay) return `${hh}:${mm}`;
  return `${date.getMonth() + 1}月${date.getDate()}日 ${hh}:${mm}`;
}

/** 是否在当前消息前插入居中时间节点：首条消息或与上一条间隔 ≥ gapMs */
export function shouldShowTimeDivider(
  cur: string | null | undefined,
  prev: string | null | undefined,
  gapMs: number,
): boolean {
  if (!prev) return true;
  const curDate = parseUtcDate(cur ?? '');
  const prevDate = parseUtcDate(prev);
  if (!curDate || !prevDate) return true;
  return curDate.getTime() - prevDate.getTime() >= gapMs;
}
