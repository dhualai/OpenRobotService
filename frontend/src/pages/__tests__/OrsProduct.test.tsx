import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import OrsProduct from '../admin/OrsProduct';

vi.mock('@/api/productDocuments', () => ({
  fetchProductDocuments: async () => ({ items: [], can_edit: false }),
  saveProductDocument: vi.fn(), importProductDocument: vi.fn(), summarizeProductDocument: vi.fn(), downloadProductDocumentSource: vi.fn(),
}));

const api = vi.hoisted(() => ({
  fetchUspVersions: vi.fn(), fetchUspManagedVersions: vi.fn(), createUspVersion: vi.fn(), renameUspVersion: vi.fn(),
  fetchUspKnowledgeRelease: vi.fn(), fetchUspRequirements: vi.fn(), fetchUspGraph: vi.fn(),
  fetchUspReleaseTask: async (versionId: string) => ({ version_id: versionId, task: null, can_edit: false, can_generate: false }),
  fetchUspMembers: vi.fn(), fetchUspDocuments: vi.fn(), setCurrent: vi.fn(),
}));
vi.mock('@/api/ors', () => ({
  orsProductApi: { ...api, uspPortalUrl: (resource = 'ors') => `/kb/${resource}` },
  setOrsCurrentVersion: api.setCurrent,
}));
vi.mock('tdesign-mobile-react', () => ({ Navbar: ({ title }: { title: string }) => <header>{title}</header> }));

const listing = { items: [{ version_id: '2027-rc1', status: '计划中' }, { version_id: 'release-7', status: '当前' }], current_version_id: 'release-7', can_edit: true };
function renderPage() { return render(<MemoryRouter><OrsProduct /></MemoryRouter>); }

describe('ORS 服务号共享页面', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchUspVersions.mockResolvedValue({ versions: [], tags: {} });
    api.fetchUspManagedVersions.mockResolvedValue(listing);
    api.fetchUspKnowledgeRelease.mockImplementation(async (versionId: string) => ({ version_id: versionId, content: `ORS Release ${versionId}`, tip: 'ORS tip' }));
    api.fetchUspRequirements.mockResolvedValue([{ id: 'ors-req', title: 'ORS 需求文档' }]);
    api.fetchUspDocuments.mockResolvedValue({ document_ids: ['ors-req'], can_edit: true });
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: false });
    api.fetchUspGraph.mockResolvedValue({ board: 'ors.json', node_w: 180, node_h: 60, nodes: [{ id: 'ors', title: 'ORS 服务功能', x: 10, y: 10 }], groups: [], edges: [] });
  });

  it('展示 ORS 内容、产品链接和人工当前版本控制', async () => {
    renderPage();
    expect(await screen.findByText('ORS Release release-7')).toBeInTheDocument();
    expect(screen.getByText('ORS 服务号')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '版本定制分支' })).not.toBeInTheDocument();
    expect(screen.queryByText('定制分支本次暂不接入')).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('release-7');
    expect(await screen.findByRole('link', { name: /ORS 需求文档/ })).toHaveAttribute('href', '/kb/ors/requirements/ors-req');
    expect(screen.getByRole('link', { name: /在功能拓扑打开/ })).toHaveAttribute('href', '/kb/ors');
    expect(screen.queryByText(/每周一 09:00/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2027-rc1' } });
    api.setCurrent.mockResolvedValue({ ...listing, current_version_id: '2027-rc1', version_id: '2027-rc1' });
    fireEvent.click(await screen.findByRole('button', { name: '设为当前开发版本' }));
    await waitFor(() => expect(api.setCurrent).toHaveBeenCalledWith('2027-rc1'));
    await waitFor(() => expect(screen.queryByRole('button', { name: '设为当前开发版本' })).not.toBeInTheDocument());
  });

  it('空版本不生成日历默认值，新增和改号保留手工标签', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [], current_version_id: null, can_edit: true });
    api.createUspVersion.mockResolvedValue({ ...listing, version_id: 'release-7' });
    renderPage();
    expect(await screen.findByText('尚未维护版本，请新增版本')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '新增版本' }));
    expect(screen.getByRole('textbox', { name: '版本号' })).toHaveValue('');
    fireEvent.change(screen.getByRole('textbox', { name: '版本号' }), { target: { value: 'release-7' } });
    fireEvent.click(screen.getByRole('button', { name: '保存版本' }));
    await waitFor(() => expect(api.createUspVersion).toHaveBeenCalledWith('release-7'));
    fireEvent.click(await screen.findByRole('button', { name: '修改版本号' }));
    expect(screen.getByRole('textbox', { name: '版本号' })).toHaveValue('release-7');
  });

  it('版本请求失败不回退到 USP 日历版本', async () => {
    api.fetchUspManagedVersions.mockRejectedValue(new Error('ORS 服务暂不可用'));
    renderPage();
    expect(await screen.findByText(/ORS 服务暂不可用/)).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: '选择版本' })).not.toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalled();
  });
});
