import { Children, isValidElement, type ReactNode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/wxpay';
import WxpayRewardManage from '../WxpayRewardManage';

vi.mock('@/api/wxpay', async (original) => ({ ...await original<typeof import('@/api/wxpay')>(),
  fetchAdminRewards: vi.fn(), fetchAdminRewardStats: vi.fn(), fetchAdminBills: vi.fn(), fetchAdminBillStats: vi.fn(),
  fetchAdminUserOptions: vi.fn(), withdrawAdminReward: vi.fn(),
}));
vi.mock('@/stores/auth', () => ({ useAuthStore: (selector: (state: { hasPermission: (permission: string) => boolean }) => boolean) =>
  selector({ hasPermission: (permission) => permission === 'frontend:admin:wxpay-rewards:show' }) }));
vi.mock('../ArchiveFinanceDetail', () => ({ default: () => null }));
vi.mock('tdesign-mobile-react', () => ({
  Navbar: ({ title }: { title: string }) => <h1>{title}</h1>,
  Loading: () => <span>加载中</span>, Toast: vi.fn(), Dialog: () => null,
  Input: ({ value, onChange, placeholder }: { value: string; onChange: (value: string) => void; placeholder?: string }) =>
    <input value={value} onChange={(event) => onChange(event.target.value)} placeholder={placeholder} />,
  Button: ({ children, disabled, loading, onClick }: { children: ReactNode; disabled?: boolean; loading?: boolean; onClick?: () => void }) =>
    <button disabled={disabled || loading} onClick={onClick}>{children}</button>,
  Tabs: ({ children, value }: { children: ReactNode; value: string }) => <div>{Children.toArray(children).filter((child) =>
    isValidElement<{ value: string }>(child) && child.props.value === value)}</div>,
  TabPanel: ({ children }: { children: ReactNode }) => <section>{children}</section>,
  Checkbox: () => null, Switch: () => null,
}));

const reward: api.AdminRewardItem = { id: 'bonus1', user_id: 'final-assignee', openid: '', amount: 1250,
  scene_name: '题目审核奖励', reward_desc: '题目审核：充电检查规范', remark: '', source_type: 'learning_review',
  source_id: '123', role: 'assignee', status: 'pending_audit', created_at: '2026-12-04T01:00:00' };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.fetchAdminRewards).mockResolvedValue({ items: [reward], total: 1, page: 1, size: 20 });
  vi.mocked(api.fetchAdminRewardStats).mockResolvedValue({ pending_audit_count: 1, pending_audit_amount: 1250,
    rejected_count: 0, pending_count: 0, withdrawing_count: 0, success_count: 0, expired_count: 0 });
  vi.mocked(api.fetchAdminBills).mockResolvedValue({ items: [], total: 0, page: 1, size: 20 });
  vi.mocked(api.fetchAdminBillStats).mockResolvedValue({ total: 0, open_count: 0, terminal_count: 0, by_state: {} });
  vi.mocked(api.fetchAdminUserOptions).mockResolvedValue({ items: [], total: 0, truncated: false });
});

describe('题目审核奖励同步到奖励管理', () => {
  it('显示工单、最终接单人、奖金与状态，并能按来源筛选', async () => {
    render(<MemoryRouter><WxpayRewardManage /></MemoryRouter>);
    expect(await screen.findByText('¥12.50')).toBeInTheDocument();
    expect(screen.getByText('接单人 final-assignee')).toBeInTheDocument();
    expect(screen.getByText(/题目审核奖励｜工单 123｜题目审核：充电检查规范/)).toBeInTheDocument();
    expect(screen.getAllByText('待财务审核').length).toBeGreaterThan(0);
    const source = screen.getByRole('combobox', { name: '奖励来源' });
    expect(within(source).getByRole('option', { name: '题目审核奖励' })).toHaveValue('learning_review');
    fireEvent.change(source, { target: { value: 'learning_review' } });
    await waitFor(() => expect(api.fetchAdminRewards).toHaveBeenLastCalledWith(expect.objectContaining({ source_type: 'learning_review' })));
    expect(api.withdrawAdminReward).not.toHaveBeenCalled();
  });
});
