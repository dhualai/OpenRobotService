import { useCallback, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import { Bell, GitBranch } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { fetchUspManagedVersions, fetchUspVersions, fetchUspRelease, type UspVersionSaved } from '@/api/usp';
import { uspVersionStatus } from '@/shared/utils/uspVersion';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import UspDocuments from './components/UspDocuments';
import UspVersionProgress from './components/UspVersionProgress';
import UspVersionEditor from './components/UspVersionEditor';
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
  const managed = useUspResource(fetchUspManagedVersions);
  const [selectedId, setSelectedId] = useState('');
  const [editor, setEditor] = useState<'create' | 'rename' | null>(null);
  const versions = managed.data?.items || [];
  const activeId = versions.some((version) => version.version_id === selectedId) ? selectedId : managed.data?.current_version_id || '';
  const release = resource.data?.versions.find((version) => version.semver.replace(/^v/i, '') === activeId);
  const onVersionSaved = (response: UspVersionSaved) => {
    managed.setState({ data: response, loading: false, error: '' });
    setSelectedId(response.version_id);
    setEditor(null);
  };

  return (
    <div className="admin-view usp-product">
      <Navbar title="USP 调度产品" leftArrow onLeftClick={() => navigate('/admin')} fixed />
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div><span className="usp-hint">当前查看版本</span>{activeId && <><div className="usp-version-banner__number">v{activeId}</div><UspVersionProgress key={activeId} summary={null} /></>}<UspResourceState {...managed} label="版本列表" />{managed.data && !activeId && <p className="usp-hint">尚未维护版本，请新增版本</p>}</div>
          <div className="usp-version-banner__selector">{activeId && <><span className="usp-badge">{uspVersionStatus(activeId, new Date())}</span>
            <select aria-label="选择版本" value={activeId} disabled={editor !== null} onChange={(event) => setSelectedId(event.target.value)}>
              {versions.map(({ version_id }) => <option key={version_id} value={version_id}>v{version_id}（{uspVersionStatus(version_id, new Date())}）</option>)}
            </select></>}
            {managed.data?.can_edit && <><button className="usp-button" type="button" onClick={() => setEditor('create')}>新增版本</button>{activeId && <button className="usp-button" type="button" disabled={resource.loading || Boolean(resource.error)} title={resource.loading || resource.error ? '等待 Release 映射完成后再迁移历史配置' : undefined} onClick={() => setEditor('rename')}>修改版本号</button>}</>}
          </div>
        </section>
        {activeId && <>
        <UspCard title="版本定制分支" action={<GitBranch size={17} className="usp-muted" />}><p className="usp-empty usp-empty--compact">定制分支本次暂不接入</p></UspCard>
        <UspCard title="Release 与版本 tip"><div className="usp-release-grid"><div className="usp-release-box"><h3>Release 说明</h3>{release ? <ReleaseContent key={release.id} versionId={release.id} /> : resource.loading || resource.error ? <UspResourceState {...resource} label="发布版本" /> : <p className="usp-empty">该版本暂无 Release 说明</p>}</div><div className="usp-release-box"><h3>版本 tip</h3><p className="usp-empty">版本 tip 本次暂不接入</p></div></div></UspCard>
        <UspCard title="开发进度与工单" action={<span className="usp-badge">待接入</span>}><div className="usp-ticket-tabs"><span>需求单 —</span><span>Bug 单 —</span></div><p className="usp-empty">暂无版本工单，待接入“版本”类型工单</p></UspCard>
        <UspDocuments key={`documents:${activeId}`} versionId={activeId} />
        </>}
        <UspTopology />
        {activeId && <>
        <UspCard title="自动化测试与通知" action={<Bell size={17} className="usp-muted" />}><p className="usp-empty">自动化测试与通知尚未接入</p></UspCard>
        {resource.loading ? <UspCard title="版本参与人员"><UspResourceState {...resource} label="参与人员" /></UspCard> : <UspMembers key={`members:${activeId}`} versionId={activeId} fallbackVersionId={release?.id} legacyUnverified={Boolean(resource.error)} onRetryVersions={resource.reload} />}
        </>}
      </main>
      {editor && <UspVersionEditor versionId={editor === 'rename' ? activeId : undefined} fallbackVersionId={editor === 'rename' ? release?.id : undefined} onClose={() => setEditor(null)} onSaved={onVersionSaved} />}
    </div>
  );
}
