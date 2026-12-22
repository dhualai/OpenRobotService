import { beforeEach, describe, expect, it, vi } from 'vitest';

const requests = vi.hoisted(() => ({ docs: vi.fn(), admin: vi.fn() }));
vi.mock('@/api/client', () => ({
  createRequest: (base: string) => base.endsWith('/api/v1/products/ors') ? requests.docs : requests.admin,
}));

import { orsProductApi, setOrsCurrentVersion } from '../ors';

describe('ORS 产品 API 隔离', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('暴露 ORS 版本单查询与手动触发接口', async () => {
    requests.admin.mockResolvedValue({});
    await orsProductApi.fetchUspReleaseTask('2027-rc1');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/2027-rc1/release-task', { skipCache: true });
    await orsProductApi.triggerUspReleaseTask('2027-rc1', '102');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/2027-rc1/release-task', { method: 'POST', body: JSON.stringify({ step_id: '102' }) });
  });

  it('不暴露 USP 专属的默认参与人接口与角色映射', () => {
    expect(orsProductApi).not.toHaveProperty('fetchDefaultParticipants');
    expect(orsProductApi).not.toHaveProperty('DEFAULT_FOR_TASK_TYPES');
    expect(orsProductApi).not.toHaveProperty('USP_ROLE_TO_TASK_ROLES');
    expect(orsProductApi).not.toHaveProperty('TASK_ROLE_FROM_USP_ROLES');
  });

  it('手动版本只使用 ORS 后台，不请求 USP 日历或 Release 别名', async () => {
    expect(await orsProductApi.fetchUspVersions()).toEqual({ versions: [], tags: {} });
    await orsProductApi.fetchUspManagedVersions();
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions', { skipCache: true });
    await orsProductApi.createUspVersion('2027-rc1');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions', { method: 'POST', body: JSON.stringify({ version_id: '2027-rc1' }) });
    await setOrsCurrentVersion('2027-rc1');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/2027-rc1/current', { method: 'PUT' });
    expect(requests.docs).not.toHaveBeenCalled();
  });

  it('拓扑和文档使用 ORS 产品及链接', async () => {
    requests.docs.mockResolvedValue({ items: [{ id: 'ors-req' }] });
    expect(await orsProductApi.fetchUspRequirements()).toEqual([{ id: 'ors-req' }]);
    expect(requests.docs).toHaveBeenLastCalledWith('/requirements', { skipCache: true });
    await orsProductApi.fetchUspGraph('board/x.json');
    expect(requests.docs).toHaveBeenLastCalledWith('/graph?board=board%2Fx.json', { skipCache: true });
    expect(orsProductApi.uspPortalUrl('ors/requirements/ors-req')).toMatch(/\/ors\/requirements\/ors-req$/);
    expect(orsProductApi.uspPortalUrl()).toMatch(/\/ors$/);
  });

  it('编辑、审计、AI 和知识库双向同步使用 ORS 接口', async () => {
    await orsProductApi.saveUspKnowledgeRelease('1.0', { content: '正文', tip: '提示', revision: 'revision' });
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/1.0/release', { method: 'PUT', body: JSON.stringify({ content: '正文', tip: '提示', revision: 'revision' }) });
    await orsProductApi.fetchUspReleaseHistory('1.0');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/1.0/release/history?limit=20', { skipCache: true });
    await orsProductApi.generateUspReleaseDraft('1.0', ['1443']);
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/1.0/release-draft', { method: 'POST', body: JSON.stringify({ task_ids: ['1443'] }) });
    await orsProductApi.fetchUspKnowledgeReleaseByPath('team/ORS/release.md');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/knowledge-release?path=team%2FORS%2Frelease.md', { skipCache: true });
  });

  it('改号、文档和人员仅保存 ORS 配置，不发送 USP 旧版回退信息', async () => {
    await orsProductApi.renameUspVersion('RC1', 'RC3', 'usp-legacy');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/RC1', { method: 'PATCH', body: JSON.stringify({ version_id: 'RC3' }) });
    await orsProductApi.fetchUspMembers('RC3', 'usp-legacy');
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/RC3/members', { skipCache: true });
    await orsProductApi.saveUspDocuments('RC3', ['ors-req']);
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/RC3/documents', { method: 'PUT', body: JSON.stringify({ document_ids: ['ors-req'] }) });
    await orsProductApi.saveUspMembers('RC3', [{ role: '研发', user_id: 'user-1' }]);
    expect(requests.admin).toHaveBeenLastCalledWith('/ors/versions/RC3/members', { method: 'PUT', body: JSON.stringify({ items: [{ role: '研发', user_id: 'user-1' }] }) });
  });
});
