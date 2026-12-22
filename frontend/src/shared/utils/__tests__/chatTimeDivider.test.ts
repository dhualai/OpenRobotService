// 聊天居中时间节点（ORS-1551）：时间文案（当天 HH:mm / 非当天 M月D日 HH:mm）
// 与 1 分钟阈值判定。
import { describe, it, expect, vi, afterEach } from 'vitest';
import { formatChatDividerTime, shouldShowTimeDivider } from '@/shared/utils/chatTimeDivider';

const ONE_MIN = 60 * 1000;

describe('formatChatDividerTime', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('当天显示 HH:mm（本地时区）', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 11, 21, 15, 0, 0));
    const ts = new Date(2026, 11, 21, 10, 35, 0).toISOString();
    expect(formatChatDividerTime(ts)).toBe('10:35');
  });

  it('非当天显示 M月D日 HH:mm', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 11, 21, 15, 0, 0));
    const ts = new Date(2026, 11, 18, 10, 35, 0).toISOString();
    expect(formatChatDividerTime(ts)).toBe('12月18日 10:35');
  });

  it('空值或非法时间返回空串', () => {
    expect(formatChatDividerTime(undefined)).toBe('');
    expect(formatChatDividerTime('not-a-date')).toBe('');
  });
});

describe('shouldShowTimeDivider', () => {
  it('首条消息显示', () => {
    expect(shouldShowTimeDivider('2026-12-18T02:35:00Z', undefined, ONE_MIN)).toBe(true);
  });

  it('间隔小于 1 分钟不显示', () => {
    expect(shouldShowTimeDivider('2026-12-18T02:35:59Z', '2026-12-18T02:35:00Z', ONE_MIN)).toBe(false);
  });

  it('间隔等于 1 分钟显示', () => {
    expect(shouldShowTimeDivider('2026-12-18T02:36:00Z', '2026-12-18T02:35:00Z', ONE_MIN)).toBe(true);
  });

  it('间隔大于 1 分钟显示', () => {
    expect(shouldShowTimeDivider('2026-12-18T02:36:01Z', '2026-12-18T02:35:00Z', ONE_MIN)).toBe(true);
  });
});
