import { beforeEach, describe, expect, it, vi } from 'vitest';

const requests = vi.hoisted(() => ({ docs: vi.fn(), admin: vi.fn() }));
vi.mock('@/api/client', () => ({
  createRequest: (base: string) => base.endsWith('/api/v1/products/usp') ? requests.docs : requests.admin,
}));

import { createUspVersion, fetchUspManagedVersions, renameUspVersion, fetchUspDocuments, fetchUspGraph, fetchUspMemberOptions, fetchUspMembers, fetchUspRelease, fetchUspKnowledgeRelease, fetchUspRequirements, fetchUspVersions, saveUspDocuments, saveUspMembers, uspPortalUrl } from '../usp';
import { fetchUspKnowledgeReleaseByPath, saveUspKnowledgeRelease, saveUspKnowledgeReleaseByPath, fetchUspReleaseHistory, fetchUspReleaseWorkOrders, generateUspReleaseDraft } from '../usp';
import { fetchUspReleaseTask, triggerUspReleaseTask } from '../usp';

describe('USP API', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('本周版本单读取不建单，立即触发只走受限业务接口', async () => {
    await fetchUspReleaseTask('2.11.1');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.1/release-task', { skipCache: true });
    await triggerUspReleaseTask('2.11.1');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.1/release-task', { method: 'POST' });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('Release 保存只发送人工正文、tip 和乐观 revision', async () => {
    await saveUspKnowledgeRelease('legacy/version', { content: '# 人工编辑', tip: '注意升级', revision: 'rev-1', updated_by: 'forged' } as Parameters<typeof saveUspKnowledgeRelease>[1]);
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/legacy%2Fversion/release', {
      method: 'PUT', body: JSON.stringify({ content: '# 人工编辑', tip: '注意升级', revision: 'rev-1' }),
    });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('发送版本单携带选择的阶段，保持阶段 ID 字符串精度', async () => {
    await triggerUspReleaseTask('2.11.1', '9007199254740993');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.1/release-task', {
      method: 'POST', body: JSON.stringify({ step_id: '9007199254740993' }),
    });
  });

  it('历史分页、工单搜索和 AI 草稿使用受限业务接口和字符串 ID', async () => {
    await fetchUspReleaseHistory('legacy/version', { limit: 20, before: 'parent/id' });
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/legacy%2Fversion/release/history?limit=20&before=parent%2Fid', { skipCache: true });
    await fetchUspReleaseWorkOrders('调度 & Bug');
    expect(requests.admin).toHaveBeenLastCalledWith(`/usp/release-work-orders?query=${encodeURIComponent('调度 & Bug')}`, { skipCache: true });
    await generateUspReleaseDraft('legacy/version', ['001', 'ORS-42']);
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/legacy%2Fversion/release-draft', {
      method: 'POST', body: JSON.stringify({ task_ids: ['001', 'ORS-42'] }),
    });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('知识库关联读取允许 null，编辑只发送 path、content、revision 保留 tip 和 source', async () => {
    const path = 'team/USP/release notes.md';
    requests.admin.mockResolvedValueOnce(null);
    expect(await fetchUspKnowledgeReleaseByPath(path)).toBeNull();
    expect(requests.admin).toHaveBeenLastCalledWith(`/usp/knowledge-release?path=${encodeURIComponent(path)}`, { skipCache: true });
    await saveUspKnowledgeReleaseByPath(path, { content: '知识库人工编辑', revision: 'rev-2' });
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/knowledge-release', {
      method: 'PUT', body: JSON.stringify({ path, content: '知识库人工编辑', revision: 'rev-2' }),
    });
  });

  it('版本 Release 从业务接口读取知识库关联，版本号参数编码', async () => {
    await fetchUspKnowledgeRelease('2.11.1');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.1/release', { skipCache: true });
    await fetchUspKnowledgeRelease('legacy/version');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/legacy%2Fversion/release', { skipCache: true });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('人工版本列表、新增和改号使用业务接口，不修改外部 Release', async () => {
    await fetchUspManagedVersions();
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions', { skipCache: true });
    await createUspVersion('2.11.3');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions', { method: 'POST', body: JSON.stringify({ version_id: '2.11.3' }) });
    await renameUspVersion('2.11.1', '2.11.3', 'release-1');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.1', {
      method: 'PATCH', body: JSON.stringify({ version_id: '2.11.3', fallback_version_id: 'release-1' }),
    });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('从智库获取真实版本和发布说明', async () => {
    requests.docs.mockResolvedValue({ versions: [], tags: {} });
    await fetchUspVersions();
    expect(requests.docs).toHaveBeenLastCalledWith('/releases', { skipCache: true });
    await fetchUspRelease('release-1');
    expect(requests.docs).toHaveBeenLastCalledWith('/releases/release-1', { skipCache: true });
  });

  it('需求文档使用 USP 需求接口而非知识库文件接口', async () => {
    requests.docs.mockResolvedValue({ items: [{ id: 'req-1', title: '需求' }] });
    expect(await fetchUspRequirements()).toEqual([{ id: 'req-1', title: '需求' }]);
    expect(requests.docs).toHaveBeenCalledWith('/requirements', { skipCache: true });
    expect(uspPortalUrl('usp/requirements/req-1')).toMatch(/\/kb\/usp\/requirements\/req-1$/);
  });

  it('领域拓扑参数编码后请求', async () => {
    await fetchUspGraph('boards/usp_backend.json');
    expect(requests.docs).toHaveBeenCalledWith('/graph?board=boards%2Fusp_backend.json', { skipCache: true });
  });

  it('人员选项从部门受限的业务接口读取', async () => {
    await fetchUspMemberOptions();
    expect(requests.admin).toHaveBeenCalledWith('/usp/member-options', { skipCache: true });
  });

  it('保存时不发送客户端姓名或身份字段', async () => {
    const member = { role: '负责人' as const, user_id: 'u1', name: '伪造姓名', updated_by: 'forged-editor' };
    await saveUspMembers('2.11.1', [member]);
    expect(requests.admin).toHaveBeenCalledWith('/usp/versions/2.11.1/members', {
      method: 'PUT', body: JSON.stringify({ items: [{ role: '负责人', user_id: 'u1', default_for: [] }] }),
    });
  });

  it('日期版本读取和保存独立的文档 ID 配置', async () => {
    await fetchUspDocuments('2.11.0');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.0/documents', { skipCache: true });
    await saveUspDocuments('2.11.0', ['req-2']);
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.0/documents', {
      method: 'PUT', body: JSON.stringify({ document_ids: ['req-2'] }),
    });
  });

  it('可兼容读取旧 Release ID 下的人员，参数必须编码', async () => {
    await fetchUspMembers('2.11.0', 'release/legacy');
    expect(requests.admin).toHaveBeenLastCalledWith('/usp/versions/2.11.0/members?fallback_version_id=release%2Flegacy', { skipCache: true });
  });
});
