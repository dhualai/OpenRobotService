import { beforeEach, describe, expect, it, vi } from 'vitest';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({ createRequest: () => request }));
import { fetchProductDocuments, fetchTopologyDocuments, importProductDocument, saveProductDocument, saveProductTopologyLinks, summarizeProductDocument, topologyDocumentUrl } from '../productDocuments';

describe('产品版本文档 API', () => {
  beforeEach(() => { vi.resetAllMocks(); });
  it.each(['usp', 'ors'] as const)('%s 使用产品独立路由和版本编码', async (product) => {
    await fetchProductDocuments(product, 'v/1');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/v%2F1/managed-documents`, { skipCache: true });
    await saveProductDocument(product, '1.1.2', { kind: 'test', title: '测试', content: '正文' }, 'doc-1');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/1.1.2/managed-documents/doc-1`, expect.objectContaining({ method: 'PUT' }));
  });
  it('上传使用 FormData，AI 只调用草稿接口', async () => {
    const file = new File(['notes'], 'notes.txt');
    await importProductDocument('ors', '1.1.2', file);
    const [path, options] = request.mock.lastCall!;
    expect(path).toBe('/ors/versions/1.1.2/managed-documents/import');
    expect(options.body.get('file')).toBe(file);
    await summarizeProductDocument('usp', '1.1.2', { kind: 'technical', title: '纪要', content: '正文' });
    expect(request).toHaveBeenLastCalledWith('/usp/versions/1.1.2/managed-documents/summary', expect.objectContaining({ method: 'POST' }));
  });

  it.each(['usp', 'ors'] as const)('%s 拓扑关联只发送类型、来源 ID 和配置修订，不接受外部 URL 或正文', async (product) => {
    await saveProductTopologyLinks(product, 'v/1', 'test', [{ type: 'module', id: 'test-plan', title: 'forged' } as never], 'revision');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/v%2F1/managed-documents/topology-links`, {
      method: 'PUT', body: JSON.stringify({ kind: 'test', items: [{ type: 'module', id: 'test-plan' }], revision: 'revision' }),
    });
  });

  it.each(['usp', 'ors'] as const)('%s 复用需求和各领域/子拓扑接口，合并去重并防止图循环', async (product) => {
    const graph = { board: 'root.json', domains: [{ rel_path: 'root.json' }, { rel_path: 'backend.json' }], nodes: [
      { id: 'algorithm', title: '算法技术', nested_board: 'nested.json' }, { id: 'release', title: 'Release', kind: 'product_release' },
    ], groups: [] };
    request.mockImplementation(async (path: string) => {
      if (path === `/${product}/requirements`) return { items: [{ id: 'req-1', title: '测试方案' }] };
      if (path === `/${product}/graph`) return graph;
      if (path === `/${product}/graph?board=backend.json`) return { nodes: [{ id: 'algorithm', title: '算法技术' }, { id: 'backend', title: '后端方案' }], groups: [] };
      if (path === `/${product}/graph?board=nested.json`) return { nodes: [{ id: 'nested', title: '子功能', nested_board: 'root.json' }], groups: [] };
      throw new Error(`Unexpected request: ${path}`);
    });
    expect(await fetchTopologyDocuments(product)).toEqual([
      { type: 'requirement', id: 'req-1', title: '测试方案' },
      { type: 'module', id: 'algorithm', title: '算法技术' },
      { type: 'module', id: 'backend', title: '后端方案' },
      { type: 'module', id: 'nested', title: '子功能' },
    ]);
    expect(request).toHaveBeenCalledTimes(4);
    expect(topologyDocumentUrl(product, { type: 'requirement', id: 'req/id' })).toMatch(new RegExp(`/${product}/requirements/req%2Fid$`));
    expect(topologyDocumentUrl(product, { type: 'module', id: 'module/id' })).toMatch(new RegExp(`/${product}/m/module%2Fid$`));
  });

  it('拓扑请求失败不伪装成空候选或跨产品回退', async () => {
    request.mockRejectedValue(new Error('ORS 拓扑暂不可用'));
    await expect(fetchTopologyDocuments('ors')).rejects.toThrow('ORS 拓扑暂不可用');
    expect(request.mock.calls.every(([path]) => path.startsWith('/ors/'))).toBe(true);
  });

  it('分图加载失败不返回残缺目录，查询参数正确编码', async () => {
    request.mockImplementation(async (path: string) => {
      if (path === '/usp/requirements') return { items: [] };
      if (path === '/usp/graph') return { board: 'root.json', nodes: [{ id: 'visible', title: '可见', nested_board: '设计/测试 方案.json' }] };
      throw new Error('分图加载失败');
    });
    await expect(fetchTopologyDocuments('usp')).rejects.toThrow('分图加载失败');
    expect(request).toHaveBeenLastCalledWith(`/usp/graph?board=${encodeURIComponent('设计/测试 方案.json')}`, { skipCache: true });
  });

  it.each(['usp', 'ors'] as const)('%s 功能升为分组后仍可选择，但不包含布局、导航或无权访问的分组', async (product) => {
    request.mockImplementation(async (path: string) => {
      if (path === `/${product}/requirements`) return { items: [] };
      if (path === `/${product}/graph`) return { board: 'root.json', nodes: [{ id: 'duplicate', title: '普通功能' }], groups: [
        { id: 'duplicate', title: '普通功能', linked: true },
        { id: 'group/id', title: '分组技术方案', linked: true, kind: 'group' },
        { id: 'layout', title: '布局', linked: false },
        { id: 'release', title: 'Release', linked: true, kind: 'product_release' },
        { id: 'secret', title: '无权访问的方案', linked: true },
        { id: 'deleted', title: '已经删除的方案', linked: true },
      ] };
      if (path === `/${product}/modules/group%2Fid/revisions`) return { ok: true, items: [] };
      if (path === `/${product}/modules/secret/revisions`) throw Object.assign(new Error('forbidden'), { statusCode: 403 });
      if (path === `/${product}/modules/deleted/revisions`) throw Object.assign(new Error('not found'), { statusCode: 404 });
      throw new Error(`Unexpected request: ${path}`);
    });
    expect(await fetchTopologyDocuments(product)).toEqual([
      { type: 'module', id: 'duplicate', title: '普通功能' },
      { type: 'module', id: 'group/id', title: '分组技术方案' },
    ]);
    expect(request.mock.calls.map(([path]) => path)).not.toContain(`/${product}/modules/duplicate/revisions`);
  });

  it('分组可见性校验异常不伪装成全部不可访问', async () => {
    request.mockImplementation(async (path: string) => {
      if (path === '/usp/requirements') return { items: [] };
      if (path === '/usp/graph') return { nodes: [], groups: [{ id: 'group', title: '分组', linked: true }] };
      throw new Error('分组鉴权服务不可用');
    });
    await expect(fetchTopologyDocuments('usp')).rejects.toThrow('分组鉴权服务不可用');
  });

  it('超过目录上限明确报错，不悄悄截断可选文档', async () => {
    request.mockImplementation(async (path: string) => {
      if (path === '/usp/requirements') return { items: [] };
      if (path === '/usp/graph') return { board: 'root.json', nodes: [], domains: Array.from({ length: 100 }, (_, index) => ({ rel_path: `board-${index}.json` })) };
      return { nodes: [] };
    });
    await expect(fetchTopologyDocuments('usp')).rejects.toThrow('超过 100 个分图');
    expect(request.mock.calls.filter(([path]) => path.includes('/graph'))).toHaveLength(100);
  });
});
