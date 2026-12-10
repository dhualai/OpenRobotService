// 工单数据看板「限定时间窗 + 同比」纯函数：粒度选项、锚点日期挪动、同比计算与文案。
// 周期边界（自然日 / ISO 周 / 月 / 季 / 年）由后端按业务时区切分，前端只传 YYYY-MM-DD 锚点；
// 项目未引入 dayjs，日期挪动用本地 Date 手写。
import type { PeriodGranularity } from '@/api/dashboard';

/** 'all' = 原有全量口径（summary-all），其余 = 限定时间窗 + 同比（period-stats） */
export type DashboardGranularity = 'all' | PeriodGranularity;

export const GRANULARITY_OPTIONS: { key: DashboardGranularity; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'day', label: '日' },
  { key: 'week', label: '周' },
  { key: 'month', label: '月' },
  { key: 'quarter', label: '季' },
  { key: 'year', label: '年' },
];

function parseIsoDate(iso: string): Date {
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(y, m - 1, d);
}

export function toIsoDate(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function todayIso(): string {
  return toIsoDate(new Date());
}

/** 把锚点按粒度前后挪 delta 个周期（月/季挪动前先归到 1 号，避免 1/31 +1 月溢出到 3 月） */
export function shiftAnchor(granularity: PeriodGranularity, anchor: string, delta: number): string {
  const d = parseIsoDate(anchor);
  switch (granularity) {
    case 'day': d.setDate(d.getDate() + delta); break;
    case 'week': d.setDate(d.getDate() + 7 * delta); break;
    case 'month': d.setDate(1); d.setMonth(d.getMonth() + delta); break;
    case 'quarter': d.setDate(1); d.setMonth(d.getMonth() + 3 * delta); break;
    case 'year': d.setFullYear(d.getFullYear() + delta); break;
  }
  return toIsoDate(d);
}

/** 同比涨跌：去年同期为 0/空时无法计算（返回 null） */
export function yoyRate(current: number | null | undefined, previous: number | null | undefined): number | null {
  if (current == null || previous == null || previous === 0) return null;
  return (current - previous) / previous;
}

/** 同比文案：+12.3% / -5% / 持平；算不出时区分「去年同期为 0」与「—」 */
export function formatYoy(rate: number | null, current?: number | null, previous?: number | null): string {
  if (rate === null) {
    if ((previous ?? 0) === 0 && (current ?? 0) > 0) return '去年同期为 0';
    return '—';
  }
  const pct = Math.round(Math.abs(rate) * 1000) / 10;
  if (pct === 0) return '持平';
  return `${rate > 0 ? '+' : '-'}${pct}%`;
}
