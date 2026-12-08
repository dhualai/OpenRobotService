// 快速提单版本面板（ORS-1332）：常用 4 选项（当前/两个历史/其他）与选择回调。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';

const mockFetchVersions = vi.fn();
vi.mock('@/api/usp', () => ({
  fetchUspVersions: () => mockFetchVersions(),
}));

// 日历周版本（默认 2.10.3，便于复用原有用例；单测可改成 2.11.1 验证本周版本）
const versionState = vi.hoisted(() => ({ current: '2.10.3' }));
vi.mock('@/shared/utils/uspVersion', () => ({
  uspVersionForDate: () => versionState.current,
}));

import QuickVersionSheet from '../QuickVersionSheet';

const VERSIONS = [
  { id: 'usp_v2100', semver: '2.10.0', tags: [], published: true },
  { id: 'usp_v2101', semver: '2.10.1', tags: [], published: true },
  { id: 'usp_v2102', semver: '2.10.2', tags: [], published: true },
  { id: 'usp_v2103', semver: 'v2.10.3', tags: ['latest'], published: true },
  { id: 'usp_v2110', semver: 'v2.11.0', tags: ['dev'], published: false },
];

describe('QuickVersionSheet', () => {
  beforeEach(() => {
    cleanup();
    versionState.current = '2.10.3';
    mockFetchVersions.mockReset();
    mockFetchVersions.mockResolvedValue({ versions: VERSIONS, tags: {} });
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

  it('历史两个按版本号紧邻当前，不因未发布/dev 跳到 2.9.x', async () => {
    mockFetchVersions.mockResolvedValue({
      versions: [
        { id: 'usp_v2103', semver: 'v2.10.3', tags: ['latest'], published: true },
        // 2.10.2/2.10.1 未发布或被标 dev，也必须作为紧邻历史出现
        { id: 'usp_v2102', semver: 'v2.10.2', tags: [], published: false },
        { id: 'usp_v2101', semver: 'v2.10.1', tags: ['dev'], published: false },
        { id: 'usp_v290', semver: 'v2.9.0', tags: [], published: true },
        { id: 'usp_v2110', semver: 'v2.11.0', tags: ['dev'], published: false },
      ],
      tags: {},
    });
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.10.3')).toBeTruthy());
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.getByText('v2.10.1')).toBeTruthy();
    expect(screen.queryByText('v2.9.0')).toBeNull();
    expect(screen.queryByText('v2.11.0')).toBeNull();
  });

  it('本周日历版本不在 release 列表时，当前版本仍显示本周版本', async () => {
    versionState.current = '2.11.1';
    mockFetchVersions.mockResolvedValue({
      versions: [
        { id: 'usp_v2103', semver: 'v2.10.3', tags: ['latest'], published: true },
        { id: 'usp_v2102', semver: 'v2.10.2', tags: [], published: true },
        { id: 'usp_v290', semver: 'v2.9.0', tags: [], published: true },
      ],
      tags: {},
    });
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
      kind: 'version', id: 'usp_v2103', semver: 'v2.10.3',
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
    expect(screen.getByText('开发中')).toBeTruthy();
  });
});
