import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/api/dashboard', () => ({
  fetchDashboardSummaryAll: vi.fn(),
  fetchDarLatest: vi.fn().mockResolvedValue(null),
  fetchTicketCreatorOrgAnalysis: vi.fn().mockResolvedValue({ dimension: 'company', companies: [], by_org: [] }),
}));
vi.mock('tdesign-mobile-react', () => ({ Navbar: () => null }));
vi.mock('../admin/QuestionModuleCard', () => ({ default: () => null }));

import { fetchDashboardSummaryAll, type TicketAgingAnalysis } from '@/api/dashboard';
import { useAuthStore } from '@/stores/auth';
import TicketDashboard from '../admin/TicketDashboard';

const aging: TicketAgingAnalysis = {
  total_open: 30,
  max_age_days: 87,
  by_bucket: [
    { key: 'within_3d', label: '≤3天', count: 12 },
    { key: 'within_7d', label: '4-7天', count: 8 },
    { key: 'within_14d', label: '8-14天', count: 5 },
    { key: 'within_30d', label: '15-30天', count: 3 },
    { key: 'over_30d', label: '>30天', count: 2 },
  ],
  top_stale: [
    { id: 101, title: '老工单A', age_days: 87, project_name: '项目X', assignee_name: '王工' },
    { id: 102, title: '老工单B', age_days: 42, project_name: '项目Y', assignee_name: null },
  ],
};

const EMPTY_TICKETS = { total: 0, pending_count: 0, overdue_count: 0, resolved_rate: 0, by_status: {} };

function mockSummaryAll(agingData: TicketAgingAnalysis) {
  vi.mocked(fetchDashboardSummaryAll).mockResolvedValue({
    tickets: EMPTY_TICKETS,
    aging: agingData,
  } as Awaited<ReturnType<typeof fetchDashboardSummaryAll>>);
}

describe('工单看板账龄积压', () => {
  beforeEach(() => {
    localStorage.clear();
    useAuthStore.setState({ username: 'aging-test', projectIds: ['P1'], permissions: [] });
  });

  it('展示五个账龄分桶、计数与百分比', async () => {
    mockSummaryAll(aging);
    await act(async () => render(<MemoryRouter><TicketDashboard /></MemoryRouter>));
    expect(screen.getByText('工单账龄积压')).toBeInTheDocument();
    for (const [label, count, percent] of [
      ['≤3天', 12, '40%'], ['4-7天', 8, '27%'], ['8-14天', 5, '17%'],
      ['15-30天', 3, '10%'], ['>30天', 2, '7%'],
    ] as const) {
      const item = screen.getByText(label).closest('li')!;
      expect(within(item).getByText(String(count))).toBeInTheDocument();
      expect(within(item).getByText(percent)).toBeInTheDocument();
    }
    // 环图中心 = 流转中总数
    expect(screen.getByText('流转中')).toBeInTheDocument();
    expect(screen.getByText('30')).toBeInTheDocument();
  });

  it('>30天桶有积压时展示红点预警与最老账龄', async () => {
    mockSummaryAll(aging);
    await act(async () => render(<MemoryRouter><TicketDashboard /></MemoryRouter>));
    expect(screen.getByTestId('aging-warning-dot')).toBeInTheDocument();
    expect(screen.getByText(/最老工单已挂 87 天/)).toBeInTheDocument();
  });

  it('无积压时不显示红点与最老账龄', async () => {
    mockSummaryAll({
      total_open: 10,
      max_age_days: 0,
      by_bucket: [
        { key: 'within_3d', label: '≤3天', count: 10 },
        { key: 'within_7d', label: '4-7天', count: 0 },
        { key: 'within_14d', label: '8-14天', count: 0 },
        { key: 'within_30d', label: '15-30天', count: 0 },
        { key: 'over_30d', label: '>30天', count: 0 },
      ],
      top_stale: [],
    });
    await act(async () => render(<MemoryRouter><TicketDashboard /></MemoryRouter>));
    expect(screen.queryByTestId('aging-warning-dot')).not.toBeInTheDocument();
    expect(screen.queryByText(/最老工单已挂/)).not.toBeInTheDocument();
    expect(screen.queryByText(/30天以上积压/)).not.toBeInTheDocument();
  });

  it('展示30天以上积压TOP并可点击跳转工单详情', async () => {
    mockSummaryAll(aging);
    await act(async () => render(
      <MemoryRouter initialEntries={['/admin/ticket-dashboard']}>
        <Routes>
          <Route path="/admin/ticket-dashboard" element={<TicketDashboard />} />
          <Route path="/tasks/:id" element={<div>工单详情页</div>} />
        </Routes>
      </MemoryRouter>,
    ));
    expect(screen.getByText('30天以上积压 TOP 2')).toBeInTheDocument();
    const items = screen.getAllByTestId('aging-stale-item');
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText('87天')).toBeInTheDocument();
    expect(within(items[0]).getByText('老工单A')).toBeInTheDocument();
    expect(within(items[0]).getByText('王工')).toBeInTheDocument();
    fireEvent.click(screen.getByText('老工单A'));
    expect(screen.getByText('工单详情页')).toBeInTheDocument();
  });

  it('点击账龄图例进入对应账龄桶明细', async () => {
    mockSummaryAll(aging);
    await act(async () => render(
      <MemoryRouter initialEntries={['/admin/ticket-dashboard']}>
        <Routes>
          <Route path="/admin/ticket-dashboard" element={<TicketDashboard />} />
          <Route path="/admin/dashboard/tickets/:status" element={<div>账龄明细页</div>} />
        </Routes>
      </MemoryRouter>,
    ));
    fireEvent.click(screen.getByText('>30天'));
    expect(screen.getByText('账龄明细页')).toBeInTheDocument();
  });

  it('旧缓存无 aging 字段时渲染空态不报错', async () => {
    vi.mocked(fetchDashboardSummaryAll).mockResolvedValue({
      tickets: EMPTY_TICKETS,
    } as Awaited<ReturnType<typeof fetchDashboardSummaryAll>>);
    await act(async () => render(<MemoryRouter><TicketDashboard /></MemoryRouter>));
    expect(screen.getByText('工单账龄积压')).toBeInTheDocument();
    // 中心标签与预警元素正常渲染（无 aging 数据时不崩、无红点）
    expect(screen.getByText('流转中')).toBeInTheDocument();
    expect(screen.queryByTestId('aging-warning-dot')).not.toBeInTheDocument();
    expect(screen.queryByText(/最老工单已挂/)).not.toBeInTheDocument();
  });
});
