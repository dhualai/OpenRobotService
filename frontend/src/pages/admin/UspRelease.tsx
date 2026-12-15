import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  fetchUspReleaseDetail,
  fetchUspReleaseVersions,
  saveUspReleaseContent,
  updateUspReleaseSourceItem,
  type UspReleaseDetail,
  type UspReleaseSourceItem,
  type UspReleaseSourcePatch,
  type UspReleaseVersionSummary,
} from '@/api/uspRelease';
import './UspRelease.css';

const SECTION_ORDER = ['新增功能', '功能优化', '功能变更', '问题修复', '升级说明', '已知问题'];
function sourceTypeLabel(type: string) {
  if (type === 'bug') return 'Bug';
  if (type === 'requirement') return '需求';
  if (type === 'task') return '工单';
  return type || '工单';
}

function fallbackMarkdown(detail: UspReleaseDetail): string {
  const lines = [`# USP ${detail.version_id} 版本说明`, ''];
  for (const section of SECTION_ORDER) {
    const sec = detail.items.filter((item) => item.section === section);
    if (!sec.length) continue;
    lines.push(`## ${section}`);
    const grouped = new Map<string, typeof sec>();
    const seen = new Set<string>();
    for (const item of sec) {
      const key = `${item.platform_name}::${item.title}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const list = grouped.get(item.platform_name) || [];
      list.push(item);
      grouped.set(item.platform_name, list);
    }
    for (const [platform, items] of grouped) {
      lines.push(`### ${platform}`);
      for (const item of items) lines.push(`- ${item.title}`);
    }
    lines.push('');
  }
  return lines.join('\n').trim() + '\n';
}

export default function UspRelease() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [versions, setVersions] = useState<UspReleaseVersionSummary[]>([]);
  const [versionSearch, setVersionSearch] = useState('');
  const [selectedVersion, setSelectedVersion] = useState(searchParams.get('version') || '');
  const [detail, setDetail] = useState<UspReleaseDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<'release' | 'sources'>('release');

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [draftTip, setDraftTip] = useState('');
  const [saving, setSaving] = useState(false);
  const [releaseHint, setReleaseHint] = useState('');


  const [fPlatform, setFPlatform] = useState('');
  const [fType, setFType] = useState('');
  const [fSection, setFSection] = useState('');
  const [fEnv, setFEnv] = useState('');
  const [fSearch, setFSearch] = useState('');

  const [editingSource, setEditingSource] = useState<UspReleaseSourceItem | null>(null);
  const [sourcePatch, setSourcePatch] = useState<UspReleaseSourcePatch>({});
  const [sourceSaving, setSourceSaving] = useState(false);

  const latestVersion = versions[versions.length - 1]?.version_id || '';
  const activeVersion = selectedVersion || latestVersion;
  const documentContent = detail?.document?.content?.trim() ? detail.document.content : detail ? fallbackMarkdown(detail) : '';
  const visibleVersions = useMemo(() => {
    const q = versionSearch.trim().toLowerCase();
    return versions.slice().reverse().filter((item) => !q || item.version_id.toLowerCase().includes(q));
  }, [versions, versionSearch]);

  const loadVersions = async () => {
    try {
      const response = await fetchUspReleaseVersions();
      setVersions(response.items);
      const requested = searchParams.get('version');
      if (!requested && response.items.length) setSelectedVersion(response.items[response.items.length - 1].version_id);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '加载版本列表失败');
    }
  };

  useEffect(() => { loadVersions(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!activeVersion) return;
    let cancelled = false;
    setLoading(true);
    setError('');
    setEditing(false);
    fetchUspReleaseDetail(activeVersion)
      .then((response) => {
        if (cancelled) return;
        setDetail(response);
        setSelectedVersion(activeVersion);
        if (!response.can_view_sources) setTab((current) => current === 'sources' ? 'release' : current);
        setFPlatform('');
        setFType('');
        setFSection('');
        setFEnv('');
        setFSearch('');
      })
      .catch((failure) => {
        if (cancelled) return;
        setDetail(null);
        setError(failure instanceof Error ? failure.message : '加载版本 Release 失败');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [activeVersion]);

  const selectVersion = (versionId: string) => {
    setSelectedVersion(versionId);
    setSearchParams({ version: versionId });
    setReleaseHint('');
  };

  const startEdit = () => {
    setDraft(documentContent);
    setDraftTip(detail?.document?.tip || '');
    setEditing(true);
  };

  const cancelEdit = () => {
    setEditing(false);
    setDraft('');
  };

  const saveContent = async () => {
    if (!activeVersion || saving) return;
    setSaving(true);
    setError('');
    try {
      const response = await saveUspReleaseContent(activeVersion, { content: draft, tip: draftTip });
      setDetail((current) => current ? { ...current, document: response.document } : current);
      setEditing(false);
      setReleaseHint('已保存到数据库');
      setVersions((current) => current.map((item) => item.version_id === activeVersion ? { ...item, generated: true } : item));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '保存 Release 失败');
    } finally {
      setSaving(false);
    }
  };

  const copyRelease = async () => {
    try {
      await navigator.clipboard?.writeText(documentContent);
      setReleaseHint('已复制');
    } catch {
      setReleaseHint('复制失败，请手动选择文本复制');
    }
  };

  const openSourceEdit = (source: UspReleaseSourceItem) => {
    setEditingSource(source);
    setSourcePatch({
      fixed_version: source.fixed_version, found_version: source.found_version,
      introduced_version: source.introduced_version, affected_versions: source.affected_versions,
      introduced_evidence: source.introduced_evidence,
    });
  };

  const saveSourcePatch = async () => {
    if (!editingSource || sourceSaving) return;
    setSourceSaving(true);
    setError('');
    try {
      const updated = await updateUspReleaseSourceItem(editingSource.id, sourcePatch);
      setDetail((current) => current ? { ...current, sources: current.sources.map((source) => source.id === updated.id ? updated : source) } : current);
      setEditingSource(null);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '保存版本溯源信息失败');
    } finally {
      setSourceSaving(false);
    }
  };

  const platforms = useMemo(() => [...new Set((detail?.sources || []).map((source) => source.platform_name))].sort(), [detail]);
  const sourceTypes = useMemo(() => [...new Set((detail?.sources || []).map((source) => source.source_type).filter(Boolean))].sort(), [detail]);
  const sections = useMemo(() => [...new Set((detail?.sources || []).map((source) => source.section))].filter(Boolean).sort(), [detail]);
  const envs = useMemo(() => [...new Set((detail?.sources || []).map((source) => source.deploy_env).filter(Boolean))].sort(), [detail]);
  const filteredSources = useMemo(() => {
    const q = fSearch.trim().toLowerCase();
    return (detail?.sources || []).filter((source) => (
      (!fPlatform || source.platform_name === fPlatform)
      && (!fType || source.source_type === fType)
      && (!fSection || source.section === fSection)
      && (!fEnv || source.deploy_env === fEnv)
      && (!q || [source.source_title, source.source_id, source.raw_line].join(' ').toLowerCase().includes(q))
    ));
  }, [detail, fPlatform, fType, fSection, fEnv, fSearch]);

  const headerMeta = detail ? (
    <>
      <span>发布日期：{detail.release_date || '-'}</span>
      <span>需求 {detail.summary.counts.requirement}</span>
      <span>Bug {detail.summary.counts.bug}</span>
      <span>共 {detail.summary.counts.total} 条来源</span>
      {Object.entries(detail.summary.platforms).map(([platform, count]) => <span className="usp-release-pill" key={platform}>{platform} {count}</span>)}
    </>
  ) : null;

  return (
    <div className="usp-release-page">
      <Navbar title="USP Release" leftArrow onLeftClick={() => navigate('/admin')} fixed />
      <div className="usp-release-layout">
        <aside className="usp-release-sidebar">
          <div className="usp-release-hint" style={{ padding: '0 4px 8px' }}>版本 Release 工作台（数据库维护）</div>
          <input
            className="usp-release-sidebar__search"
            placeholder="搜索版本"
            value={versionSearch}
            onChange={(event) => setVersionSearch(event.target.value)}
          />
          <div className="usp-release-version-list">
            {visibleVersions.map((version) => (
              <div
                key={version.version_id}
                className={`usp-release-version ${version.version_id === activeVersion ? 'usp-release-version--active' : ''}`}
                onClick={() => selectVersion(version.version_id)}
              >
                <div>
                  <strong>v{version.version_id}</strong>
                  <small>{version.release_date || '-'} · {version.counts.total} 条来源</small>
                </div>
                {version.generated ? <span className="usp-release-badge usp-release-badge--green">已生成</span> : <span className="usp-release-badge">结构化预览</span>}
              </div>
            ))}
            {!visibleVersions.length && <div className="usp-release-empty">暂无版本数据</div>}
          </div>
        </aside>

        <main className="usp-release-main">
          {error && <div className="usp-release-error" role="alert">{error}</div>}
          {!activeVersion ? <div className="usp-release-empty">暂无 USP Release 数据，请先导入历史 Release。</div> : null}
          {activeVersion && (
            <>
              <div className="usp-release-header">
                <h1>USP {activeVersion} 版本说明</h1>
                <div className="usp-release-meta">{headerMeta}</div>
              </div>
              <div className="usp-release-tabs">
                <button className={`usp-release-tab ${tab === 'release' ? 'usp-release-tab--active' : ''}`} onClick={() => setTab('release')}>Release 预览</button>
                {detail?.can_view_sources && <button className={`usp-release-tab ${tab === 'sources' ? 'usp-release-tab--active' : ''}`} onClick={() => setTab('sources')}>来源工单</button>}
              </div>

              {loading && <div className="usp-release-empty">加载中…</div>}
              {!loading && tab === 'release' && detail && (
                <section className="usp-release-card">
                  <div className="usp-release-toolbar">
                    <button className="usp-release-btn" onClick={copyRelease}>复制 Release</button>
                    {detail.can_edit && !editing && <button className="usp-release-btn" onClick={startEdit}>编辑 Release</button>}
                    {editing && <><button className="usp-release-btn usp-release-btn--primary" disabled={saving} onClick={saveContent}>{saving ? '正在保存…' : '保存修改'}</button><button className="usp-release-btn" disabled={saving} onClick={cancelEdit}>取消</button></>}
                    {detail.document?.updated_at && <span className="usp-release-hint">最后编辑：{detail.document.updated_by || '未知'} · {detail.document.updated_at}</span>}
                    {releaseHint && <span className="usp-release-hint">{releaseHint}</span>}
                  </div>
                  <div className="usp-release-split">
                    <div className="usp-release-split__main">
                      {editing ? (
                        <textarea className="usp-release-editor" aria-label="Release 内容" value={draft} onChange={(event) => setDraft(event.target.value)} />
                      ) : (
                        <div className="usp-release-md">
                          <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml>{documentContent}</ReactMarkdown>
                        </div>
                      )}
                    </div>
                    <aside className="usp-release-tip" aria-label="版本 tip">
                      <h3>版本 tip</h3>
                      {editing ? (
                        <textarea className="usp-release-tip__editor" aria-label="版本 tip 内容" value={draftTip} onChange={(event) => setDraftTip(event.target.value)} placeholder="填写该版本的版本 tip，例如升级前注意事项" />
                      ) : detail.document?.tip?.trim() ? (
                        <div className="usp-release-md"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml>{detail.document.tip}</ReactMarkdown></div>
                      ) : <p className="usp-release-empty">该版本暂无版本 tip</p>}
                    </aside>
                  </div>
                </section>
              )}

              {!loading && tab === 'sources' && detail && detail.can_view_sources && (
                <section className="usp-release-card">
                  <div className="usp-release-toolbar">
                    <select value={fPlatform} onChange={(event) => setFPlatform(event.target.value)} aria-label="筛选平台">
                      <option value="">全部平台</option>
                      {platforms.map((platform) => <option key={platform} value={platform}>{platform}</option>)}
                    </select>
                    <select value={fType} onChange={(event) => setFType(event.target.value)} aria-label="筛选来源类型">
                      <option value="">全部来源</option>
                      {sourceTypes.map((type) => <option key={type} value={type}>{sourceTypeLabel(type)}</option>)}
                    </select>
                    <select value={fSection} onChange={(event) => setFSection(event.target.value)} aria-label="筛选章节">
                      <option value="">全部章节</option>
                      {sections.map((section) => <option key={section} value={section}>{section}</option>)}
                    </select>
                    <select value={fEnv} onChange={(event) => setFEnv(event.target.value)} aria-label="筛选部署环境">
                      <option value="">全部环境</option>
                      {envs.map((env) => <option key={env} value={env}>{env}</option>)}
                    </select>
                    <input value={fSearch} onChange={(event) => setFSearch(event.target.value)} placeholder="搜索标题/编号/原始行" aria-label="搜索来源工单" style={{ minWidth: 220 }} />
                    <span className="usp-release-hint">命中 {filteredSources.length} / {detail.sources.length}</span>
                  </div>
                  <div className="usp-release-table-wrap">
                    <table className="usp-release-table">
                      <thead><tr>
                        <th>平台</th><th>模块</th><th>数据库</th><th>部署环境</th><th>章节</th><th>类型</th><th>单号</th>
                        <th>修复版本</th><th>引入版本</th><th>发现版本</th><th>影响版本</th>
                        <th>标题</th><th>原状态</th><th>严重程度</th><th>原始行</th>{detail.can_edit && <th>操作</th>}
                      </tr></thead>
                      <tbody>
                        {filteredSources.map((source) => (
                          <tr key={source.id}>
                            <td>{source.platform_name}</td>
                            <td>{source.module || '—'}</td>
                            <td>{source.db_adapter || '—'}</td>
                            <td>{source.deploy_env || '—'}</td>
                            <td>{source.section || '—'}</td>
                            <td>{sourceTypeLabel(source.source_type)}</td>
                            <td>{source.source_id}</td>
                            <td>{source.fixed_version || '—'}</td>
                            <td>{source.introduced_version || '未知'}</td>
                            <td>{source.found_version || '—'}</td>
                            <td>{source.affected_versions || '—'}</td>
                            <td>{source.source_title}</td>
                            <td>{source.source_status || '—'}</td>
                            <td>{source.severity || '—'}</td>
                            <td className="usp-release-raw">{source.raw_line}</td>
                            {detail.can_edit && <td><button className="usp-release-btn" onClick={() => openSourceEdit(source)}>溯源</button></td>}
                          </tr>
                        ))}
                        {!filteredSources.length && <tr><td colSpan={detail.can_edit ? 16 : 15} className="usp-release-empty">没有匹配的来源工单</td></tr>}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

            </>
          )}
        </main>
      </div>

      {editingSource && (
        <div className="usp-release-backdrop" onClick={() => !sourceSaving && setEditingSource(null)}>
          <div className="usp-release-modal" role="dialog" aria-modal="true" aria-label="编辑版本溯源信息" onClick={(event) => event.stopPropagation()}>
            <h3>编辑版本溯源信息</h3>
            <p className="usp-release-hint">{editingSource.source_type === 'bug' ? 'Bug' : '需求'} #{editingSource.source_id} · {editingSource.source_title}</p>
            <div className="usp-release-form-row">
              <label className="usp-release-field">修复版本<input value={sourcePatch.fixed_version || ''} onChange={(event) => setSourcePatch({ ...sourcePatch, fixed_version: event.target.value })} /></label>
              <label className="usp-release-field">引入版本<input value={sourcePatch.introduced_version || ''} onChange={(event) => setSourcePatch({ ...sourcePatch, introduced_version: event.target.value })} placeholder="未知可留空" /></label>
            </div>
            <div className="usp-release-form-row">
              <label className="usp-release-field">发现版本<input value={sourcePatch.found_version || ''} onChange={(event) => setSourcePatch({ ...sourcePatch, found_version: event.target.value })} /></label>
              <label className="usp-release-field">影响版本<input value={sourcePatch.affected_versions || ''} onChange={(event) => setSourcePatch({ ...sourcePatch, affected_versions: event.target.value })} placeholder="多个可用逗号分隔" /></label>
            </div>
            <div className="usp-release-form-row">
              <label className="usp-release-field">证据/说明<input value={sourcePatch.introduced_evidence || ''} onChange={(event) => setSourcePatch({ ...sourcePatch, introduced_evidence: event.target.value })} placeholder="禅道字段 / git blame / 功能历史 / 人工" /></label>
            </div>
            <div className="usp-release-toolbar" style={{ marginTop: 14, justifyContent: 'flex-end' }}>
              <button className="usp-release-btn" disabled={sourceSaving} onClick={() => setEditingSource(null)}>取消</button>
              <button className="usp-release-btn usp-release-btn--primary" disabled={sourceSaving} onClick={saveSourcePatch}>{sourceSaving ? '保存中…' : '保存溯源信息'}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
