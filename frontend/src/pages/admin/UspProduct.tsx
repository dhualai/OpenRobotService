import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import { Bell, GitBranch } from 'lucide-react';
import { fetchUspManagedVersions, fetchUspVersions, type UspManagedVersion, type UspManagedVersions, type UspVersionSaved } from '@/api/usp';
import { uspVersionStatus } from '@/shared/utils/uspVersion';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import UspDocuments from './components/UspDocuments';
import UspVersionProgress from './components/UspVersionProgress';
import UspVersionEditor from './components/UspVersionEditor';
import UspKnowledgeRelease from './components/UspKnowledgeRelease';
import '@/shared/styles/usp-product.css';

export default function UspProduct({ releaseOnly = false }: { releaseOnly?: boolean }) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const resource = useUspResource(fetchUspVersions);
  const managed = useUspResource(fetchUspManagedVersions, true);
  const [selectedId, setSelectedId] = useState(() => searchParams.get('version') || '');
  const [editor, setEditor] = useState<'create' | 'rename' | null>(null);
  const [releaseContext, setReleaseContext] = useState<{ versionId: string; managed: UspManagedVersions } | null>(null);
  const selection = releaseContext?.managed || managed.data;
  const versions = selection?.items || [];
  const activeId = releaseContext?.versionId || (versions.some((version) => version.version_id === selectedId) ? selectedId : selection?.current_version_id || '');
  const release = resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === activeId);
  const statusFor = (version: UspManagedVersion) => version.status || (version.version_id === selection?.current_version_id ? '当前' : uspVersionStatus(version.version_id, new Date()));
  const activeVersion = versions.find((version) => version.version_id === activeId);
  const reloadManaged = managed.reload;
  const nextRefreshAt = managed.data?.next_refresh_at;
  useEffect(() => {
    if (editor || releaseContext) return;
    const refresh = () => reloadManaged();
    const onVisible = () => { if (document.visibilityState === 'visible') refresh(); };
    const refreshAt = nextRefreshAt ? Date.parse(nextRefreshAt) : NaN;
    const timeout = Number.isFinite(refreshAt) ? window.setTimeout(refresh, Math.max(100, refreshAt - Date.now())) : undefined;
    const interval = window.setInterval(onVisible, 60_000);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      window.clearTimeout(timeout);
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, [reloadManaged, nextRefreshAt, editor, releaseContext]);
  const onReleaseEditingChange = (editing: boolean) => {
    if (editing && managed.data) {
      setSelectedId(activeId);
      setReleaseContext({ versionId: activeId, managed: managed.data });
    } else {
      setReleaseContext(null);
      reloadManaged();
    }
  };
  const onVersionSaved = (response: UspVersionSaved) => {
    managed.setState({ data: response, loading: false, error: '' });
    setSelectedId(response.version_id === response.current_version_id ? '' : response.version_id);
    setEditor(null);
  };

  return (
    <div className={releaseOnly ? 'usp-product' : 'admin-view usp-product'}>
      {!releaseOnly && <Navbar title="USP 调度产品" leftArrow onLeftClick={() => navigate('/admin')} fixed />}
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div><span className="usp-hint">当前查看版本</span>{activeId && <><div className="usp-version-banner__number">v{activeId}</div><UspVersionProgress key={activeId} summary={null} /></>}<UspResourceState {...managed} label="版本列表" />{selection && !activeId && <p className="usp-hint">尚未维护版本，请新增版本</p>}</div>
          <div className="usp-version-banner__selector">{activeVersion && <><span className="usp-badge">{statusFor(activeVersion)}</span>
            <select aria-label="选择版本" value={activeId} disabled={editor !== null || releaseContext !== null} onChange={(event) => setSelectedId(event.target.value === selection?.current_version_id ? '' : event.target.value)}>
              {versions.map((version) => <option key={version.version_id} value={version.version_id}>v{version.version_id}（{statusFor(version)}）</option>)}
            </select></>}
            {selection?.can_edit && <><button className="usp-button" type="button" disabled={releaseContext !== null} onClick={() => setEditor('create')}>新增版本</button>{activeId && <button className="usp-button" type="button" disabled={releaseContext !== null || resource.loading || Boolean(resource.error)} title={resource.loading || resource.error ? '等待 Release 映射完成后再迁移历史配置' : undefined} onClick={() => setEditor('rename')}>修改版本号</button>}</>}
          </div>
        </section>
        <p className="usp-hint">每周一 09:00（北京时间）更新开发版本，人工指定的版本号优先。</p>
        {activeId && releaseOnly && (
          <UspCard title="Release 与版本 tip"><UspKnowledgeRelease key={activeId} versionId={activeId} onEditingChange={onReleaseEditingChange} /></UspCard>
        )}
        {!releaseOnly && <>
        {activeId && <>
        <Link to={{ pathname: '/version-management/release', search: `?version=${encodeURIComponent(activeId)}` }}>查看版本 Release</Link>
        <UspCard title="版本定制分支" action={<GitBranch size={17} className="usp-muted" />}><p className="usp-empty usp-empty--compact">定制分支本次暂不接入</p></UspCard>
        <UspCard title="开发进度与工单" action={<span className="usp-badge">待接入</span>}><div className="usp-ticket-tabs"><span>需求单 —</span><span>Bug 单 —</span></div><p className="usp-empty">暂无版本工单，待接入“版本”类型工单</p></UspCard>
        <UspDocuments key={`documents:${activeId}`} versionId={activeId} onEdit={() => setSelectedId(activeId)} />
        </>}
        <UspTopology />
        {activeId && <>
        <UspCard title="自动化测试与通知" action={<Bell size={17} className="usp-muted" />}><p className="usp-empty">自动化测试与通知尚未接入</p></UspCard>
        {resource.error && <UspCard title="历史人员关联"><UspResourceState {...resource} label="历史人员映射" /></UspCard>}
        {resource.loading ? <UspCard title="版本参与人员"><UspResourceState {...resource} label="参与人员" /></UspCard> : <UspMembers key={`members:${activeId}`} versionId={activeId} fallbackVersionId={release?.id} legacyUnverified={Boolean(resource.error)} onRetryVersions={resource.reload} onEdit={() => setSelectedId(activeId)} />}
        </>}
        </>}
      </main>
      {editor && <UspVersionEditor versionId={editor === 'rename' ? activeId : undefined} fallbackVersionId={editor === 'rename' ? release?.id : undefined} onClose={() => setEditor(null)} onSaved={onVersionSaved} />}
    </div>
  );
}
