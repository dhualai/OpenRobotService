// 工单数据看板 —— 周期趋势图（同比）
// 横轴为最近 N 个周期（日/周/月/季/年），每个指标画「本期」与「去年同期」两条序列：
//   mode='line'  单指标：本期实线 + 去年同期灰色虚线（工单监测的新增工单数、接单人平均响应时长）；
//   mode='stack' 多分组：本期按分组堆叠柱 + 去年同期合计虚线（工单类型分布、提单人公司/部门分布）。
// tooltip 对每个分组同时列出本期 / 去年同期 / 同比涨跌，便于逐期对照。
import { useMemo } from 'react';
import ReactECharts from '@/shared/components/ReactECharts';
import type { PeriodInfo, PeriodTrendSeries } from '@/api/dashboard';
import { formatYoy, yoyRate } from './ticketPeriod';

export const LAST_YEAR_COLOR = '#b8bfc2';

export interface TrendChartProps {
  periods: PeriodInfo[];
  comparePeriods: PeriodInfo[];
  series: PeriodTrendSeries;
  /** 分组键 → 显示名（缺省用 key 本身） */
  labels?: Record<string, string>;
  /** 分组键 → 颜色 */
  colors?: Record<string, string>;
  mode: 'line' | 'stack';
  /** line 模式只画这一个键（默认取 series.keys[0]） */
  metricKey?: string;
  /** 数值格式化（tooltip / y 轴） */
  formatValue?: (value: number) => string;
  /** y 轴最小刻度（计数类传 1） */
  minInterval?: number;
  height?: number;
}

const DEFAULT_LINE_COLOR = '#3697c3';

type TooltipParam = { seriesName: string; dataIndex: number; value: number | null; marker: string; seriesId?: string };

export default function TicketTrendChart({
  periods,
  comparePeriods,
  series,
  labels = {},
  colors = {},
  mode,
  metricKey,
  formatValue = (v) => String(v),
  minInterval,
  height = 200,
}: TrendChartProps) {
  const option = useMemo(() => {
    const keys = mode === 'line' ? [metricKey ?? series.keys[0]].filter(Boolean) : series.keys;
    const nameOf = (key: string) => labels[key] ?? key;
    const xLabels = periods.map((p) => p.label);

    const echartsSeries: Record<string, unknown>[] = [];
    if (mode === 'line') {
      const key = keys[0];
      const color = colors[key] ?? DEFAULT_LINE_COLOR;
      echartsSeries.push(
        {
          id: `cur:${key}`,
          type: 'line',
          name: '本期',
          data: series.current[key] ?? [],
          smooth: true,
          symbolSize: 6,
          connectNulls: false,
          itemStyle: { color },
          lineStyle: { color, width: 2 },
          areaStyle: { color, opacity: 0.08 },
        },
        {
          id: `prev:${key}`,
          type: 'line',
          name: '去年同期',
          data: series.last_year[key] ?? [],
          smooth: true,
          symbolSize: 4,
          connectNulls: false,
          itemStyle: { color: LAST_YEAR_COLOR },
          lineStyle: { color: LAST_YEAR_COLOR, width: 1.5, type: 'dashed' },
        },
      );
    } else {
      for (const key of keys) {
        echartsSeries.push({
          id: `cur:${key}`,
          type: 'bar',
          stack: 'current',
          name: nameOf(key),
          data: series.current[key] ?? [],
          barMaxWidth: 22,
          itemStyle: { color: colors[key] ?? DEFAULT_LINE_COLOR },
        });
      }
      const lastYearTotal = periods.map((_, i) =>
        keys.reduce((sum, key) => sum + (series.last_year[key]?.[i] ?? 0), 0));
      echartsSeries.push({
        id: 'prev:__total__',
        type: 'line',
        name: '去年同期合计',
        data: lastYearTotal,
        symbolSize: 4,
        itemStyle: { color: LAST_YEAR_COLOR },
        lineStyle: { color: LAST_YEAR_COLOR, width: 1.5, type: 'dashed' },
        z: 3,
      });
    }

    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: mode === 'stack' ? 'shadow' : 'line' },
        confine: true,
        formatter: (params: TooltipParam[]) => {
          const idx = params[0]?.dataIndex ?? 0;
          const period = periods[idx];
          const compare = comparePeriods[idx];
          const lines = [`<b>${period?.title ?? ''}</b>`, `<span style="color:#888d8f">对比 ${compare?.title ?? ''}</span>`];
          for (const key of keys) {
            const cur = series.current[key]?.[idx] ?? null;
            const prev = series.last_year[key]?.[idx] ?? null;
            const color = colors[key] ?? DEFAULT_LINE_COLOR;
            const marker = `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};margin-right:4px"></span>`;
            const name = mode === 'line' ? '' : `${nameOf(key)}：`;
            lines.push(
              `${marker}${name}${cur == null ? '—' : formatValue(cur)}`
              + ` <span style="color:#888d8f">/ 去年 ${prev == null ? '—' : formatValue(prev)} · 同比 ${formatYoy(yoyRate(cur, prev), cur, prev)}</span>`,
            );
          }
          return lines.join('<br/>');
        },
      },
      legend: {
        // 保持 scroll 箭头翻页样式；height 28 给文字（fontSize 10 + 行高）留足上下空间，
        // 避免文字顶部被图例行容器裁剪，看起来像「被上边框遮挡」
        type: 'scroll',
        bottom: 0,
        height: 28,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { fontSize: 10, lineHeight: 14, color: '#888d8f' },
      },
      // bottom 34：x 轴标签（约 18px）与图例行（28px）之间保留间隙，互不重叠
      grid: { left: 4, right: 8, top: 12, bottom: 34, containLabel: true },
      xAxis: {
        type: 'category',
        data: xLabels,
        boundaryGap: mode === 'stack',
        axisTick: { show: false },
        axisLine: { lineStyle: { color: '#e8eaea' } },
        // interval: 'auto' 让 echarts 按宽度自动抽稀标签（周标签「W50(12/7)」在手机上全显必重叠），
        // hideOverlap 再兑底隐藏仍然碰边的标签
        axisLabel: { color: '#888d8f', fontSize: 10, interval: 'auto', hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        minInterval,
        splitLine: { lineStyle: { color: '#f1f4f4' } },
        axisLabel: { color: '#888d8f', fontSize: 10, formatter: (v: number) => formatValue(v) },
      },
      series: echartsSeries,
    };
  }, [periods, comparePeriods, series, labels, colors, mode, metricKey, formatValue, minInterval]);

  return <ReactECharts option={option} style={{ height, width: '100%' }} notMerge />;
}
