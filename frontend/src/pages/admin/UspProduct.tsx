import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import { Bell, GitBranch } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { fetchUspVersions, fetchUspRelease } from '@/api/usp';
import { listUspVersions, uspVersionForDate } from '@/shared/utils/uspVersion';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import UspDocuments from './components/UspDocuments';
import UspVersionProgress from './components/UspVersionProgress';
import '@/shared/styles/usp-product.css';

function ReleaseContent({ versionId }: { versionId: string }) {
  const load = useCallback(() => fetchUspRelease(versionId), [versionId]);
  const resource = useUspResource(load);
  const fields = [
    ['新增内容', resource.data?.added], ['修复内容', resource.data?.fixed], ['备注', resource.data?.remark],
  ].filter(([, content]) => content?.trim());

  return <>
    <UspResourceState {...resource} label="版本说明" />
    {resource.data && (fields.length ? fields.map(([title, content]) => <div className="usp-release-section" key={title}><h4>{title}</h4><div className="usp-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={{ a: ({ children, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer">{children}</a> }}>{content || ''}</ReactMarkdown></div></div>) : <p className="usp-empty">该版本暂无 Release 说明</p>)}
  </>;
}

export default function UspProduct() {
  const navigate = useNavigate();
  const resource = useUspResource(fetchUspVersions);
  const [today, setToday] = useState(() => new Date());
  const [selectedId, setSelectedId] = useState('');
  const versions = useMemo(() => listUspVersions(today), [today]);
  const activeId = versions.some((version) => version.version === selectedId) ? selectedId : uspVersionForDate(today);
  const selected = versions.find((version) => version.version === activeId);
  const release = resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === activeId);
  const pinSelectedVersion = () => setSelectedId(activeId);

  useEffect(() => {
    const refresh = () => setToday(new Date());
    const interval = window.setInterval(refresh, 60_000);
    document.addEventListener('visibilitychange', refresh);
    return () => { window.clearInterval(interval); document.removeEventListener('visibilitychange', refresh); };
  }, []);

  return (
    <div className="admin-view usp-product">
      <Navbar title="USP 调度产品" leftArrow onLeftClick={() => navigate('/admin')} fixed />
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div><span className="usp-hint">当前查看版本</span><div className="usp-version-banner__number">v{activeId}</div><UspVersionProgress key={activeId} summary={null} /></div>
          <div className="usp-version-banner__selector">{selected && <span className="usp-badge">{selected.status}</span>}
            <select aria-label="选择版本" value={activeId} onChange={(event) => setSelectedId(event.target.value)}>
              {versions.map((version) => <option key={version.version} value={version.version}>v{version.version}（{version.status}）</option>)}
            </select>
          </div>
        </section>
        <UspCard title="版本定制分支" action={<GitBranch size={17} className="usp-muted" />}><p className="usp-empty usp-empty--compact">定制分支本次暂不接入</p></UspCard>
        <UspCard title="Release 与版本 tip"><div className="usp-release-grid"><div className="usp-release-box"><h3>Release 说明</h3>{release ? <ReleaseContent key={release.id} versionId={release.id} /> : resource.loading || resource.error ? <UspResourceState {...resource} label="发布版本" /> : <p className="usp-empty">该版本暂无 Release 说明</p>}</div><div className="usp-release-box"><h3>版本 tip</h3><p className="usp-empty">版本 tip 本次暂不接入</p></div></div></UspCard>
        <UspCard title="开发进度与工单" action={<span className="usp-badge">待接入</span>}><div className="usp-ticket-tabs"><span>需求单 —</span><span>Bug 单 —</span></div><p className="usp-empty">暂无版本工单，待接入“版本”类型工单</p></UspCard>
        <UspDocuments key={`documents:${activeId}`} versionId={activeId} onEdit={pinSelectedVersion} />
        <UspTopology />
        <UspCard title="自动化测试与通知" action={<Bell size={17} className="usp-muted" />}><p className="usp-empty">自动化测试与通知尚未接入</p></UspCard>
        {resource.loading ? <UspCard title="版本参与人员"><UspResourceState {...resource} label="参与人员" /></UspCard> : <UspMembers key={`members:${activeId}`} versionId={activeId} fallbackVersionId={release?.id} legacyUnverified={Boolean(resource.error)} onRetryVersions={resource.reload} onEdit={pinSelectedVersion} />}
      </main>
    </div>
  );
}
