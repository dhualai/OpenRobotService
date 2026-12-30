import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { kbHref, kbImgSrc } from '@/api/kb';
import { useProductApi } from './productApi';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';
import UspReleaseEditor from './UspReleaseEditor';
import UspReleaseHistory from './UspReleaseHistory';
import '@/shared/styles/usp-product.css';
import './UspKnowledgeRelease.css';

export default function UspKnowledgeRelease({ versionId, knowledgePath, onEdit, onEditingChange, openEditor, onTaskCompleted, children }: {
  versionId?: string; knowledgePath?: string; openEditor?: boolean; onTaskCompleted?: () => void; onEdit?: () => void; onEditingChange?: (editing: boolean) => void; children?: ReactNode;
}) {
  const { product, api: { fetchUspKnowledgeRelease, fetchUspKnowledgeReleaseByPath } } = useProductApi();
  const [editing, setEditing] = useState(false);
  const [history, setHistory] = useState(false);
  const closeEditor = () => { setEditing(false); onEditingChange?.(false); };
  const load = useCallback(() => knowledgePath
    ? fetchUspKnowledgeReleaseByPath(knowledgePath)
    : versionId ? fetchUspKnowledgeRelease(versionId) : Promise.resolve(null), [versionId, knowledgePath, fetchUspKnowledgeRelease, fetchUspKnowledgeReleaseByPath]);
  const resource = useUspResource(load);
  const document = resource.data;
  const opened = useRef(false);
  useEffect(() => {
    if (!openEditor || opened.current || !document?.can_edit || !document.revision || document.version_id !== versionId) return;
    opened.current = true;
    onEditingChange?.(true);
    setEditing(true);
  }, [openEditor, document, versionId, onEditingChange]);

  const refreshCurrent = async () => {
    const latest = await load();
    if (latest) resource.setState({ data: latest, loading: false, error: '' });
    return latest;
  };
  if (knowledgePath && !document) return <>{children}</>;
  const editor = editing && document && <UspReleaseEditor snapshot={document} knowledgePath={knowledgePath} loadCurrent={refreshCurrent} onClose={closeEditor} onSaved={(saved) => {
    resource.setState({ data: saved, loading: false, error: '' });
    if (saved.completed_release_task_id) onTaskCompleted?.();
    closeEditor();
  }} />;
  return <div className="usp-release">
    <UspResourceState {...resource} label="知识库版本说明" />
    {document && <>
      {document.completed_release_task_id && <p className="usp-release-done" role="status">
        研发版和客户版已发布，版本单 #{document.completed_release_task_id} 已处理完成。
      </p>}
      {openEditor && !document.can_edit && <p className="usp-hint">当前账号没有 Release 编辑权限，仅可查看已发布内容。</p>}
      <p className="usp-release-notice">{document.public_notice || 'Release 将公开，请勿包含敏感信息'}</p>
      <p className="usp-hint">最后编辑：{document.updated_by_name || document.updated_by || '外部修改（人员未知）'}{document.updated_at && <> · <time dateTime={document.updated_at}>{document.updated_at}</time></>}</p>
      {document.sync_warning && <p className="usp-error" role="alert">{document.sync_warning}</p>}
      {document.pending_content != null && <details open><summary>已保存待同步内容（请与当前正文比较）</summary><pre className="usp-release-pending">{document.pending_content}</pre></details>}
      <div className="usp-release-actions">
        {document.can_edit && document.revision && <button className="usp-button" type="button" onClick={() => { onEdit?.(); onEditingChange?.(true); setEditing(true); }}>{document.release_task_id && !knowledgePath ? '编辑并发布 Release' : '编辑 Release 与 tip'}</button>}
        {(document.generation_status === 'pending' || document.generation_status === 'running') && <button className="usp-button" type="button" onClick={resource.reload}>AI 草稿生成中，刷新状态</button>}
        {document.generation_status === 'failed' && <span className="usp-hint">自动生成失败，可在编辑器中重新生成 AI 草稿。</span>}
        <button className="usp-button" type="button" aria-expanded={history} onClick={() => setHistory((current) => !current)}>{history ? '收起历史' : '查看历史'}</button>
      </div>
      <div className="usp-release-comparison">
      {document.can_edit && document.draft_content != null && <details open>
        <summary>{product === 'usp' && !knowledgePath && document.customer_draft_content != null ? '研发版发布说明 · 待审核' : '待发布草稿'}</summary>
        <div className="usp-markdown usp-release-pending"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['img']}>{document.draft_content}</ReactMarkdown></div>
      </details>}
      {product === 'usp' && !knowledgePath && document.can_edit && document.draft_supported && <details open={document.customer_draft_content != null}>
        <summary>客户版发布说明 · {document.customer_draft_content != null ? '待审核' : document.customer_published_at ? '已发布' : '未发布'}</summary>
        {document.customer_draft_content != null && <div className="usp-markdown usp-release-pending">
          <h4>待审核草稿</h4><ReactMarkdown skipHtml disallowedElements={['img', 'a']} unwrapDisallowed>{document.customer_draft_content}</ReactMarkdown>
        </div>}
        {document.customer_content ? <div className="usp-markdown">
          <h4>客户当前可见</h4><ReactMarkdown skipHtml disallowedElements={['img', 'a']} unwrapDisallowed>{document.customer_content}</ReactMarkdown>
        </div> : <p className="usp-hint">暂未向客户发布此版本。</p>}
      </details>}
      </div>
      <div className="usp-release-grid"><section className="usp-release-box"><h3>Release 说明</h3>
      {document.content?.trim() ? <>
      {document.date && <p className="usp-hint">版本文档日期：{document.date}</p>}
      <div className="usp-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={{
        img: ({ src, alt }) => <img src={kbImgSrc(document.path || '', String(src || ''), document.media_sigs)} alt={alt || ''} loading="lazy" />,
        a: ({ href, children }) => <a href={kbHref(document.path || '', String(href || ''), document.media_sigs)} target="_blank" rel="noopener noreferrer">{children}</a>,
      }}>{document.content}</ReactMarkdown></div>
      </> : <p className="usp-empty">{document.draft_content != null ? '该版本暂无已发布的 Release' : '该版本暂无 Release 说明'}</p>}
      </section><section className="usp-release-box"><h3>版本 tip</h3>{document.tip ? <p className="usp-release-tip">{document.tip}</p> : <p className="usp-empty">该版本暂无 tip</p>}</section></div>
      {history && <UspReleaseHistory key={document.revision || document.version_id} snapshot={document} />}
      {editor}
    </>}
  </div>;
}
