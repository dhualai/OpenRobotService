import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProductTestReports from '../admin/components/ProductTestReports';
import { ProductApiProvider } from '../admin/components/ProductApiContext';

const api = vi.hoisted(() => ({ fetchProductTestReports: vi.fn(), fetchProductTestReport: vi.fn(), downloadTestReportArtifact: vi.fn() }));
vi.mock('@/api/productTestReports', () => api);
const report = { report_id: 'report-1', title: '全量回归', product: 'usp', version_id: '1.1.2', run_id: 'run-1', target_version: 'v2.11.2', environment: { name: 'regression' }, status: 'passed', started_at: '2026-12-14T08:39:09+08:00', finished_at: '2026-12-14T08:57:22+08:00', received_at: '2026-12-14T08:58:00+08:00', duration_ms: 1093000, summary: { expected: 18, total: 18, missing: 0, passed: 18, failed: 0, errors: 0, skipped: 0, blocked: 0, pass_rate: 100 }, upgrade: { status: 'passed', from_version: 'v2.11.1', actual_version: 'v2.11.2', checks: [{ check_id: 'readiness', status: 'passed', evidence: '服务就绪' }] }, source_name: '自动回归', uploaded_by_name: '测试程序', artifact_count: 1 };
const detail = { ...report, schema_version: 1, stages: [{ stage_id: 'gate', title: '门禁', status: 'passed', exit_code: 0 }], cases: [{ case_id: 'WS-004', stage_id: 'gate', status: 'passed', duration_ms: null, evidence: '<script>untrusted</script>电梯通过', artifact_refs: ['full'] }], artifacts: [{ key: 'full', artifact_id: 'file-1', filename: 'report.md', kind: 'full_report', size_bytes: 10, sha256: 'digest' }] };

function renderPage(product: 'usp' | 'ors' = 'usp', versionId = '1.1.2') {
  return render(<ProductApiProvider product={product}><ProductTestReports versionId={versionId} /></ProductApiProvider>);
}

describe('自动化测试报告卡片', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchProductTestReports.mockResolvedValue({ items: [report], next_cursor: null, environments: ['regression', 'staging'] });
    api.fetchProductTestReport.mockResolvedValue(detail);
    api.downloadTestReportArtifact.mockResolvedValue(undefined);
  });

  it.each(['usp', 'ors'] as const)('%s 按产品版本显示最近报告及业务总数', async (product) => {
    renderPage(product);
    expect(await screen.findByText('最近一轮通过')).toBeInTheDocument();
    expect(screen.getByText(/计划18.*通过18/)).toBeInTheDocument();
    expect(screen.getByText(/18分13秒/)).toBeInTheDocument();
    expect(api.fetchProductTestReports).toHaveBeenCalledWith(product, '1.1.2', { environment: '' });
  });

  it('摘要显示上传账号姓名，详情显示账号标识', async () => {
    const identity = { uploaded_by_id: 'user-1', uploaded_by_username: 'alice', uploaded_by_name: '张工' };
    api.fetchProductTestReports.mockResolvedValue({ items: [{ ...report, ...identity }], next_cursor: null, environments: ['regression'] });
    api.fetchProductTestReport.mockResolvedValue({ ...detail, ...identity });
    renderPage();
    expect(await screen.findByText(/上传人：张工/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }));
    const details = await screen.findByRole('region', { name: '测试报告详情' });
    expect(within(details).getByText(/上传人：张工.*账号：alice/)).toBeInTheDocument();
  });

  it('展开详情并安全显示证据和下载原件', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '查看详情' }));
    const details = await screen.findByRole('region', { name: '测试报告详情' });
    expect(within(details).getByText('<script>untrusted</script>电梯通过')).toBeInTheDocument();
    expect(details.querySelector('script')).toBeNull();
    fireEvent.click(within(details).getByRole('button', { name: '下载 report.md' }));
    await waitFor(() => expect(api.downloadTestReportArtifact).toHaveBeenCalledWith('usp', '1.1.2', 'report-1', detail.artifacts[0]));
    fireEvent.change(within(details).getByLabelText('用例结果'), { target: { value: 'failed' } });
    expect(within(details).queryByText('WS-004')).not.toBeInTheDocument();
  });

  it('按环境重新查询，不混合不同环境结果', async () => {
    renderPage();
    await screen.findByText('最近一轮通过');
    fireEvent.change(screen.getByLabelText('测试环境'), { target: { value: 'staging' } });
    await waitFor(() => expect(api.fetchProductTestReports).toHaveBeenLastCalledWith('usp', '1.1.2', { environment: 'staging' }));
  });

  it('完整报告可直接下载，下载错误可见且不丢失摘要', async () => {
    api.fetchProductTestReports.mockResolvedValue({ items: [{ ...report, full_report: detail.artifacts[0] }], next_cursor: null, environments: ['regression'] });
    api.downloadTestReportArtifact.mockRejectedValueOnce(new Error('附件暂时无法读取'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '下载完整报告' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('附件暂时无法读取');
    expect(screen.getByText('最近一轮通过')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '下载完整报告' }));
    await waitFor(() => expect(api.downloadTestReportArtifact).toHaveBeenCalledTimes(2));
    expect(api.downloadTestReportArtifact).toHaveBeenLastCalledWith('usp', '1.1.2', 'report-1', detail.artifacts[0]);
  });

  it('没有原始完整报告时不提供下载入口', async () => {
    renderPage();
    await screen.findByText('最近一轮通过');
    expect(screen.queryByRole('button', { name: '下载完整报告' })).not.toBeInTheDocument();
  });

  it('可查看历史并加载下一页', async () => {
    api.fetchProductTestReports.mockResolvedValueOnce({ items: [report], next_cursor: 'next', environments: ['regression'] }).mockResolvedValueOnce({ items: [{ ...report, report_id: 'old', title: '旧轮回归' }], next_cursor: null, environments: ['regression'] });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '历史测试记录' }));
    fireEvent.click(screen.getByRole('button', { name: '加载更多报告' }));
    expect(await screen.findByText('旧轮回归')).toBeInTheDocument();
    expect(api.fetchProductTestReports).toHaveBeenLastCalledWith('usp', '1.1.2', { environment: '', cursor: 'next' });
  });

  it('没有结果与加载失败明确区分', async () => {
    api.fetchProductTestReports.mockResolvedValueOnce({ items: [], next_cursor: null, environments: [] });
    renderPage();
    expect(await screen.findByText('暂无测试报告')).toBeInTheDocument();
  });

  it('服务未启用或请求失败时显示原因和重试', async () => {
    api.fetchProductTestReports.mockRejectedValueOnce(new Error('测试报告尚未启用'));
    renderPage();
    expect(await screen.findByRole('alert')).toHaveTextContent('测试报告尚未启用');
    fireEvent.click(screen.getByRole('button', { name: '重试测试报告' }));
    expect(await screen.findByText('最近一轮通过')).toBeInTheDocument();
  });

  it('切换版本清空旧报告详情', async () => {
    const page = renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '查看详情' }));
    await screen.findByRole('region', { name: '测试报告详情' });
    api.fetchProductTestReports.mockResolvedValue({ items: [], next_cursor: null, environments: [] });
    page.rerender(<ProductApiProvider product="ors"><ProductTestReports versionId="2.0.0" /></ProductApiProvider>);
    expect(await screen.findByText('暂无测试报告')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '测试报告详情' })).not.toBeInTheDocument();
  });
});
