// 快速提单版本面板（ORS-1332）：常用 4 选项（当前/两个历史/其他）与选择回调。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react';

const mockFetchVersions = vi.fn();
vi.mock('@/api/usp', () => ({
  fetchUspManagedVersions: () => mockFetchVersions(),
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

/** 后台管理（USP 产品 → 新增版本）只维护版本号 */
function managed(ids: string[], current: string | null = ids[0] || null) {
  return { items: ids.map((version_id) => ({ version_id })), current_version_id: current, can_edit: true };
}

const MANAGED = managed(['2.10.3', '2.10.2', '2.10.1', '2.10.0', '2.11.0']);

describe('QuickVersionSheet', () => {
  beforeEach(() => {
    cleanup();
    versionState.current = '2.10.3';
    mockFetchVersions.mockReset();
    mockFetchVersions.mockResolvedValue(MANAGED);
  });

  it('展示当前版本 + 两个历史版本 + 待定 + 以往版本', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.10.3')).toBeTruthy());
    expect(screen.getByText('当前版本（在测）')).toBeTruthy();
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.getByText('v2.10.1')).toBeTruthy();
    expect(screen.getByText('版本待定')).toBeTruthy();
    expect(screen.getByText('以往版本…')).toBeTruthy();
    expect(screen.queryByText('v2.10.0')).toBeNull();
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
    expect(screen.queryByText('v2.9.0')).toBeNull();
    expect(screen.queryByText('v2.11.0')).toBeNull();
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
    fireEvent.click(screen.getByText('以往版本…'));
    const oldRow = await screen.findByText('v2.11.0');
    expect(within(oldRow.closest('button')!).getByText('历史版本')).toBeTruthy();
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

  it('以往版本 → 展开完整列表', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    fireEvent.click(await screen.findByText('以往版本…'));
    expect(await screen.findByText('v2.10.0')).toBeTruthy();
    expect(screen.getByText('计划中')).toBeTruthy();
  });
});
