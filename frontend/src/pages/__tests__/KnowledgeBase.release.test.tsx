import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import KnowledgeBase from '../admin/KnowledgeBase';

const api = vi.hoisted(() => ({
  fetchKbTree: vi.fn(), fetchKbFile: vi.fn(), fetchUspKnowledgeReleaseByPath: vi.fn(), saveUspKnowledgeReleaseByPath: vi.fn(),
  fetchUspKnowledgeRelease: vi.fn(), saveUspKnowledgeRelease: vi.fn(), fetchUspReleaseHistory: vi.fn(),
  fetchUspReleaseWorkOrders: vi.fn(), generateUspReleaseDraft: vi.fn(),
}));
const orsApi = vi.hoisted(() => ({ fetchUspKnowledgeReleaseByPath: vi.fn(), saveUspKnowledgeReleaseByPath: vi.fn() }));
vi.mock('@/api/ors', () => ({ orsProductApi: orsApi }));
vi.mock('@/api/kb', () => ({ ...api, kbHref: (_path: string, href: string) => href, kbImgSrc: (_path: string, src: string) => src }));
vi.mock('@/api/usp', () => api);
vi.mock('@/api/kbSupplement', () => ({ fetchSupplementList: async () => ({ data: [] }) }));

const path = 'team/USP/release.md';
const snapshot = { version_id: '2.11.0', content: '# 关联版本说明', tip: '保留 tip', revision: 'r1', can_edit: true, path };

describe('知识库 USP 编辑边界', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
    api.fetchKbTree.mockResolvedValue({ crumbs: [], dirs: [], files: [{ path, label: '版本文档', size: 100 }] });
    api.fetchKbFile.mockResolvedValue({ path, name: 'release.md', label: '版本文档', content: '# 普通知识正文' });
    api.fetchUspKnowledgeReleaseByPath.mockResolvedValue(snapshot);
    api.saveUspKnowledgeReleaseByPath.mockImplementation(async (_path, payload) => ({ ...snapshot, ...payload, revision: 'r2' }));
  });

  async function openFile() {
    await act(async () => { render(<MemoryRouter><KnowledgeBase /></MemoryRouter>); });
    const file = await screen.findByText('版本文档');
    await act(async () => { fireEvent.click(file); });
  }

  it('关联文档使用公共 Release 编辑器，只保存知识库正文与 revision', async () => {
    await openFile();
    fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
    expect(api.fetchUspKnowledgeReleaseByPath).toHaveBeenCalledWith(path);
    expect(screen.queryByRole('textbox', { name: '版本 tip' })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: 'Release 内容' }), { target: { value: '# 编辑后正文' } });
    fireEvent.click(screen.getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(api.saveUspKnowledgeReleaseByPath).toHaveBeenCalledWith(path, { content: '# 编辑后正文', revision: 'r1' }));
    expect(await screen.findByText('编辑后正文')).toBeInTheDocument();
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('ORS 关联文档只调用 ORS 接口并双向保存正文', async () => {
    const orsPath = 'team/ORS/release_notes/版本历史/release.md';
    const orsSnapshot = { ...snapshot, path: orsPath, version_id: 'release-7', content: '# ORS 原文' };
    api.fetchKbTree.mockResolvedValue({ crumbs: [], dirs: [], files: [{ path: orsPath, label: '版本文档', size: 100 }] });
    api.fetchKbFile.mockResolvedValue({ path: orsPath, name: 'release.md', content: '# ORS 原文' });
    orsApi.fetchUspKnowledgeReleaseByPath.mockResolvedValue(orsSnapshot);
    orsApi.saveUspKnowledgeReleaseByPath.mockImplementation(async (_path, payload) => ({ ...orsSnapshot, ...payload, revision: 'r2' }));
    await openFile();
    fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Release 内容' }), { target: { value: '# ORS 更新正文' } });
    fireEvent.click(screen.getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(orsApi.saveUspKnowledgeReleaseByPath).toHaveBeenCalledWith(orsPath, { content: '# ORS 更新正文', revision: 'r1' }));
    expect(await screen.findByText('ORS 更新正文')).toBeInTheDocument();
    expect(api.fetchUspKnowledgeReleaseByPath).not.toHaveBeenCalled();
    expect(api.saveUspKnowledgeReleaseByPath).not.toHaveBeenCalled();
  });

  it('未关联文档继续显示 Markdown，不提供 USP 编辑', async () => {
    api.fetchUspKnowledgeReleaseByPath.mockResolvedValue(null);
    await openFile();
    expect(await screen.findByRole('heading', { name: '普通知识正文' })).toBeInTheDocument();
    await waitFor(() => expect(api.fetchUspKnowledgeReleaseByPath).toHaveBeenCalledWith(path));
    expect(screen.queryByRole('button', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('USP 关联查询无权限不隐藏已有知识库正文或提供编辑', async () => {
    api.fetchUspKnowledgeReleaseByPath.mockRejectedValue(new Error('无 USP 权限'));
    await openFile();
    expect(await screen.findByRole('heading', { name: '普通知识正文' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument();
  });

  it('知识库文件无权读取时不调用 USP 接口绕过原权限', async () => {
    api.fetchKbFile.mockResolvedValue(null);
    await openFile();
    await waitFor(() => expect(api.fetchKbFile).toHaveBeenCalledWith(path));
    expect(api.fetchUspKnowledgeReleaseByPath).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument();
  });
});
