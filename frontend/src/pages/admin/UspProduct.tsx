import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import type { UspManagedVersion, UspManagedVersions, UspVersionSaved } from '@/api/usp';
import { skipUspCurrentVersion } from '@/api/usp';
import { setOrsCurrentVersion } from '@/api/ors';
import { ApiError } from '@/api/client';
import { useAuthStore } from '@/stores/auth';
import { useProductApi } from './components/productApi';
import { uspVersionSchedule, uspVersionStatus } from '@/shared/utils/uspVersion';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import { isUspTestMember, previousDevelopmentVersion } from '@/shared/utils/uspTesterVersion';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import UspDocuments from './components/UspDocuments';
import UspVersionProgress from './components/UspVersionProgress';
import UspVersionEditor from './components/UspVersionEditor';
import UspKnowledgeRelease from './components/UspKnowledgeRelease';
import UspReleaseTask from './components/UspReleaseTask';
import ProductTestReports from './components/ProductTestReports';
import '@/shared/styles/usp-product.css';

function VersionSchedule({ start }: { start?: string | null }) {
  const schedule = uspVersionSchedule(start);
  if (!schedule) return <span className="usp-hint">暂无排期</span>;
  return (
    <div className="usp-version-schedule">
      <span>开发时间：{schedule.development}</span>
      <span>测试时间：{schedule.testing}</span>
    </div>
  );
}

export default function UspProduct({ releaseOnly = false }: { releaseOnly?: boolean }) {
  const { product, api: { fetchUspManagedVersions, fetchUspVersions, fetchUspMembers } } = useProductApi();
  const manual = product === 'ors';
  const isUspProductPage = !manual && !releaseOnly;
  const userId = useAuthStore((state) => state.userId);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const resource = useUspResource(fetchUspVersions);
  const managed = useUspResource(fetchUspManagedVersions, true);
  const [releaseTaskRefresh, setReleaseTaskRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState(() => searchParams.get('version') || '');
  const [editor, setEditor] = useState<'create' | 'rename' | null>(null);
  const [currentSaving, setCurrentSaving] = useState(false);
  const [currentError, setCurrentError] = useState('');
  const [releaseContext, setReleaseContext] = useState<{ versionId: string; managed: UspManagedVersions } | null>(null);
  const selection = releaseContext?.managed || managed.data;
  const versions = selection?.items || [];
  const currentId = selection?.current_version_id || '';
  const cardVersion = isUspProductPage && searchParams.get('editRelease') === '1' ? searchParams.get('version') : null;
  const explicitId = versions.some((version) => version.version_id === selectedId) ? selectedId : '';
  const invalidCard = Boolean(cardVersion && selection && !versions.some((v) => v.version_id === cardVersion));
  const previousId = isUspProductPage && userId && selection && currentId && !explicitId && !releaseContext
    ? previousDevelopmentVersion(selection) : undefined;
  const currentReleaseId = previousId ? resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === currentId)?.id : undefined;
  const roleLookupKey = previousId && !resource.loading ? JSON.stringify([userId, currentId, currentReleaseId]) : '';
  const loadTesterRole = useCallback(async () => {
    if (!roleLookupKey) return null;
    const isTester = await fetchUspMembers(currentId, currentReleaseId)
      .then(({ items }) => isUspTestMember(items, userId), () => false);
    return { key: roleLookupKey, isTester };
  }, [roleLookupKey, fetchUspMembers, currentId, currentReleaseId, userId]);
  const testerRole = useUspResource(loadTesterRole);
  const matchedRole = roleLookupKey && testerRole.data?.key === roleLookupKey ? testerRole.data : null;
  const checkingRole = Boolean(previousId && !matchedRole);
  const activeId = releaseContext?.versionId || explicitId || (checkingRole ? '' : (matchedRole?.isTester && previousId) || currentId);
  const release = resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === activeId);
  const statusFor = (version: UspManagedVersion) => version.status || (version.version_id === selection?.current_version_id ? '当前' : manual ? '计划中' : uspVersionStatus(version.version_id, new Date()));
  const activeVersion = versions.find((version) => version.version_id === activeId);
  const nextPlannedId = selection?.next_planned_version_id;
  const canSkip = isUspProductPage && selection?.can_edit && currentId && activeId === currentId && nextPlannedId;
  const skipDisabled = Boolean(editor || releaseContext || currentSaving || managed.loading || managed.error);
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
  const selectVersion = (versionId: string, currentVersionId: string | null = currentId) => {
    if (!mounted.current) return;
    if (!isUspProductPage) {
      setSelectedId(versionId === currentVersionId ? '' : versionId);
      return;
    }
    setSelectedId(versionId);
    const params = new URLSearchParams(searchParams);
    params.set('version', versionId);
    params.delete('editRelease');
    setSearchParams(params, { replace: true });
  };
  const onReleaseEditingChange = (editing: boolean) => {
    if (editing && managed.data) {
      setSelectedId(activeId);
      setReleaseContext({ versionId: activeId, managed: managed.data });
    } else {
      setReleaseContext(null);
      if (cardVersion === activeId) selectVersion(activeId);
      reloadManaged();
    }
  };
  const onVersionSaved = (response: UspVersionSaved) => {
    managed.setState({ data: response, loading: false, error: '' });
    selectVersion(response.version_id, response.current_version_id);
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
  const skipCurrent = async () => {
    if (!canSkip || !nextPlannedId || skipDisabled) return;
    if (!window.confirm(`跳过 v${currentId}，将 v${nextPlannedId} 提前为本周开发版本？\n原版本的工单、文档和 Release 等资料会保留。`)) return;
    setCurrentSaving(true);
    setCurrentError('');
    try {
      onVersionSaved(await skipUspCurrentVersion(currentId, nextPlannedId));
    } catch (failure) {
      setCurrentError(failure instanceof Error ? failure.message : '跳过当前版本失败，请重试');
      if (failure instanceof ApiError && failure.statusCode === 409) reloadManaged();
    } finally {
      setCurrentSaving(false);
    }
  };

  if (invalidCard && !releaseContext) {
    return <main className="usp-product__content"><p role="alert">卡片对应的版本不存在或已改号，请核对版本号。</p>
      <button className="usp-button" onClick={() => navigate('/admin/usp', { replace: true })}>查看 USP 版本列表</button>
    </main>;
  }

  return (
    <div className={releaseOnly ? 'usp-product' : 'admin-view usp-product'}>
      {!releaseOnly && <Navbar title={manual ? 'ORS 服务号' : 'USP 调度产品'} leftArrow onLeftClick={() => navigate('/admin')} fixed />}
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div>
            <span className="usp-hint">当前查看版本</span>
            {activeId && <>
              <div className="usp-version-banner__heading">
                <div className="usp-version-banner__number">v{activeId}</div>
                {isUspProductPage && <VersionSchedule start={activeVersion?.development_start} />}
              </div>
              <UspVersionProgress key={activeId} summary={null} />
            </>}
            <UspResourceState {...managed} label="版本列表" />
            {checkingRole ? <p className="usp-hint" role="status">正在确认默认查看版本…</p> : selection && !activeId && <p className="usp-hint">尚未维护版本，请新增版本</p>}
          </div>
          <div className="usp-version-banner__selector">{activeVersion && <><span className="usp-badge">{statusFor(activeVersion)}</span>
            <select aria-label="选择版本" value={activeId} disabled={editor !== null || releaseContext !== null || currentSaving} onChange={(event) => { setCurrentError(''); selectVersion(event.target.value); }}>
              {versions.map((version) => <option key={version.version_id} value={version.version_id}>v{version.version_id}（{statusFor(version)}）</option>)}
            </select></>}
            {selection?.can_edit && <><button className="usp-button" type="button" disabled={releaseContext !== null || currentSaving} onClick={() => setEditor('create')}>新增版本</button>{activeId && <button className="usp-button" type="button" disabled={releaseContext !== null || currentSaving || resource.loading || Boolean(resource.error)} title={resource.loading || resource.error ? '等待 Release 映射完成后再迁移历史配置' : undefined} onClick={() => setEditor('rename')}>修改版本号</button>}{manual && activeId && activeId !== selection.current_version_id && <button className="usp-button usp-button--primary" type="button" disabled={releaseContext !== null || editor !== null || currentSaving} onClick={setCurrent}>{currentSaving ? '正在切换…' : '设为当前开发版本'}</button>}</>}
            {canSkip && <button className="usp-button" type="button" disabled={skipDisabled} onClick={skipCurrent}>{currentSaving ? '正在切换…' : '跳过当前版本'}</button>}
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
          <UspKnowledgeRelease key={activeId} versionId={activeId} openEditor={cardVersion === activeId} onTaskCompleted={() => setReleaseTaskRefresh((n) => n + 1)} onEditingChange={onReleaseEditingChange} />
        </UspCard>
        <UspReleaseTask key={`${product}:${activeId}:${releaseTaskRefresh}`} versionId={activeId} onEdit={() => setSelectedId(activeId)} />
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
