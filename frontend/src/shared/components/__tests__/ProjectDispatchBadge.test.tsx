import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import ProjectDispatchBadge from '../ProjectDispatchBadge';
import { loadInfoNodes } from '@/shared/utils/projectInfoTree';

// 只验证逻辑，不渲染真实浮层
vi.mock('tdesign-mobile-react', () => ({
  Popup: ({ visible, children }: { visible?: boolean; children?: React.ReactNode }) =>
    (visible ? <div>{children}</div> : null),
}));

vi.mock('@/shared/utils/projectInfoTree', () => ({
  loadInfoNodes: vi.fn(),
}));

const node = (node_key: string, value: unknown) => ({
  id: node_key,
  project_id: null,
  parent_id: null,
  title: node_key,
  content_type: 'text',
  value,
  sort_order: 0,
  created_at: '',
  node_key,
});

describe('ProjectDispatchBadge（帮我分析旁的调度版本入口）', () => {
  beforeEach(() => {
    vi.mocked(loadInfoNodes).mockReset();
  });

  it('显示调度版本，点击展开项目信息', async () => {
    vi.mocked(loadInfoNodes).mockResolvedValue([
      node('dispatch_software.version.number', 'v2.4.0'),
      node('hardware.vehicle.model_1', { selected: 'XQE', options: ['XQE', 'XPL'] }),
      node('hardware.vehicle.model_1.quantity', '2'),
      node('hardware.vehicle.total_count', '4'),
      node('personnel.implementation', '张三'),
      node('personnel.customer_contact', '王五'),
      node('vehicle_software.version', '3.1.0'),
    ] as never);

    render(<ProjectDispatchBadge projectId="P1" contactName="李四" />);

    const chip = await screen.findByRole('button', { name: /USP 调度版本 v2\.4\.0/ });
    expect(screen.getByText('USP v2.4.0')).toBeInTheDocument();

    fireEvent.click(chip);

    expect(screen.getByText('项目信息')).toBeInTheDocument();
    expect(screen.getByText('项目对接人')).toBeInTheDocument();
    expect(screen.getByText('李四')).toBeInTheDocument();
    expect(screen.getByText('张三')).toBeInTheDocument();
    expect(screen.getByText('王五')).toBeInTheDocument();
    expect(screen.getByText('XQE × 2')).toBeInTheDocument();
    expect(screen.getByText('总车数')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument();
    expect(screen.getByText('3.1.0')).toBeInTheDocument();
  });

  it('未选择车型时只显示总车数，不把总数当车型', async () => {
    vi.mocked(loadInfoNodes).mockResolvedValue([
      node('dispatch_software.version.number', 'v3.2.1'),
      node('hardware.vehicle.model_1', { selected: '', options: ['XCD301'] }),
      node('hardware.vehicle.total_count', '22'),
    ] as never);

    render(<ProjectDispatchBadge projectId="P13" />);
    fireEvent.click(await screen.findByRole('button', { name: /USP 调度版本 v3\.2\.1/ }));

    expect(screen.queryByText('车型')).toBeNull();
    expect(screen.getByText('总车数')).toBeInTheDocument();
    expect(screen.getByText('22')).toBeInTheDocument();
  });

  it('版本号为 v 前缀时不重复加 v', async () => {
    vi.mocked(loadInfoNodes).mockResolvedValue([
      node('dispatch_software.version.number', '2.6.4'),
    ] as never);

    render(<ProjectDispatchBadge projectId="P1" />);
    expect(await screen.findByText('USP v2.6.4')).toBeInTheDocument();
  });

  it('档案里没有调度版本时不渲染', async () => {
    vi.mocked(loadInfoNodes).mockResolvedValue([
      node('hardware.vehicle.total_count', '4'),
    ] as never);

    const { container } = render(<ProjectDispatchBadge projectId="P1" />);
    await waitFor(() => expect(loadInfoNodes).toHaveBeenCalledTimes(1));
    expect(container.querySelector('.project-dispatch-badge')).toBeNull();
  });

  it('未关联项目时不请求', () => {
    render(<ProjectDispatchBadge projectId="" />);
    expect(loadInfoNodes).not.toHaveBeenCalled();
  });
});
