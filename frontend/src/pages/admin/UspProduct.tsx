import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import { Bell, FileText, GitBranch, ExternalLink } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { fetchUspVersions, fetchUspRelease, fetchUspRequirements, uspPortalUrl, type UspVersion } from '@/api/usp';
import { UspCard, UspResourceState } from './components/UspCard';
import { useUspResource } from './components/uspResource';
import UspTopology from './components/UspTopology';
import UspMembers from './components/UspMembers';
import '@/shared/styles/usp-product.css';

function versionLabel(version: UspVersion): string {
  const tags = version.tags || (version.tag ? [version.tag] : []);
  if (tags.includes('dev')) return '开发中';
  if (tags.includes('latest')) return '当前';
  if (tags.includes('stable')) return '稳定版';
  return version.published ? '已发布' : '未发布';
}

function versionNumber(version: UspVersion): string {
  return version.semver.startsWith('v') ? version.semver : `v${version.semver}`;
}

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

function VersionDocuments() {
  const resource = useUspResource(fetchUspRequirements);
  return (
    <UspCard title="版本文档">
      <div className="usp-doc-group"><h3>产品文档</h3><p className="usp-hint">USP 全部需求文档，暂未按版本关联</p>
        <UspResourceState {...resource} label="产品文档" />
        {resource.data && (resource.data.length ? <ul className="usp-doc-list">{resource.data.map((document) => <li key={document.id}><a href={uspPortalUrl(`usp/requirements/${encodeURIComponent(document.id)}`)} target="_blank" rel="noopener noreferrer"><FileText size={15} /><span>{document.title}</span><ExternalLink size={12} /></a></li>)}</ul> : <p className="usp-empty">暂无产品需求文档</p>)}
      </div>
      <div className="usp-doc-group"><h3>技术方案文档</h3><p className="usp-empty usp-empty--compact">暂无技术方案文档</p></div>
      <div className="usp-doc-group"><h3>Bug 记录文档</h3><p className="usp-empty usp-empty--compact">暂无 Bug 记录文档</p></div>
    </UspCard>
  );
}

export default function UspProduct() {
  const navigate = useNavigate();
  const resource = useUspResource(fetchUspVersions);
  const [selectedId, setSelectedId] = useState('');
  const versions = useMemo(() => [...(resource.data?.versions || [])].sort((first, second) => second.semver.localeCompare(first.semver, undefined, { numeric: true })), [resource.data]);
  const preferred = [selectedId, resource.data?.tags?.dev?.id, versions.find((version) => version.tags?.includes('dev'))?.id, resource.data?.tags?.latest?.id];
  const activeId = preferred.find((versionId) => versions.some((version) => version.id === versionId)) || versions[0]?.id || '';
  const selected = versions.find((version) => version.id === activeId);

  return (
    <div className="admin-view usp-product">
      <Navbar title="USP 调度产品" leftArrow onLeftClick={() => navigate('/admin')} fixed />
      <main className="usp-product__content">
        <section className="mac-card usp-version-banner" aria-label="当前查看版本">
          <div><span className="usp-hint">当前查看版本</span><div className="usp-version-banner__number">{selected ? versionNumber(selected) : resource.loading ? '加载中…' : resource.error ? '版本加载失败' : '暂无发布版本'}</div><span className="usp-hint">开发进度待版本工单接入后展示</span></div>
          <div className="usp-version-banner__selector">{selected && <span className="usp-badge">{versionLabel(selected)}</span>}
            <select aria-label="选择版本" value={activeId} disabled={!versions.length} onChange={(event) => setSelectedId(event.target.value)}>
              {!versions.length && <option value="">暂无可选版本</option>}
              {versions.map((version) => <option key={version.id} value={version.id}>{versionNumber(version)}（{versionLabel(version)}）</option>)}
            </select>
          </div>
          {resource.error && <UspResourceState {...resource} label="发布版本" />}
        </section>
        <UspCard title="版本定制分支" action={<GitBranch size={17} className="usp-muted" />}><p className="usp-empty usp-empty--compact">定制分支本次暂不接入</p></UspCard>
        <UspCard title="Release 与版本 tip"><div className="usp-release-grid"><div className="usp-release-box"><h3>Release 说明</h3>{selected ? <ReleaseContent key={selected.id} versionId={selected.id} /> : <p className="usp-empty">请先选择发布版本</p>}</div><div className="usp-release-box"><h3>版本 tip</h3><p className="usp-empty">版本 tip 本次暂不接入</p></div></div></UspCard>
        <UspCard title="开发进度与工单" action={<span className="usp-badge">待接入</span>}><div className="usp-ticket-tabs"><span>需求单 —</span><span>Bug 单 —</span></div><p className="usp-empty">暂无版本工单，待接入“版本”类型工单</p></UspCard>
        <VersionDocuments />
        <UspTopology />
        <UspCard title="自动化测试与通知" action={<Bell size={17} className="usp-muted" />}><p className="usp-empty">自动化测试与通知尚未接入</p></UspCard>
        <UspMembers key={activeId} versionId={selected?.id || ''} />
      </main>
    </div>
  );
}
