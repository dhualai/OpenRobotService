// 快速提单版本面板（ORS-1332）：当前版本 + 未来计划版本 + 最近历史 + 版本待定 + 全部版本。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react';

const mockFetchVersions = vi.fn();
const mockFetchMembers = vi.fn();
vi.mock('@/api/usp', () => ({
  fetchUspManagedVersions: () => mockFetchVersions(),
  fetchUspVersions: async () => ({ versions: [] }),
  fetchUspMembers: (...args: unknown[]) => mockFetchMembers(...args),
}));

// 日历周版本（默认 2.10.3，便于复用原有用例；单测可改成 2.11.1 验证本周版本）
const versionState = vi.hoisted(() => ({ current: '2.10.3' }));
vi.mock('@/shared/utils/uspVersion', () => ({
  uspVersionForDate: () => versionState.current,
  uspVersionStatus: (version: string) => {
    const parts = version.split('.').map(Number);
    const current = versionState.current.split('.').map(Number);
    for (let i = 0; i < 3; i += 1) {
      if (parts[i] !== current[i]) return parts[i] > current[i] ? '计划中' : '历史';
    }
    return '当前';
  },
}));

import QuickVersionSheet from '../QuickVersionSheet';
import { useAuthStore } from '@/stores/auth';
import { KB_DEPARTMENT_ID } from '@/shared/constants/kbDepartment';

/** 后台管理（USP 产品 → 新增版本）只维护版本号 */
function managed(ids: string[], current: string | null = ids[0] || null) {
  return { items: ids.map((version_id) => ({ version_id })), current_version_id: current, can_edit: true };
}

const MANAGED = managed(['2.10.3', '2.10.2', '2.10.1', '2.10.0', '2.11.0']);
const WEEKLY = {
  ...MANAGED,
  items: [
    { version_id: '2.10.3', status: '当前', development_start: '2026-11-23T09:00:00+08:00' },
    { version_id: '2.10.2', status: '历史', development_start: '2026-11-16T09:00:00+08:00' },
    { version_id: '2.10.1', status: '历史', development_start: '2026-11-09T09:00:00+08:00' },
  ],
  next_refresh_at: '2026-11-30T09:00:00+08:00',
};

describe('QuickVersionSheet', () => {
  beforeEach(() => {
    cleanup();
    useAuthStore.setState({ userId: '', departmentId: 'migrated-dept', uspProductAccess: true, canSubmitUspBaseline: false });
    versionState.current = '2.10.3';
    mockFetchVersions.mockReset();
    mockFetchVersions.mockResolvedValue(MANAGED);
    mockFetchMembers.mockReset();
  });

  it.each(['缺上周版本', '角色读取失败', '只有其他账号是测试人员'])('Bug 单无法默认选上周（%s），仍可手选或待定', async (scenario) => {
    useAuthStore.setState({ userId: 'login-user' });
    if (scenario === '缺上周版本') {
      mockFetchVersions.mockResolvedValue({ ...WEEKLY, items: WEEKLY.items.filter(({ version_id }) => version_id !== '2.10.2') });
    } else {
      mockFetchVersions.mockResolvedValue(WEEKLY);
      if (scenario === '角色读取失败') mockFetchMembers.mockRejectedValue(new Error('人员列表暂不可用'));
      else mockFetchMembers.mockResolvedValue({ items: [{ user_id: 'other-user', role: '测试' }] });
    }
    const onConfirm = vi.fn();
    render(<QuickVersionSheet visible preferPreviousForBug onClose={() => {}} onConfirm={onConfirm} />);
    expect(await screen.findByText('v2.10.3')).toBeInTheDocument();
    expect(onConfirm).not.toHaveBeenCalled();
    if (scenario === '缺上周版本') expect(mockFetchMembers).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /版本待定/ }));
    expect(onConfirm).toHaveBeenCalledWith({ kind: 'pending' });
  });

  it('选版面板关闭后不使用迟到的测试角色结果生成草稿', async () => {
    useAuthStore.setState({ userId: 'login-user' });
    mockFetchVersions.mockResolvedValue(WEEKLY);
    let resolveMembers!: (value: { items: { user_id: string; role: string }[] }) => void;
    mockFetchMembers.mockReturnValue(new Promise((resolve) => { resolveMembers = resolve; }));
    const onConfirm = vi.fn();
    const panel = render(<QuickVersionSheet visible preferPreviousForBug onClose={() => {}} onConfirm={onConfirm} />);
    await waitFor(() => expect(mockFetchMembers).toHaveBeenCalled());
    panel.rerender(<QuickVersionSheet visible={false} preferPreviousForBug onClose={() => {}} onConfirm={onConfirm} />);
    resolveMembers({ items: [{ user_id: 'login-user', role: '测试' }] });
    await Promise.resolve();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('展示当前版本 + 全部未来计划版本 + 最近两个历史版本 + 待定 + 全部版本', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.10.3')).toBeTruthy());
    expect(screen.getByText('当前版本（在测）')).toBeTruthy();
    expect(screen.getByText('未来版本（计划中）')).toBeTruthy();
    // 2.11.0 大于当前版本，按日历口径属于计划中 → 直接展示，不再藏在以往版本里
    expect(screen.getByText('v2.11.0')).toBeTruthy();
    expect(screen.getByText('最近历史版本')).toBeTruthy();
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.getByText('v2.10.1')).toBeTruthy();
    expect(screen.getByText('版本待定')).toBeTruthy();
    expect(screen.getByText('全部版本…')).toBeTruthy();
    expect(screen.queryByText('v2.10.0')).toBeNull();
  });

  it('未来版本按后台计划开发时间排序并显示日期标签，可直接点选', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    mockFetchVersions.mockResolvedValue({
      items: [
        { version_id: '3.0.1', status: '计划中', development_start: '2027-01-11T09:00:00+08:00' },
        { version_id: '2.11.5', status: '计划中', development_start: '2026-12-28T09:00:00+08:00' },
        { version_id: '3.0.0', status: '计划中', development_start: '2027-01-04T09:00:00+08:00' },
        { version_id: '2.11.4', status: '当前' },
        { version_id: '2.11.3', status: '历史' },
      ],
      current_version_id: '2.11.4',
      can_edit: true,
    });
    render(<QuickVersionSheet visible onClose={() => {}} onConfirm={onConfirm} />);
    await waitFor(() => expect(screen.getByText('v2.11.5')).toBeTruthy());
    const items = screen.getAllByRole('button').filter((b) => b.textContent?.includes('计划中'));
    const futureTexts = items.map((b) => b.textContent || '');
    expect(futureTexts[0]).toContain('v2.11.5');
    expect(futureTexts[0]).toContain('计划中 · 2026-12-28');
    expect(futureTexts[1]).toContain('v3.0.0');
    expect(futureTexts[1]).toContain('计划中 · 2027-01-04');
    expect(futureTexts[2]).toContain('v3.0.1');
    fireEvent.click(screen.getByText('v2.11.5').closest('button')!);
    await waitFor(() => expect(onConfirm).toHaveBeenCalledWith({
      kind: 'version', id: '2.11.5', semver: '2.11.5',
    }));
  });

  it('历史两个按版本号紧邻当前', async () => {
    mockFetchVersions.mockResolvedValue(
      managed(['2.10.3', '2.10.2', '2.10.1', '2.9.0', '2.11.0']),
    );
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.10.3')).toBeTruthy());
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.getByText('v2.10.1')).toBeTruthy();
    // 2.11.0 属于未来计划版本，仍展示；2.9.0 更老，收在全部版本里
    expect(screen.getByText('v2.11.0')).toBeTruthy();
    expect(screen.queryByText('v2.9.0')).toBeNull();
  });

  it('当前版本以后台 current_version_id 为准，不再用日历公式（回归 2.11.x）', async () => {
    // 今天的日历口径会算成 2.11.0，但后台按发布日期得出的当前版本是 2.11.2
    versionState.current = '2.11.0';
    mockFetchVersions.mockResolvedValue({
      items: ['2.11.2', '2.11.1', '2.11.0', '2.10.3', '2.10.2'].map((version_id) => ({
        version_id,
        status: version_id === '2.11.2' ? '当前' : '历史',
      })),
      current_version_id: '2.11.2',
      can_edit: true,
    });
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.11.2')).toBeTruthy());
    expect(screen.getByText('v2.11.1')).toBeTruthy();
    expect(screen.getByText('v2.11.0')).toBeTruthy();
    expect(screen.getByText('当前版本（在测）')).toBeTruthy();
    expect(screen.queryByText('v2.10.3')).toBeNull();

    // 展开完整列表：老版本按后台状态标「历史」，不能被日历公式标成「当前」
    fireEvent.click(screen.getByText('全部版本…'));
    const oldRow = await screen.findByText('v2.11.0');
    expect(within(oldRow.closest('button')!).getByText('历史版本')).toBeTruthy();
    expect(screen.getByText('v2.10.3')).toBeTruthy();
  });

  it('本周日历版本不在后台版本列表时，当前版本仍显示本周版本', async () => {
    versionState.current = '2.11.1';
    mockFetchVersions.mockResolvedValue(
      // 后台没有本周（2.11.1）的 release → current_version_id 为空，走日历兜底
      managed(['2.10.3', '2.10.2', '2.9.0'], null),
    );
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    // 2.11.1 不在 mock 的 release 列表里，也要作为当前版本出现
    await waitFor(() => expect(screen.getByText('v2.11.1')).toBeTruthy());
    expect(screen.getByText('当前版本（在测）')).toBeTruthy();
    // 历史 = 紧邻 2.11.1 的两个（mock 里是 2.10.3/2.10.2）
    expect(screen.getByText('v2.10.3')).toBeTruthy();
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.queryByText('v2.9.0')).toBeNull();
  });

  it('点选当前版本 → 回调 {kind:version, id, semver}', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={onConfirm} />,
    );
    const item = await screen.findByText('v2.10.3');
    fireEvent.click(item.closest('button')!);
    await waitFor(() => expect(onConfirm).toHaveBeenCalledWith({
      kind: 'version', id: '2.10.3', semver: '2.10.3',
    }));
  });

  it('点选版本待定 → 回调 {kind:pending}', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={onConfirm} />,
    );
    const item = await screen.findByText('版本待定');
    fireEvent.click(item.closest('button')!);
    await waitFor(() => expect(onConfirm).toHaveBeenCalledWith({ kind: 'pending' }));
  });

  it('全部版本 → 展开完整列表展示全部历史与计划中版本', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    fireEvent.click(await screen.findByText('全部版本…'));
    expect(await screen.findByText('v2.10.0')).toBeTruthy();
    expect(screen.getAllByText('历史版本').length).toBeGreaterThan(0);
    expect(screen.getByText('v2.11.0')).toBeTruthy();
  });

  it('无产品访问权限只能选版本待定，不展示具体版本', async () => {
    useAuthStore.setState({ departmentId: KB_DEPARTMENT_ID, uspProductAccess: false, canSubmitUspBaseline: true });
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={onConfirm} />,
    );
    expect(screen.getByText(/选择具体 USP 版本需要 USP／ORS 产品访问权限/)).toBeTruthy();
    expect(screen.queryByText('v2.10.3')).toBeNull();
    expect(screen.queryByText('全部版本…')).toBeNull();
    fireEvent.click(screen.getByText('版本待定').closest('button')!);
    await waitFor(() => expect(onConfirm).toHaveBeenCalledWith({ kind: 'pending' }));
    expect(mockFetchVersions).not.toHaveBeenCalled();
  });
});
