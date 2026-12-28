import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import type { UspManagedVersion, UspManagedVersions, UspVersionSaved } from '@/api/usp';
import { setOrsCurrentVersion } from '@/api/ors';
import { useAuthStore } from '@/stores/auth';
import { useProductApi } from './components/productApi';
import { uspVersionStatus } from '@/shared/utils/uspVersion';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import UspDocuments from './components/UspDocuments';
import UspVersionProgress from './components/UspVersionProgress';
import UspVersionEditor from './components/UspVersionEditor';
import UspKnowledgeRelease from './components/UspKnowledgeRelease';
import UspReleaseTask from './components/UspReleaseTask';
import ProductTestReports from './components/ProductTestReports';
import '@/shared/styles/usp-product.css';

const DEVELOPMENT_WEEK_MS = 7 * 24 * 60 * 60 * 1000;

function previousDevelopmentVersion(selection: UspManagedVersions, currentId: string) {
  const nextRefresh = Date.parse(selection.next_refresh_at ?? '');
  const currentStart = Date.parse(selection.items.find((version) => version.version_id === currentId)?.development_start ?? '');
  const previousStart = Number.isFinite(nextRefresh) ? nextRefresh - 2 * DEVELOPMENT_WEEK_MS : currentStart - DEVELOPMENT_WEEK_MS;
  return selection.items.find((version) => version.version_id !== currentId && version.status !== '计划中'
    && Date.parse(version.development_start ?? '') === previousStart)?.version_id;
}

export default function UspProduct({ releaseOnly = false }: { releaseOnly?: boolean }) {
  const { product, api: { fetchUspManagedVersions, fetchUspVersions, fetchUspMembers } } = useProductApi();
  const manual = product === 'ors';
  const roleBasedDefault = !manual && !releaseOnly;
  const userId = useAuthStore((state) => state.userId);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const resource = useUspResource(fetchUspVersions);
  const managed = useUspResource(fetchUspManagedVersions, true);
  const [selectedId, setSelectedId] = useState(() => searchParams.get('version') || '');
  const [editor, setEditor] = useState<'create' | 'rename' | null>(null);
  const [currentSaving, setCurrentSaving] = useState(false);
  const [currentError, setCurrentError] = useState('');
  const [releaseContext, setReleaseContext] = useState<{ versionId: string; managed: UspManagedVersions } | null>(null);
  const selection = releaseContext?.managed || managed.data;
  const versions = selection?.items || [];
  const currentId = selection?.current_version_id || '';
  const explicitId = versions.some((version) => version.version_id === selectedId) ? selectedId : '';
  const previousId = roleBasedDefault && userId && selection && currentId && !explicitId && !releaseContext
    ? previousDevelopmentVersion(selection, currentId) : undefined;
  const currentReleaseId = previousId ? resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === currentId)?.id : undefined;
  const roleLookupKey = previousId && !resource.loading ? JSON.stringify([userId, currentId, currentReleaseId]) : '';
  const loadTesterRole = useCallback(async () => {
    if (!roleLookupKey) return null;
    const isTester = await fetchUspMembers(currentId, currentReleaseId)
      .then(({ items }) => items.some((member) => member.user_id === userId && member.role === '测试'), () => false);
    return { key: roleLookupKey, isTester };
  }, [roleLookupKey, fetchUspMembers, currentId, currentReleaseId, userId]);
  const testerRole = useUspResource(loadTesterRole);
  const matchedRole = roleLookupKey && testerRole.data?.key === roleLookupKey ? testerRole.data : null;
  const checkingRole = Boolean(previousId && !matchedRole);
  const activeId = releaseContext?.versionId || explicitId || (checkingRole ? '' : (matchedRole?.isTester && previousId) || currentId);
  const release = resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === activeId);
  const statusFor = (version: UspManagedVersion) => version.status || (version.version_id === selection?.current_version_id ? '当前' : manual ? '计划中' : uspVersionStatus(version.version_id, new Date()));
  const activeVersion = versions.find((version) => version.version_id === activeId);
  const reloadManaged = managed.reload;
  const nextRefreshAt = managed.data?.next_refresh_at;
  useEffect(() => {
    if (editor || releaseContext || currentSaving) return;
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
  }, [reloadManaged, nextRefreshAt, editor, releaseContext, currentSaving]);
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
    setSelectedId(!roleBasedDefault && response.version_id === response.current_version_id ? '' : response.version_id);
    setEditor(null);
  };
  const setCurrent = async () => {
    if (!manual || !activeId || currentSaving) return;
    setCurrentSaving(true);
    setCurrentError('');
    try {
      onVersionSaved(await setOrsCurrentVersion(activeId));
    } catch (failure) {
      setCurrentError(failure instanceof Error ? failure.message : '切换当前开发版本失败，请重试');
    } finally {
      setCurrentSaving(false);
    }
  };

  return (
    <div className={releaseOnly ? 'usp-product' : 'admin-view usp-product'}>
      {!releaseOnly && <Navbar title={manual ? 'ORS 服务号' : 'USP 调度产品'} leftArrow onLeftClick={() => navigate('/admin')} fixed />}
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div><span className="usp-hint">当前查看版本</span>{activeId && <><div className="usp-version-banner__number">v{activeId}</div><UspVersionProgress key={activeId} summary={null} /></>}<UspResourceState {...managed} label="版本列表" />{checkingRole ? <p className="usp-hint" role="status">正在确认默认查看版本…</p> : selection && !activeId && <p className="usp-hint">尚未维护版本，请新增版本</p>}</div>
          <div className="usp-version-banner__selector">{activeVersion && <><span className="usp-badge">{statusFor(activeVersion)}</span>
            <select aria-label="选择版本" value={activeId} disabled={editor !== null || releaseContext !== null || currentSaving} onChange={(event) => { setCurrentError(''); setSelectedId(!roleBasedDefault && event.target.value === currentId ? '' : event.target.value); }}>
              {versions.map((version) => <option key={version.version_id} value={version.version_id}>v{version.version_id}（{statusFor(version)}）</option>)}
            </select></>}
            {selection?.can_edit && <><button className="usp-button" type="button" disabled={releaseContext !== null || currentSaving} onClick={() => setEditor('create')}>新增版本</button>{activeId && <button className="usp-button" type="button" disabled={releaseContext !== null || currentSaving || resource.loading || Boolean(resource.error)} title={resource.loading || resource.error ? '等待 Release 映射完成后再迁移历史配置' : undefined} onClick={() => setEditor('rename')}>修改版本号</button>}{manual && activeId && activeId !== selection.current_version_id && <button className="usp-button usp-button--primary" type="button" disabled={releaseContext !== null || editor !== null || currentSaving} onClick={setCurrent}>{currentSaving ? '正在切换…' : '设为当前开发版本'}</button>}</>}
          </div>
        </section>
        <p className="usp-hint">{manual ? '版本号和当前开发版本均由人工维护，不按日期自动创建或切换版本。' : '每周一 09:00（北京时间）更新开发版本，人工指定的版本号优先。'}</p>
        {currentError && <p className="usp-error" role="alert">{currentError}</p>}
        {activeId && releaseOnly && (
          <UspCard title="Release 与版本 tip"><UspKnowledgeRelease key={activeId} versionId={activeId} onEditingChange={onReleaseEditingChange} /></UspCard>
        )}
        {!releaseOnly && <>
        {activeId && <>
        <UspCard title="Release 与版本 tip">
          <UspKnowledgeRelease key={activeId} versionId={activeId} onEditingChange={onReleaseEditingChange} />
        </UspCard>
        <UspReleaseTask key={`${product}:${activeId}`} versionId={activeId} onEdit={() => setSelectedId(activeId)} />
        <ProductTestReports versionId={activeId} />
        <UspDocuments key={`documents:${activeId}`} versionId={activeId} onEdit={() => setSelectedId(activeId)} />
        </>}
        <UspTopology />
        {activeId && <>
        {resource.loading ? <UspCard title="版本参与人员"><UspResourceState {...resource} label="参与人员" /></UspCard> : <UspMembers key={`members:${activeId}`} versionId={activeId} fallbackVersionId={release?.id} legacyUnverified={Boolean(resource.error)} onRetryVersions={resource.reload} onEdit={() => setSelectedId(activeId)} />}
        </>}
        </>}
      </main>
      {editor && <UspVersionEditor versionId={editor === 'rename' ? activeId : undefined} fallbackVersionId={editor === 'rename' ? release?.id : undefined} onClose={() => setEditor(null)} onSaved={onVersionSaved} />}
    </div>
  );
}
