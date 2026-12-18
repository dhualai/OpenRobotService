import { useCallback, useEffect, useRef, useState } from 'react';
import { Bell } from 'lucide-react';
import { downloadTestReportArtifact, fetchProductTestReport, fetchProductTestReports, type CaseStatus, type ReportProduct, type TestReportArtifact, type TestReportSummary } from '@/api/productTestReports';
import { UspCard, UspResourceState } from './UspCard';
import { useProductApi } from './productApi';
import { useUspResource } from './uspResource';
import './ProductTestReports.css';

const labels = { passed: '通过', failed: '失败', error: '异常', incomplete: '未完整执行', skipped: '跳过', blocked: '阻塞', not_required: '无需升级' };
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false });
const duration = (value: number | null) => value === null ? '未记录精确耗时' : value >= 60000 ? `${Math.floor(value / 60000)}分${Math.round((value % 60000) / 1000)}秒` : `${(value / 1000).toFixed(1)}秒`;

function ReportOverview({ report }: { report: TestReportSummary }) {
  const count = report.summary;
  return <div className="usp-report-summary">
    <strong className="usp-report-result" data-status={report.status}>最近一轮{labels[report.status]}</strong>
    <span>环境：{report.environment.name} · 被测版本：{report.target_version}</span>
    <p>计划{count.expected} / 通过{count.passed} / 失败{count.failed} / 异常{count.errors} / 跳过{count.skipped} / 阻塞{count.blocked} / 缺失{count.missing}</p>
    <p>执行：{date(report.started_at)} — {date(report.finished_at)} · 耗时：{duration(report.duration_ms)}</p>
    <p>上传人：{report.uploaded_by_name} · 上传时间：{date(report.received_at)}</p>
    {report.upgrade && <p>升级：{report.upgrade.from_version || '未知'} → {report.upgrade.actual_version || '未知'} · {labels[report.upgrade.status]}</p>}
  </div>;
}

function ReportDetails({ product, versionId, reportId, close }: { product: ReportProduct; versionId: string; reportId: string; close: () => void }) {
  const loader = useCallback(() => fetchProductTestReport(product, versionId, reportId), [product, versionId, reportId]);
  const resource = useUspResource(loader);
  const [filter, setFilter] = useState<CaseStatus | ''>('');
  const [downloading, setDownloading] = useState<string | null>(null);
  const [error, setError] = useState('');
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const download = async (artifact: TestReportArtifact) => {
    setDownloading(artifact.artifact_id);
    setError('');
    try { await downloadTestReportArtifact(product, versionId, reportId, artifact); }
    catch (failure) { if (active.current) setError(failure instanceof Error ? failure.message : '附件下载失败'); }
    finally { if (active.current) setDownloading(null); }
  };
  const detail = resource.data;
  return <>
    <UspResourceState {...resource} label="报告详情" />
    {detail && <section className="usp-report-detail" aria-label="测试报告详情">
      <div className="usp-report-toolbar"><h3>{detail.title}</h3><button className="usp-button" type="button" onClick={close}>收起详情</button></div>
      <p>上传人：{detail.uploaded_by_name} · 账号：{detail.uploaded_by_username || '历史程序上传（未绑定个人账号）'} · 接收时间：{date(detail.received_at)}</p>
      {detail.upgrade && <section aria-label="升级检查"><h4>升级检查</h4>{detail.upgrade.checks.map((check) => <p key={check.check_id}>{check.check_id} · {labels[check.status]} · {check.evidence}</p>)}</section>}
      <section aria-label="执行阶段"><h4>执行阶段</h4>{detail.stages.map((stage) => <p key={stage.stage_id}>{stage.title} · {labels[stage.status]} · 退出码 {stage.exit_code ?? '—'}</p>)}</section>
      <label className="usp-report-filter">用例结果<select aria-label="用例结果" value={filter} onChange={(event) => setFilter(event.target.value as CaseStatus | '')}><option value="">全部结果</option>{(['passed', 'failed', 'error', 'skipped', 'blocked'] as const).map((status) => <option key={status} value={status}>{labels[status]}</option>)}</select></label>
      <div className="usp-report-table"><table><thead><tr><th>用例</th><th>结果</th><th>耗时</th><th>关键证据</th></tr></thead><tbody>
        {detail.cases.filter((item) => !filter || item.status === filter).map((item) => <tr key={item.case_id}><td>{item.case_id}</td><td>{labels[item.status]}</td><td>{duration(item.duration_ms)}</td><td><pre>{item.evidence || '未提供证据'}</pre>{item.artifact_refs.map((key) => { const artifact = detail.artifacts.find((candidate) => candidate.key === key); return artifact ? <span className="usp-report-reference" key={key}>附件：{artifact.filename}</span> : null; })}</td></tr>)}
      </tbody></table></div>
      <h4>原始附件</h4>
      {detail.artifacts.length ? <div className="usp-report-toolbar">{detail.artifacts.map((artifact) => <button className="usp-button" key={artifact.artifact_id} type="button" disabled={downloading !== null} onClick={() => { void download(artifact); }}>下载 {artifact.filename}</button>)}</div> : <p className="usp-muted">无原始附件</p>}
      {error && <p role="alert" className="usp-error">{error}</p>}
    </section>}
  </>;
}

function ReportPanel({ product, versionId }: { product: ReportProduct; versionId: string }) {
  const [environment, setEnvironment] = useState('');
  const [history, setHistory] = useState(false);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [moreLoading, setMoreLoading] = useState(false);
  const [moreError, setMoreError] = useState('');
  const [downloading, setDownloading] = useState(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const loader = useCallback(() => fetchProductTestReports(product, versionId, { environment }), [product, versionId, environment]);
  const resource = useUspResource(loader);
  const page = resource.data;
  const latest = page?.items[0];
  const downloadFull = async () => {
    if (!latest?.full_report || downloading) return;
    setDownloading(true);
    setMoreError('');
    try { await downloadTestReportArtifact(product, versionId, latest.report_id, latest.full_report); }
    catch (failure) { if (active.current) setMoreError(failure instanceof Error ? failure.message : '完整报告下载失败'); }
    finally { if (active.current) setDownloading(false); }
  };
  const loadMore = async () => {
    if (!page?.next_cursor || moreLoading) return;
    setMoreLoading(true);
    setMoreError('');
    try {
      const next = await fetchProductTestReports(product, versionId, { environment, cursor: page.next_cursor });
      if (active.current) resource.setState((previous) => ({ ...previous, data: { ...next, items: [...(previous.data?.items || []), ...next.items.filter((item) => !previous.data?.items.some((current) => current.report_id === item.report_id))] } }));
    } catch (failure) { if (active.current) setMoreError(failure instanceof Error ? failure.message : '历史报告加载失败'); }
    finally { if (active.current) setMoreLoading(false); }
  };
  return <UspCard title="自动化测试与通知" action={<span className="usp-report-notification"><Bell size={15} aria-hidden="true" />通知暂未接入</span>}>
    <div className="usp-report-toolbar">
      <label className="usp-report-filter">测试环境<select aria-label="测试环境" value={environment} disabled={moreLoading} onChange={(event) => { setEnvironment(event.target.value); setDetailId(null); setMoreError(''); }}><option value="">全部环境</option>{(page?.environments || []).map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
      <button className="usp-button" type="button" disabled={resource.loading || moreLoading} onClick={resource.reload}>刷新报告</button>
    </div>
    <UspResourceState {...resource} label="测试报告" />
    {!resource.loading && !resource.error && !latest && <p className="usp-empty">暂无测试报告</p>}
    {latest && page && <>
      <ReportOverview report={latest} />
      <div className="usp-report-toolbar"><button className="usp-button" type="button" onClick={() => setDetailId(latest.report_id)}>查看详情</button>{latest.full_report && <button className="usp-button" type="button" disabled={downloading} onClick={() => { void downloadFull(); }}>{downloading ? '下载中…' : '下载完整报告'}</button>}<button className="usp-button" type="button" onClick={() => setHistory((previous) => !previous)}>{history ? '收起历史记录' : '历史测试记录'}</button></div>
      {history && <section className="usp-report-history" aria-label="历史测试记录">{page.items.map((item) => <button className="usp-report-history-row" type="button" key={item.report_id} onClick={() => setDetailId(item.report_id)}><span>{item.title}</span><span>{date(item.started_at)} · {item.environment.name} · {item.target_version} · {labels[item.status]}</span></button>)}{page.next_cursor && <button className="usp-button" type="button" disabled={moreLoading} onClick={() => { void loadMore(); }}>{moreLoading ? '加载中…' : '加载更多报告'}</button>}{moreError && <p className="usp-error" role="alert">{moreError}</p>}</section>}
    </>}
    {moreError && !history && <p className="usp-error" role="alert">{moreError}</p>}
    {detailId && <ReportDetails key={detailId} product={product} versionId={versionId} reportId={detailId} close={() => setDetailId(null)} />}
  </UspCard>;
}

export default function ProductTestReports({ versionId }: { versionId: string }) {
  const { product } = useProductApi();
  return <ReportPanel key={`${product}:${versionId}`} product={product} versionId={versionId} />;
}
