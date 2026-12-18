// 搬运效率分析页 · 时间段筛选
//
// 用例从界面出发断言：默认按当天单日查询；修改结束日期后按时间段请求并在信息卡片
// 展示聚合范围；开始日期晚于结束日期时自动纠偏。后端请求均以 mock 替代。
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const { mockRequest, mockNavigate } = vi.hoisted(() => ({
  mockRequest: vi.fn(),
  mockNavigate: vi.fn(),
}));

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  createRequest: () => mockRequest,
}));

vi.mock('tdesign-mobile-react', () => ({
  Toast: vi.fn(),
  Loading: () => null,
  Navbar: () => null,
  Popup: ({ children, visible }: { children?: ReactNode; visible?: boolean }) =>
    visible ? <div data-testid="popup">{children}</div> : null,
  DateTimePicker: () => null,
}));

vi.mock('react-router-dom', () => ({
  useNavigate: () => mockNavigate,
  useParams: () => ({ id: 'P-0001' }),
}));

import TransportEfficiency from '../admin/TransportEfficiency';

// 与组件内 todayStr 同逻辑，保证期望 URL 与真实时间一致
const todayStr = (): string => {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
};

const SUMMARY = {
  total_tasks: 100,
  carry_task_count: 80,
  effective_work_hours: 12.5,
  fault_hours: 0.5,
  idle_hours: 2,
  avg_error_count: 1.5,
  avg_fault_duration_minutes: 3,
  avg_carry_duration_minutes: 4,
  avg_manual_switch_count: 2,
  manual_intervention_rate: 0.1,
  updated_at: '2026-12-16 10:00:00',
};

const ROBOTS = [
  {
    robot_model: 'A型',
    carry_task_total: 40,
    effective_work_hours: 6,
    effective_efficiency: 0.15,
    fault_hours: 0.2,
    idle_hours: 1,
    avg_fault_duration_minutes: 2,
    avg_carry_duration_minutes: 3,
  },
];

// 搬运效率数据请求（排除项目名称等其它请求）
const efficiencyCalls = () =>
  mockRequest.mock.calls.filter(
    ([url]) => typeof url === 'string' && url.startsWith('/transport-efficiency/P-0001?'),
  );

beforeEach(() => {
  vi.clearAllMocks();
  mockRequest.mockImplementation(async (url: string) => {
    if (url === '/projects/P-0001') return { name: '演示项目' };
    if (url.startsWith('/transport-efficiency/P-0001?')) return { summary: SUMMARY, robots: ROBOTS };
    throw new Error(`未预期的请求: ${url}`);
  });
});

describe('搬运效率分析 · 时间段筛选', () => {
  it('默认按当天单日查询并渲染聚合指标', async () => {
    render(<TransportEfficiency />);
    await waitFor(() => expect(efficiencyCalls().length).toBeGreaterThan(0));
    expect(efficiencyCalls()[0][0]).toBe(
      `/transport-efficiency/P-0001?start_date=${todayStr()}&end_date=${todayStr()}`,
    );
    await waitFor(() => expect(screen.getByText('总任务数')).toBeTruthy());
    expect(screen.getByText('100')).toBeTruthy();
    // 单日查询不展示「共 N 天聚合」标注
    expect(screen.queryByText(/共 \d+ 天聚合/)).toBeNull();
  });

  it('修改结束日期后按时间段请求并在信息卡片展示聚合范围', async () => {
    render(<TransportEfficiency />);
    await waitFor(() => expect(efficiencyCalls().length).toBeGreaterThan(0));
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2099-01-01' } });
    await waitFor(() => {
      const urls = efficiencyCalls().map((c) => c[0]);
      expect(urls[urls.length - 1]).toBe(
        `/transport-efficiency/P-0001?start_date=${todayStr()}&end_date=2099-01-01`,
      );
    });
    const dayCount =
      Math.round((new Date('2099-01-01').getTime() - new Date(todayStr()).getTime()) / 86400000) + 1;
    await waitFor(() => expect(screen.getByText(new RegExp(`共 ${dayCount} 天聚合`))).toBeTruthy());
  });

  it('开始日期晚于结束日期时自动把结束日期同步为开始日期', async () => {
    render(<TransportEfficiency />);
    await waitFor(() => expect(efficiencyCalls().length).toBeGreaterThan(0));
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2099-02-01' } });
    await waitFor(() => {
      const urls = efficiencyCalls().map((c) => c[0]);
      expect(urls[urls.length - 1]).toBe(
        '/transport-efficiency/P-0001?start_date=2099-02-01&end_date=2099-02-01',
      );
    });
    // 结束日期筛选框被同步为开始日期
    expect(screen.getByLabelText('结束日期').getAttribute('value')).toBe('2099-02-01');
  });

  it('渲染型号对比表格的聚合数据', async () => {
    render(<TransportEfficiency />);
    await waitFor(() => expect(screen.getByText('各组数据对比')).toBeTruthy());
    expect(screen.getByText('A型')).toBeTruthy();
    expect(screen.getByText('40')).toBeTruthy();
  });
});
