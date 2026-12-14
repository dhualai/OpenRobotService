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

/** 窗口大小默认值（周期数）：进入/切换粒度时的初始时间窗（用户口径：默认看 10 期） */
export const DEFAULT_WINDOW_SIZE = 10;

/** 各粒度窗口快捷预设（周期数）：点胶囊快速设置，也可自定义输入任意正整数 */
export const WINDOW_SIZE_OPTIONS: Record<PeriodGranularity, number[]> = {
  day: [3, 7, 14],
  week: [4, 6, 8],
  month: [4, 6, 8],
  quarter: [4, 8],
  year: [4, 6],
};

/** 各粒度窗口大小上限（周期数，与后端 MAX_WINDOW_SIZE 一致）：自定义输入任意正整数，超过按上限夹紧 */
export const MAX_WINDOW_SIZE: Record<PeriodGranularity, number> = {
  day: 366,
  week: 104,
  month: 60,
  quarter: 40,
  year: 10,
};

/** 窗口大小夹到 [1, 粒度上限]（与后端夹紧口径一致） */
export function clampWindowSize(granularity: PeriodGranularity, size: number): number {
  return Math.max(1, Math.min(Math.floor(size), MAX_WINDOW_SIZE[granularity]));
}

/** 窗口单位文案：日「天」、周「周」、月「个月」、季「个季度」、年「年」 */
export function windowSizeUnit(granularity: PeriodGranularity): string {
  const unit: Record<PeriodGranularity, string> = {
    day: '天', week: '周', month: '个月', quarter: '个季度', year: '年',
  };
  return unit[granularity];
}

/** 窗口大小文案：日「7天」、周「2周」、月「3个月」、季「2个季度」、年「2年」 */
export function windowSizeLabel(granularity: PeriodGranularity, size: number): string {
  return `${size}${windowSizeUnit(granularity)}`;
}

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

/** 时间窗前后挪 delta 个窗口（日/周/月/季/年周期长都是窗口长度的整数倍，可直接按周期数平移） */
export function shiftWindowAnchor(granularity: PeriodGranularity, anchor: string, windowSize: number, delta: number): string {
  return shiftAnchor(granularity, anchor, delta * windowSize);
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
