// 快速提单版本面板（ORS-1332）：常用 4 选项（当前/两个历史/其他）与选择回调。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';

const mockFetchVersions = vi.fn();
vi.mock('@/api/usp', () => ({
  fetchUspVersions: () => mockFetchVersions(),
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
    mockFetchVersions.mockReset();
    mockFetchVersions.mockResolvedValue({ versions: VERSIONS, tags: {} });
  });

  it('展示当前版本 + 两个历史版本 + 其他', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText('v2.10.3')).toBeTruthy());
    expect(screen.getByText('当前版本（在测）')).toBeTruthy();
    expect(screen.getByText('v2.10.2')).toBeTruthy();
    expect(screen.getByText('v2.10.1')).toBeTruthy();
    expect(screen.getByText('其他版本…')).toBeTruthy();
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

  it('点选当前版本 → 回调 {id, semver}', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={onConfirm} />,
    );
    const item = await screen.findByText('v2.10.3');
    fireEvent.click(item.closest('button')!);
    await waitFor(() => expect(onConfirm).toHaveBeenCalledWith({
      id: 'usp_v2103', semver: 'v2.10.3',
    }));
  });

  it('其他版本 → 展开完整列表', async () => {
    render(
      <QuickVersionSheet visible onClose={() => {}} onConfirm={vi.fn()} />,
    );
    fireEvent.click(await screen.findByText('其他版本…'));
    expect(await screen.findByText('v2.10.0')).toBeTruthy();
    expect(screen.getByText('开发中')).toBeTruthy();
  });
});
