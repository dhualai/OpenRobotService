import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import VersionOverview from '../admin/versionOverview/VersionOverview';

const mocks = vi.hoisted(() => ({
  fetchUspReleaseVersions: vi.fn(),
  fetchUspReleaseDetail: vi.fn(),
  loadUspFeaturePreview: vi.fn(),
}));

vi.mock('@/api/uspRelease', () => ({
  fetchUspReleaseVersions: mocks.fetchUspReleaseVersions,
  fetchUspReleaseDetail: mocks.fetchUspReleaseDetail,
}));
vi.mock('@/pages/admin/components/uspFeaturePreview', () => ({
  loadUspFeaturePreview: mocks.loadUspFeaturePreview,
}));

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/version-management']}>
      <VersionOverview />
    </MemoryRouter>,
  );
}

describe('VersionOverview 版本全景', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
    Element.prototype.scrollIntoView = vi.fn();
    mocks.fetchUspReleaseVersions.mockResolvedValue({
      can_edit: false,
      items: [
        { version_id: '2.10.3', release_date: '2026-11-20', counts: { total: 23, requirement: 8, bug: 15 }, platforms: {}, generated: true },
        { version_id: '2.11.1', release_date: '2026-12-04', counts: { total: 33, requirement: 14, bug: 19 }, platforms: {}, generated: true },
        { version_id: '2.11.2', release_date: '2026-12-11', counts: { total: 14, requirement: 14, bug: 0 }, platforms: {}, generated: true },
      ],
    });
    mocks.fetchUspReleaseDetail.mockImplementation((id: string) => Promise.resolve({
      version_id: id,
      document: {
        content: id === '2.11.2'
          ? '# USP 2.11.2 版本说明\n\n## 新增功能\n\n### 地图平台\n- 地图编辑添加标尺功能，便于测量距离。\n\n### 外设平台\n- 新增电梯人工扫码呼叫功能。\n\n## 功能优化\n\n### 库位仓储平台\n- 优化导入库位 Excel 时的异常提示。\n'
          : '',
      },
      items: [],
    }));
    mocks.loadUspFeaturePreview.mockResolvedValue({
      can_edit: false,
      local_pilot: true,
      items: [
        { feature_id: 'MAP-182', platform: '地图平台', name: '地图编辑添加标尺功能', scope: '地图编辑添加标尺功能', implementation_evidence: '归档及研发依据：需求 #1482（v2.11.2）', first_release_version: 'v2.11.2', changes: [] },
        { feature_id: 'OPS-16', platform: '监控运维', name: '上轨阈值配置', scope: '管理当前位置到最近路网节点的允许距离', implementation_evidence: '归档及研发依据：需求 #748（v1.3.4）', first_release_version: 'v1.3.4', changes: [] },
      ],
    });
  });

  it('默认展示最新版本，版本说明按模块分组并与功能表对齐', async () => {
    const { container } = renderPage();
    expect(screen.getByRole('heading', { name: '版本全景' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '返回后台管理' })).toHaveAttribute('href', '/admin');
    expect(await screen.findByText('地图编辑添加标尺功能，便于测量距离。')).toBeInTheDocument();
    expect(screen.getByText('新增电梯人工扫码呼叫功能。')).toBeInTheDocument();
    expect(screen.getByText('优化导入库位 Excel 时的异常提示。')).toBeInTheDocument();
    expect(screen.getByText('地图平台')).toBeInTheDocument();
    expect(screen.getByText('外设平台')).toBeInTheDocument();
    expect(screen.getByText('库位仓储平台')).toBeInTheDocument();
    const stats = [...container.querySelectorAll('.vo-vcard .vo-stat__v')].map((n) => n.textContent);
    expect(stats[0]).toBe('14');
    expect(stats[1]).toBe('0');
    expect(stats[3]).toBe('1');
    expect(mocks.fetchUspReleaseDetail).toHaveBeenCalledWith('2.11.2');
  });

  it('全局搜索查功能首次版本并跳回版本页', async () => {
    renderPage();
    expect(await screen.findByText('地图编辑添加标尺功能，便于测量距离。')).toBeInTheDocument();
    const search = screen.getByRole('searchbox', { name: '搜索功能或页面' });
    fireEvent.change(search, { target: { value: '标尺' } });
    expect(await screen.findByText('“标尺” 的搜索结果')).toBeInTheDocument();
    expect(screen.getByText('v2.11.2 起')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /在「版本」页查看 v2.11.2/ }));
    expect((screen.getByRole('searchbox', { name: '搜索功能或页面' }) as HTMLInputElement).value).toBe('');
    expect(screen.getByRole('tab', { name: '版本' })).toHaveAttribute('aria-selected', 'true');
  });

  it('对比页展示功能表新增与发布说明统计', async () => {
    renderPage();
    expect(await screen.findByText('地图编辑添加标尺功能，便于测量距离。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: '对比' }));
    expect(screen.getByText('v2.10.3 → v2.11.2')).toBeInTheDocument();
    expect(screen.getByText('地图编辑添加标尺功能')).toBeInTheDocument();
    expect(await screen.findByText('发布说明 · 新增与优化')).toBeInTheDocument();
    expect(screen.getByText('发布说明 · 问题修复')).toBeInTheDocument();
    expect(mocks.fetchUspReleaseDetail).toHaveBeenCalledWith('2.11.1');
  });

  it('页面与功能列表支持筛选和平台目录', async () => {
    renderPage();
    expect(await screen.findByText('地图编辑添加标尺功能，便于测量距离。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: '页面' }));
    fireEvent.change(screen.getByRole('searchbox', { name: '搜索页面' }), { target: { value: '外设配置' } });
    expect(screen.getByText('筛选出 1 / 79 个页面')).toBeInTheDocument();
    expect(screen.getByText('外设配置')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '功能' }));
    expect(screen.getAllByText('1 项 · 全部有版本')).toHaveLength(2);
    fireEvent.click(screen.getByText('地图平台', { selector: '.vo-platrow__name' }));
    expect(screen.getByText('地图编辑添加标尺功能')).toBeInTheDocument();
    expect(screen.getByText(/归档及研发依据：需求 #1482/)).toBeInTheDocument();
  });
});
