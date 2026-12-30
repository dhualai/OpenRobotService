// 工单数据看板「限定时间窗 + 同比趋势」：粒度切换、周期导航、同比角标、趋势图接入
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/api/dashboard', () => ({
  fetchDashboardSummaryAll: vi.fn(),
  fetchDarLatest: vi.fn().mockResolvedValue(null),
  fetchTicketCreatorOrgAnalysis: vi.fn().mockResolvedValue({ dimension: 'company', companies: [], by_org: [] }),
  fetchTicketPeriodStats: vi.fn(),
}));
vi.mock('tdesign-mobile-react', () => ({ Navbar: () => null }));
vi.mock('../admin/QuestionModuleCard', () => ({ default: () => null }));
// jsdom 无 canvas：echarts 组件桩成占位 div，把 option 序列化出来供断言
vi.mock('@/shared/components/ReactECharts', () => ({
  default: ({ option }: { option: unknown }) => (
    <div data-testid="trend-chart" data-option={JSON.stringify(option)} />
  ),
}));

import {
  fetchDashboardSummaryAll, fetchTicketCreatorOrgAnalysis, fetchTicketPeriodStats,
  type TicketPeriodStats, type PeriodInfo,
} from '@/api/dashboard';
import { useAuthStore } from '@/stores/auth';
import TicketDashboard, { EXCLUDE_ZHINENG } from '../admin/TicketDashboard';
import { clampWindowSize, formatYoy, shiftAnchor, shiftWindowAnchor, todayIso, yoyRate } from '../admin/ticketPeriod';

// 固定「今天」为 2026-12-08（只伪造 Date，计时器保持真实，waitFor 不受影响）
const TODAY = '2026-12-08';

const emptyStatus = {
  new: 0, in_progress: 0, pending_requested: 0, paused: 0, unsolvable_requested: 0, unsolvable: 0,
  resolved: 0, closed: 0, cancelled: 0, archiving: 0, archived: 0,
};

function period(key: string, title: string, start: string, end: string): PeriodInfo {
  return { key, label: key, title, start, end };
}

function buildStats(overrides: Partial<TicketPeriodStats> = {}): TicketPeriodStats {
  // 趋势序列 = 窗口内各期（窗口 1 个月 → 横坐标只有 2026-12 一期）
  const periods = [
    period('2026-12', '2026年12月', '2026-12-01', '2027-01-01'),
  ];
  const comparePeriods = [
    period('2025-12', '2025年12月', '2025-12-01', '2026-01-01'),
  ];
  return {
    granularity: 'month',
    window: periods[0],
    compare_window: comparePeriods[0],
    current: {
      tickets: { total: 4, pending_count: 1, overdue_count: 0, resolved_rate: 0.5, by_status: { ...emptyStatus, new: 3, closed: 1 } },
      source: { by_type: [{ key: 'bug', count: 3 }, { key: 'problem', count: 1 }] },
      avg_close_time: { by_type: [{ key: 'bug', count: 1, avg_seconds: 7200 }] },
      response_time: {
        total: 4, responded: 2, avg_seconds: 1200,
        by_bucket: [
          { key: 'within_15m', label: '15分钟内', count: 1 },
          { key: 'within_1h', label: '1小时内', count: 1 },
          { key: 'within_4h', label: '4小时内', count: 0 },
          { key: 'other', label: '其他', count: 0 },
        ],
      },
      creator_org: {
        dimension: 'company',
        companies: [{ id: 'C1', name: '甲公司' }],
        by_org: [{ label: '甲公司', count: 3 }, { label: '未分配公司', count: 1 }],
      },
    },
    compare: {
      tickets: { total: 2, pending_count: 0, overdue_count: 0, resolved_rate: 1, by_status: { ...emptyStatus, new: 2 } },
      source: { by_type: [{ key: 'bug', count: 2 }] },
      avg_close_time: { by_type: [] },
      response_time: { total: 2, responded: 0, avg_seconds: null, by_bucket: [] },
      creator_org: { dimension: 'company', companies: [{ id: 'C1', name: '甲公司' }], by_org: [{ label: '甲公司', count: 1 }] },
    },
    trend: {
      periods,
      compare_periods: comparePeriods,
      tickets: { keys: ['total'], current: { total: [4] }, last_year: { total: [2] } },
      source: { keys: ['bug', 'problem'], current: { bug: [3], problem: [1] }, last_year: { bug: [2], problem: [0] } },
      response_time: {
        keys: ['avg_minutes', 'responded'],
        current: { avg_minutes: [20], responded: [2] },
        last_year: { avg_minutes: [null], responded: [0] },
      },
      creator_org: {
        keys: ['甲公司', '未分配公司', '其他'],
        current: { 甲公司: [3], 未分配公司: [1], 其他: [0] },
        last_year: { 甲公司: [1], 未分配公司: [0], 其他: [0] },
      },
    },
    ...overrides,
  };
}

async function renderPage() {
  return act(async () => render(<MemoryRouter><TicketDashboard /></MemoryRouter>));
}

function chartOptions(): Record<string, unknown>[] {
  return screen.queryAllByTestId('trend-chart').map((el) => JSON.parse(el.getAttribute('data-option') ?? '{}'));
}

/** 同一文案可能同时出现在图例、条形图标签、下拉选项里，按容器选择器取图例那一个 */
function legendRow(text: string, container: string): HTMLElement {
  const el = screen.getAllByText(text).map((n) => n.closest<HTMLElement>(container)).find(Boolean);
  if (!el) throw new Error(`legend row not found: ${text} in ${container}`);
  return el;
}

describe('周期纯函数', () => {
  it('锚点按粒度前后挪动，月/季不受月末溢出影响', () => {
    expect(shiftAnchor('day', '2026-01-01', -1)).toBe('2025-12-31');
    expect(shiftAnchor('week', '2026-12-08', 1)).toBe('2026-12-15');
    expect(shiftAnchor('month', '2026-01-31', 1)).toBe('2026-02-01');
    expect(shiftAnchor('month', '2026-01-15', -1)).toBe('2025-12-01');
    expect(shiftAnchor('quarter', '2026-11-30', 1)).toBe('2027-02-01');
    expect(shiftAnchor('year', '2024-02-29', -1)).toBe('2023-03-01');
    // 时间窗平移 = 按窗口长度（周期数）平移：7 天窗口 ‹ = 往前 7 天
    expect(shiftWindowAnchor('day', '2026-12-08', 7, -1)).toBe('2026-12-01');
    expect(shiftWindowAnchor('month', '2026-12-08', 3, 1)).toBe('2027-03-01');
    expect(shiftWindowAnchor('quarter', '2026-12-08', 2, -1)).toBe('2026-06-01');
    // 自定义窗口大小夹到 [1, 粒度上限]
    expect(clampWindowSize('day', 5)).toBe(5);
    expect(clampWindowSize('day', 999)).toBe(366);
    expect(clampWindowSize('month', 0)).toBe(1);
    expect(clampWindowSize('year', 10.9)).toBe(10);
  });

  it('同比：去年为 0 不可算，文案区分持平/涨跌/去年同期为 0', () => {
    expect(yoyRate(4, 2)).toBe(1);
    expect(yoyRate(3, 0)).toBeNull();
    expect(yoyRate(null, 2)).toBeNull();
    expect(formatYoy(yoyRate(4, 2))).toBe('+100%');
    expect(formatYoy(yoyRate(9, 10))).toBe('-10%');
    expect(formatYoy(yoyRate(1, 3))).toBe('-66.7%');
    expect(formatYoy(yoyRate(5, 5))).toBe('持平');
    expect(formatYoy(null, 3, 0)).toBe('去年同期为 0');
    expect(formatYoy(null, 0, 0)).toBe('—');
  });
});

describe('工单看板时间窗与同比趋势', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 11, 8, 10, 0, 0));
    useAuthStore.setState({
      username: 'period-test', projectIds: ['P1'], permissions: ['frontend:admin:other:show'],
    });
    vi.mocked(fetchDashboardSummaryAll).mockResolvedValue({
      tickets: { total: 66, pending_count: 6, overdue_count: 0, resolved_rate: 0, by_status: { ...emptyStatus, new: 66 } },
      source: { by_type: [{ key: 'bug', count: 66 }] },
      response_time: { total: 66, responded: 0, by_bucket: [] },
      avg_close_time: { by_type: [] },
    } as unknown as Awaited<ReturnType<typeof fetchDashboardSummaryAll>>);
    // ④ 全量口径组织分布（公司下拉选项也来自这里）
    vi.mocked(fetchTicketCreatorOrgAnalysis).mockResolvedValue({
      dimension: 'company',
      companies: [{ id: 'C1', name: '甲公司' }],
      by_org: [{ label: '甲公司', count: 66 }],
    });
    vi.mocked(fetchTicketPeriodStats).mockReset();
    vi.mocked(fetchTicketPeriodStats).mockResolvedValue(buildStats());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('默认「全部」口径：不请求周期接口、不画趋势图、无周期导航', async () => {
    expect(todayIso()).toBe(TODAY);
    await renderPage();
    expect(screen.getByRole('tab', { name: '全部' })).toHaveAttribute('aria-selected', 'true');
    expect(fetchTicketPeriodStats).not.toHaveBeenCalled();
    expect(screen.queryByTestId('trend-chart')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('上一周期')).not.toBeInTheDocument();
    expect(screen.getByText('工单总数')).toBeInTheDocument();
  });

  it('切到「月」：时间筛选只影响趋势图，四张环图/条形图保持全量口径', async () => {
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '月' })); });
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年12月'));
    expect(fetchTicketPeriodStats).toHaveBeenCalledWith('month', TODAY, 10, ['P1'], undefined, undefined);

    // ① 工单监测保持全量口径：中心「工单总数」、全量 66（监测/类型/组织三张环图中心），无「本期新增」对照行与同比角标
    expect(screen.getByText('工单总数', { selector: '.mac-donut__label' })).toBeInTheDocument();
    expect(screen.getAllByText('66', { selector: '.mac-donut__value' })).toHaveLength(3);
    expect(legendRow('待处理', 'li')).toHaveTextContent('66');
    expect(screen.queryByText('本期新增')).not.toBeInTheDocument();
    // ② 类型颜色图例：全量口径占比 100%（全量 66/66，而非窗口内 3/4=75%），无同比角标
    expect(legendRow('缺陷', '.mac-donut-legend__item')).toHaveTextContent('100%');
    expect(screen.queryByText('+50%')).not.toBeInTheDocument();
    // ③ 响应时间：无「平均响应」对照行；④ 组织图例：全量 66
    expect(screen.queryByText('平均响应')).not.toBeInTheDocument();
    expect(within(legendRow('甲公司', 'li')).getByText('66')).toBeInTheDocument();

    // 趋势图横坐标 = 窗口内各期（窗口 1 个月 → 只有 2026-12 一期），四张趋势图落地
    const options = chartOptions();
    expect(options).toHaveLength(4);
    const xLabels = options.map((o) => (o.xAxis as { data: string[] }).data);
    for (const labels of xLabels) expect(labels).toEqual(['2026-12']);
    // 工单监测：本期实线 + 去年同期虚线
    const ticketSeries = options[0].series as { name: string; data: unknown[]; lineStyle?: { type?: string } }[];
    expect(ticketSeries.map((s) => s.name)).toEqual(['本期', '去年同期']);
    expect(ticketSeries[0].data).toEqual([4]);
    expect(ticketSeries[1].data).toEqual([2]);
    expect(ticketSeries[1].lineStyle?.type).toBe('dashed');
    // 类型分布：按类型堆叠柱 + 去年同期合计线
    const typeSeries = options[1].series as { name: string; type: string; stack?: string; data: unknown[] }[];
    expect(typeSeries.map((s) => s.name)).toEqual(['缺陷', '问题', '去年同期合计']);
    expect(typeSeries[0].stack).toBe('current');
    expect(typeSeries[2].data).toEqual([2]);
    // 响应时间：只画 avg_minutes
    const respSeries = options[2].series as { data: unknown[] }[];
    expect(respSeries[0].data).toEqual([20]);
    // 组织分布：按组织堆叠
    const orgSeries = options[3].series as { name: string }[];
    expect(orgSeries.map((s) => s.name)).toEqual(['甲公司', '未分配公司', '其他', '去年同期合计']);
  });

  it('周期导航：‹ 往前翻一期重新请求，本期含今天时 › 不可用，离开本期后可「回到本期」', async () => {
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '月' })); });
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年12月'));
    // 返回的窗口 end 为 2027-01-01 > 今天（2026-12-08）→ 本期含今天：› 禁用、无「回到本期」
    expect(screen.getByLabelText('下一周期')).toBeDisabled();
    expect(screen.queryByText('回到本期')).not.toBeInTheDocument();

    const prevStats = buildStats({
      window: period('2026-11', '2026年11月', '2026-11-01', '2026-12-01'),
      compare_window: period('2025-11', '2025年11月', '2025-11-01', '2025-12-01'),
    });
    vi.mocked(fetchTicketPeriodStats).mockResolvedValue(prevStats);
    await act(async () => { fireEvent.click(screen.getByLabelText('上一周期')); });
    // 默认窗口 10 个月：‹ 往前平移 10 个月
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['month', '2026-02-01', 10, ['P1'], undefined, undefined]);
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年11月'));
    expect(screen.getByLabelText('下一周期')).toBeEnabled();

    await act(async () => { fireEvent.click(screen.getByText('回到本期')); });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['month', TODAY, 10, ['P1'], undefined, undefined]);
    expect(fetchTicketPeriodStats).toHaveBeenCalledTimes(3);
  });

  it('公司下拉切换维度时周期接口同步带上 company_id（趋势图按部门维度）；切回「全部」隐藏趋势图', async () => {
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '月' })); });
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年12月'));
    await act(async () => {
      fireEvent.change(screen.getByDisplayValue('全部公司'), { target: { value: 'C1' } });
    });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['month', TODAY, 10, ['P1'], 'C1', undefined]);

    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '全部' })); });
    expect(screen.queryByTestId('trend-chart')).not.toBeInTheDocument();
    expect(screen.getByText('工单总数')).toBeInTheDocument();
    expect(legendRow('待处理', 'li')).toHaveTextContent('66');
  });

  it('下拉选「除智能规划研究院」：全量与周期接口带上 exclude_dept，标题标注排除项，仍按公司维度', async () => {
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '月' })); });
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年12月'));
    await act(async () => {
      fireEvent.change(screen.getByDisplayValue('全部公司'), { target: { value: EXCLUDE_ZHINENG } });
    });
    expect(vi.mocked(fetchTicketCreatorOrgAnalysis).mock.calls.at(-1))
      .toEqual([['P1'], undefined, '智能规划研究院']);
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1))
      .toEqual(['month', TODAY, 10, ['P1'], undefined, '智能规划研究院']);
    // 标题标注排除项，维度仍为公司（非部门）
    expect(screen.getByText('提单人公司分布（除智能规划研究院）')).toBeInTheDocument();
    expect(screen.queryByText('提单人部门分布')).not.toBeInTheDocument();
  });

  it('时间窗大小：默认 10、快捷预设与自定义输入任意值、翻页按窗口长度平移、切粒度重置', async () => {
    vi.mocked(fetchTicketPeriodStats).mockResolvedValue(buildStats({ granularity: 'day' }));
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '日' })); });
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('2026年12月'));
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['day', TODAY, 10, ['P1'], undefined, undefined]);

    // 快捷预设：日粒度 3天/7天/14天；默认 10 不在预设中（无选中胶囊），点击 3天 快速设置
    const windowGroup = screen.getByRole('group', { name: '时间窗大小' });
    expect(within(windowGroup).queryByRole('button', { name: '1天' })).not.toBeInTheDocument();
    expect(within(windowGroup).getByRole('button', { name: '14天' })).toBeInTheDocument();
    await act(async () => { fireEvent.click(within(windowGroup).getByRole('button', { name: '3天' })); });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['day', TODAY, 3, ['P1'], undefined, undefined]);

    // 自定义输入任意大小：输入 5 → 失焦提交 window_size=5
    const input = within(windowGroup).getByRole('spinbutton', { name: '自定义时间窗大小' });
    await act(async () => {
      fireEvent.change(input, { target: { value: '5' } });
      fireEvent.blur(input);
    });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['day', TODAY, 5, ['P1'], undefined, undefined]);

    // 超过粒度上限自动夹紧：999 → 366，输入框同步显示生效值
    await act(async () => {
      fireEvent.change(input, { target: { value: '999' } });
      fireEvent.blur(input);
    });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['day', TODAY, 366, ['P1'], undefined, undefined]);
    expect(input).toHaveValue(366);

    // 非法输入恢复当前窗口值，不发起新请求
    const callsBefore = vi.mocked(fetchTicketPeriodStats).mock.calls.length;
    await act(async () => {
      fireEvent.change(input, { target: { value: '' } });
      fireEvent.blur(input);
    });
    expect(input).toHaveValue(366);
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.length).toBe(callsBefore);

    // 翻页按窗口长度平移：‹ → 锚点往前 366 天
    await act(async () => { fireEvent.click(screen.getByLabelText('上一周期')); });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['day', '2025-12-07', 366, ['P1'], undefined, undefined]);

    // 切回月粒度：窗口大小重置为默认 10，输入框同步（月预设 4/6/8 个月）
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '月' })); });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls.at(-1)).toEqual(['month', '2025-12-07', 10, ['P1'], undefined, undefined]);
    const monthGroup = screen.getByRole('group', { name: '时间窗大小' });
    expect(within(monthGroup).getByRole('spinbutton', { name: '自定义时间窗大小' })).toHaveValue(10);
    expect(within(monthGroup).getByRole('button', { name: '8个月' })).toBeInTheDocument();

    // 回到「全部」：窗口选择器消失
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '全部' })); });
    expect(screen.queryByRole('group', { name: '时间窗大小' })).not.toBeInTheDocument();
  });

  it('全量权限用户不传项目范围；接口失败保留上一次结果并提示', async () => {
    useAuthStore.setState({ username: 'admin-test', projectIds: [], permissions: ['admin'] });
    vi.mocked(fetchTicketPeriodStats).mockRejectedValueOnce(new Error('boom'));
    await renderPage();
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: '周' })); });
    expect(vi.mocked(fetchTicketPeriodStats).mock.calls[0]).toEqual(['week', TODAY, 10, undefined, undefined, undefined]);
    await waitFor(() => expect(screen.getByTestId('period-title')).toHaveTextContent('加载失败'));
    expect(screen.queryByTestId('trend-chart')).not.toBeInTheDocument();
  });
});
