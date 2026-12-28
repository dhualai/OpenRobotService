import type { ReactNode } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/profile';
import { useAuthStore } from '@/stores/auth';
import UserProfile from '../admin/UserProfile';

vi.mock('tdesign-mobile-react', () => ({
  Input: ({ value, placeholder }: { value?: string; placeholder?: string }) => <input readOnly value={value ?? ''} placeholder={placeholder} />,
  Button: ({ children, disabled, onClick }: { children: ReactNode; disabled?: boolean; onClick?: () => void }) => <button disabled={disabled} onClick={onClick}>{children}</button>,
  Dialog: vi.fn(), Toast: vi.fn(), Popup: () => null,
}));
vi.mock('@/shared/components/ClearableInput', () => ({ default: () => <input /> }));
vi.mock('@/shared/components/FilterableSelect', () => ({
  default: ({ title, value, options, onChange }: { title: string; value: string; options: string[]; onChange: (value: string) => void }) => (
    <select aria-label={title} value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="" />
      {options.map((option) => <option key={option}>{option}</option>)}
    </select>
  ),
}));
vi.mock('@/shared/utils/wechatJsSdk', () => ({ setupWechatShare: vi.fn() }));
vi.mock('@/api/profile', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/profile')>(),
  getMyProfile: vi.fn(), getProfileOptions: vi.fn(), getMyTimezone: vi.fn(),
  generateUspUsername: vi.fn(), detectTimezone: vi.fn(), updateMyProfile: vi.fn(), submitDepartmentJoinRequest: vi.fn(),
}));

beforeEach(() => {
  vi.clearAllMocks();
  useAuthStore.setState({ isLoggedIn: true, username: 'profile-viewer', name: '个人用户', avatarResourceId: null, permissions: ['user'], isAdmin: false });
  vi.mocked(api.getMyProfile).mockResolvedValue({ id: 'profile-viewer', username: 'profile-viewer',
    name: '个人用户', status: 'active', external_credentials: { usp: { username: 'profile-viewer', password: '-' } } });
  vi.mocked(api.getProfileOptions).mockResolvedValue({ companies: [], departments_by_company: {}, my_pending: { companies: [], departments: [] } });
  vi.mocked(api.generateUspUsername).mockResolvedValue('profile-viewer');
  vi.mocked(api.detectTimezone).mockReturnValue('Asia/Shanghai');
});

it('选择受限部门时提交申请，不直接保存组织归属', async () => {
  vi.mocked(api.getMyTimezone).mockResolvedValue({ timezone: null, locked: false, source: null,
    updated_at: null, system_default: 'Asia/Shanghai' });
  vi.mocked(api.getProfileOptions).mockResolvedValue({
    companies: [{ id: 'company', name: '研发公司', status: 'approved' }],
    departments_by_company: { 研发公司: [{ id: 'institute', name: '智能规划研究院', status: 'approved', requires_join_approval: true }] },
    my_pending: { companies: [], departments: [] },
  });
  vi.mocked(api.submitDepartmentJoinRequest).mockResolvedValue({ ticket_id: 42 });
  render(<MemoryRouter><UserProfile /></MemoryRouter>);
  await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).not.toBeDisabled());
  fireEvent.change(screen.getByRole('combobox', { name: '选择公司' }), { target: { value: '研发公司' } });
  fireEvent.change(screen.getByRole('combobox', { name: '选择部门' }), { target: { value: '智能规划研究院' } });
  fireEvent.click(screen.getByRole('button', { name: '提交加入申请' }));
  await waitFor(() => expect(api.submitDepartmentJoinRequest).toHaveBeenCalledWith('institute'));
  expect(api.updateMyProfile).not.toHaveBeenCalled();
  expect(await screen.findByText(/申请工单 #42 已提交/)).toBeInTheDocument();
});

describe('个人中心通知时区来源', () => {
  it.each([
    { source: null, label: '未设置（按系统默认 Asia/Shanghai）' },
    { source: '', label: '未设置（按系统默认 Asia/Shanghai）' },
    { source: 'unknown', label: '未设置（按系统默认 Asia/Shanghai）' },
    { source: 'browser', label: '设备自动上报' },
    { source: 'manual', label: '手动设置' },
    { source: 'system', label: '系统默认' },
  ])('来源为$source时显示$label', async ({ source, label }) => {
    vi.mocked(api.getMyTimezone).mockResolvedValue({ timezone: null, locked: false, source,
      updated_at: null, system_default: 'Asia/Shanghai' });
    render(<MemoryRouter><UserProfile /></MemoryRouter>);
    await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).not.toBeDisabled());
    expect(screen.getByText(`来源：${label}`)).toBeInTheDocument();
    expect(api.getMyTimezone).toHaveBeenCalledOnce();
  });

  it('获取时区失败时仍展示未设置提示且不阻止个人信息加载', async () => {
    vi.mocked(api.getMyTimezone).mockRejectedValue(new Error('时区暂不可用'));
    render(<MemoryRouter><UserProfile /></MemoryRouter>);
    await waitFor(() => expect(screen.getByRole('button', { name: '保存' })).not.toBeDisabled());
    expect(screen.getByText('来源：未设置（按系统默认 Asia/Shanghai）')).toBeInTheDocument();
  });
});
