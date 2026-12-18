import { beforeEach, describe, expect, it, vi } from 'vitest';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({ createRequest: () => request }));
import { fetchProductTestReport, fetchProductTestReports } from '../productTestReports';

describe('测试报告 API', () => {
  beforeEach(() => { vi.resetAllMocks(); });
  it.each(['usp', 'ors'] as const)('%s 对产品、版本、环境和游标正确编码', async (product) => {
    await fetchProductTestReports(product, 'v/1', { environment: 'env A', cursor: 'next+' });
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/v%2F1/test-reports?environment=env+A&cursor=next%2B`, { skipCache: true });
    await fetchProductTestReport(product, '1.1.2', 'report/1');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/1.1.2/test-reports/report%2F1`, { skipCache: true });
  });

  it('显示服务端结构化错误的原因，而非仅显示HTTP状态码', async () => {
    request.mockRejectedValueOnce(Object.assign(new Error('HTTP错误! 状态码: 503'), { errorBody: { detail: { code: 'FEATURE_DISABLED', message: '自动化测试报告尚未启用' } } }));
    await expect(fetchProductTestReports('usp', '1.1.2')).rejects.toThrow('自动化测试报告尚未启用');
  });
});
