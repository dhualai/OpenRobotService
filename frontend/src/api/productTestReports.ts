import { createRequest, type RequestOptions } from '@/api/client';
import API_CONFIG from '@/config/api';

export type ReportProduct = 'usp' | 'ors';
export type ReportStatus = 'passed' | 'failed' | 'error' | 'incomplete';
export type CaseStatus = 'passed' | 'failed' | 'error' | 'skipped' | 'blocked';
export type TestReportArtifact = { key: string; artifact_id: string; filename: string; kind: string; size_bytes: number; sha256: string };
export type TestReportCase = { case_id: string; stage_id: string; status: CaseStatus; duration_ms: number | null; evidence: string; artifact_refs: string[] };
export type TestReportUpgrade = {
  required: boolean; status: 'passed' | 'failed' | 'error' | 'not_required';
  from_version: string | null; actual_version: string | null; expected_version: string;
  checks: { check_id: string; status: 'passed' | 'failed' | 'error'; evidence: string }[];
};
export type TestReportSummary = {
  report_id: string; product: ReportProduct; version_id: string; run_id: string; title: string;
  target_version: string; environment: { name: string; container?: string | null; target_url?: string | null };
  started_at: string; finished_at: string; received_at: string; duration_ms: number; status: ReportStatus;
  summary: { expected: number; total: number; missing: number; passed: number; failed: number; errors: number; skipped: number; blocked: number; pass_rate: number };
  upgrade: TestReportUpgrade | null; source_name: string; uploaded_by_name: string; uploaded_by_id?: string | null; uploaded_by_username?: string | null; artifact_count: number;
  full_report?: TestReportArtifact | null;
};
export type TestReportDetail = TestReportSummary & {
  schema_version: number; cases: TestReportCase[]; artifacts: TestReportArtifact[];
  stages: { stage_id: string; title: string; status: CaseStatus; exit_code: number | null }[];
};
export type TestReportPage = { items: TestReportSummary[]; next_cursor: string | null; environments: string[] };
export type TestReportQuery = { environment?: string; target_version?: string; status?: ReportStatus; cursor?: string; limit?: number };

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '自动化测试报告');
const base = (product: ReportProduct, versionId: string) => `/${product}/versions/${encodeURIComponent(versionId)}/test-reports`;

async function reportRequest<Resource>(endpoint: string, options: RequestOptions): Promise<Resource> {
  try { return await request<Resource>(endpoint, options); }
  catch (failure) {
    const detail = (failure as { errorBody?: { detail?: unknown } } | null)?.errorBody?.detail;
    if (failure instanceof Error && detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') failure.message = detail.message;
    throw failure;
  }
}

export function fetchProductTestReports(product: ReportProduct, versionId: string, query: TestReportQuery = {}): Promise<TestReportPage> {
  const parameters = new URLSearchParams();
  Object.entries(query).forEach(([name, value]) => { if (value !== undefined && value !== '') parameters.set(name, String(value)); });
  const suffix = parameters.size ? `?${parameters}` : '';
  return reportRequest(`${base(product, versionId)}${suffix}`, { skipCache: true });
}

export function fetchProductTestReport(product: ReportProduct, versionId: string, reportId: string): Promise<TestReportDetail> {
  return reportRequest(`${base(product, versionId)}/${encodeURIComponent(reportId)}`, { skipCache: true });
}

export async function downloadTestReportArtifact(product: ReportProduct, versionId: string, reportId: string, artifact: TestReportArtifact): Promise<void> {
  const bytes = await reportRequest<ArrayBuffer>(`${base(product, versionId)}/${encodeURIComponent(reportId)}/artifacts/${encodeURIComponent(artifact.artifact_id)}`, { skipCache: true, responseType: 'arrayBuffer' });
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = artifact.filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
