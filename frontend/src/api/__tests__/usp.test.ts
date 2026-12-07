import { beforeEach, describe, expect, it, vi } from 'vitest';

const requests = vi.hoisted(() => ({ docs: vi.fn(), admin: vi.fn() }));
vi.mock('@/api/client', () => ({
  createRequest: (base: string) => base.endsWith('/api/v1/products/usp') ? requests.docs : requests.admin,
}));

import { fetchUspGraph, fetchUspMemberOptions, fetchUspRelease, fetchUspRequirements, fetchUspVersions, saveUspMembers, uspPortalUrl } from '../usp';

describe('USP API', () => {
  beforeEach(() => { vi.clearAllMocks(); });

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
    const member = { role: '负责人' as const, user_id: 'u1', name: '伪造姓名' };
    await saveUspMembers('release-1', [member]);
    expect(requests.admin).toHaveBeenCalledWith('/usp/versions/release-1/members', {
      method: 'PUT', body: JSON.stringify({ items: [{ role: '负责人', user_id: 'u1' }] }),
    });
  });
});
