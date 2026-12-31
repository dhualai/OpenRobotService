import ReleaseAttribution from './ReleaseAttribution';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { History, PencilLine } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { kbHref, kbImgSrc } from '@/api/kb';
import { useProductApi } from './productApi';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';
import { ReleasePreview, publication, releaseParts, releaseTime, type Edition } from './ReleasePreview';
import UspReleaseEditor from './UspReleaseEditor';
import UspReleaseHistory from './UspReleaseHistory';
import '@/shared/styles/usp-product.css';
import './UspKnowledgeRelease.css';
import './ReleaseDocument.css';

export default function UspKnowledgeRelease({ versionId, knowledgePath, onEdit, onEditingChange, openEditor, onTaskCompleted, children }: {
  versionId?: string; knowledgePath?: string; openEditor?: boolean; onTaskCompleted?: () => void; onEdit?: () => void; onEditingChange?: (editing: boolean) => void; children?: ReactNode;
}) {
  const { product, api: { saveUspKnowledgeRelease, fetchUspKnowledgeRelease, fetchUspKnowledgeReleaseByPath } } = useProductApi();
  const [edition, setEdition] = useState<Edition>('研发版');
  const [showDraft, setShowDraft] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState('');
  const [editing, setEditing] = useState(false);
  const [history, setHistory] = useState(false);
  const publishButton = useRef<HTMLButtonElement>(null);
  const returnToPublish = useRef(false);
  const closeEditor = () => { setEditing(false); onEditingChange?.(false); };
  useEffect(() => {
    if (editing || !returnToPublish.current) return;
    returnToPublish.current = false;
    publishButton.current?.scrollIntoView?.({ block: 'nearest' });
  }, [editing]);
  const load = useCallback(() => knowledgePath
    ? fetchUspKnowledgeReleaseByPath(knowledgePath)
    : versionId ? fetchUspKnowledgeRelease(versionId) : Promise.resolve(null), [versionId, knowledgePath, fetchUspKnowledgeRelease, fetchUspKnowledgeReleaseByPath]);
  const resource = useUspResource(load);
  const document = resource.data;
  const completedId = document?.resolved_release_task_id ?? document?.completed_release_task_id;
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
  const inline = product === 'usp' && !knowledgePath && document?.draft_supported;
  const plan = inline && document?.can_edit && document.revision ? publication(document) : null;
  async function publishSaved() {
    if (!plan || plan.blocked || publishing || publishError || !document?.revision) return;
    if (plan.review && !showDraft) {
      setEdition(plan.review);
      setShowDraft(true);
      return;
    }
    setPublishing(true);
    onEditingChange?.(true);
    try {
      const saved = await saveUspKnowledgeRelease(document.version_id, {
        content: plan.content, tip: plan.tip, customer_content: plan.customer, revision: document.revision,
        publish: true, publish_customer: true,
        ...(document.change_records && { change_records: document.change_records }),
        ...(document.feature_changes && { feature_changes: document.feature_changes }),
      });
      resource.setState({ data: saved, loading: false, error: '' });
      setShowDraft(false);
      if (saved.completed_release_task_id) onTaskCompleted?.();
    } catch (error) {
      setPublishError(error instanceof Error ? error.message : '未能确认发布结果，请刷新核对');
    } finally {
      setPublishing(false);
      onEditingChange?.(false);
    }
  }
  const editor = editing && document && <UspReleaseEditor edition={edition} onEditionChange={setEdition} snapshot={document} knowledgePath={knowledgePath} loadCurrent={refreshCurrent} onClose={() => { setShowDraft(false); closeEditor(); }} onSaved={(saved, draftSaved) => {
    setShowDraft(draftSaved);
    returnToPublish.current = draftSaved;
    if (draftSaved && !releaseParts(saved, edition).changed) {
      const changed = (['研发版', '客户版', '版本 tip'] as const).find(name => releaseParts(saved, name).changed);
      if (changed) setEdition(changed);
    }
    resource.setState({ data: saved, loading: false, error: '' });
    if (saved.completed_release_task_id) onTaskCompleted?.();
    closeEditor();
  }} />;
  const historyPanel = history && document && <UspReleaseHistory key={document.revision || document.version_id} snapshot={document} />;
  const editLabel = document?.release_task_id && !knowledgePath ? '编辑并发布 Release' : '编辑 Release 与 tip';
  const historyLabel = inline ? (history ? '收起历史发布' : '查看历史发布') : (history ? '收起历史' : '查看历史');
  const actions = document && <div className="usp-release-actions">
          {document.can_edit && document.revision && <button className="usp-button release-edit" type="button" disabled={publishing} aria-label={editLabel} onClick={() => { setPublishError(''); onEdit?.(); onEditingChange?.(true); setEditing(true); }}>{inline ? <><PencilLine size={15} />编辑</> : editLabel}</button>}
          {plan && <button ref={publishButton} type="button" className="usp-button release-publish"
            disabled={!!plan.blocked || publishing || !!publishError} onClick={publishSaved}>
            {publishing ? '发布中…' : plan.blocked === '已发布' ? '已发布' : plan.review && !showDraft && !plan.blocked
              ? '预览待发布稿' : document.release_task_id ? '发布两版并完成工单' : '发布两版'}
          </button>}
          {(document.generation_status === 'pending' || document.generation_status === 'running') && <button className="usp-button" type="button" onClick={resource.reload}>AI 草稿生成中，刷新状态</button>}
          {document.generation_status === 'failed' && <span className="usp-hint">自动生成失败，可在编辑器中重新生成 AI 草稿。</span>}
          <button className="usp-button" type="button" aria-label={historyLabel} title={historyLabel} aria-expanded={history} onClick={event => {
            if (!history) event.currentTarget.closest('.release-toolbar')?.scrollIntoView?.({ block: 'start' });
            setHistory(current => !current);
          }}>{inline && <History size={15} />}<span className="release-narrow-label">{historyLabel}</span></button>
        </div>;
  return <div className={inline ? 'usp-release release-document' : 'usp-release'}>
    <UspResourceState {...resource} label="知识库版本说明" />
    {document && <>
      {inline && !editing && document.evolution && <ReleaseAttribution doc={document} refresh={resource.reload}
        onSaved={saved => resource.setState({ data: saved, loading: false, error: '' })} />}
      {completedId && <p className="usp-release-done" role="status">
        版本单 #{completedId} 已处理完成。{plan?.review ? '当前有未发布的修改。' : '研发版和客户版已发布。'}
      </p>}
      {openEditor && !document.can_edit && <p className="usp-hint">当前账号没有 Release 编辑权限，仅可查看已发布内容。</p>}
      {inline && editing ? editor : <>
        {!inline && <p className="usp-release-notice">{document.public_notice || 'Release 将公开，请勿包含敏感信息'}</p>}
        {!inline && <p className="usp-hint">最后编辑：{document.updated_by_name || document.updated_by || '外部修改（人员未知）'}{document.updated_at && <> · <time dateTime={document.updated_at}>{releaseTime(document.updated_at)}</time></>}</p>}
        {document.sync_warning && <p className="usp-error" role="alert">{document.sync_warning}</p>}
        {document.pending_content != null && <details open><summary>已保存待同步内容（请与当前正文比较）</summary><pre className="usp-release-pending">{document.pending_content}</pre></details>}
        {publishError && <div role="alert" className="usp-error">{publishError}
          <button type="button" className="usp-button" onClick={() => { setPublishError(''); resource.reload(); }}>刷新发布状态</button>
        </div>}
        {plan?.blocked === '正文未齐' && <p className="usp-hint">请补齐研发版和客户版正文后再发布。</p>}
        {inline ? <ReleasePreview historyPanel={historyPanel} showDraft={showDraft} setShowDraft={setShowDraft} doc={document} edition={edition} onChange={setEdition} actions={actions} /> : <>
        {actions}
        {document.can_edit && document.draft_content != null && <details open>
          <summary>待发布草稿</summary>
          <div className="usp-markdown usp-release-pending"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['img']}>{document.draft_content}</ReactMarkdown></div>
        </details>}
        <div className="usp-release-grid"><section className="usp-release-box"><h3>Release 说明</h3>
        {document.content?.trim() ? <>
        {document.date && <p className="usp-hint">版本文档日期：{document.date}</p>}
        <div className="usp-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={{
          img: ({ src, alt }) => <img src={kbImgSrc(document.path || '', String(src || ''), document.media_sigs)} alt={alt || ''} loading="lazy" />,
          a: ({ href, children }) => <a href={kbHref(document.path || '', String(href || ''), document.media_sigs)} target="_blank" rel="noopener noreferrer">{children}</a>,
        }}>{document.content}</ReactMarkdown></div>
        </> : <p className="usp-empty">{document.draft_content != null ? '该版本暂无已发布的 Release' : '该版本暂无 Release 说明'}</p>}
        </section><section className="usp-release-box"><h3>版本 tip</h3>{document.tip ? <p className="usp-release-tip">{document.tip}</p> : <p className="usp-empty">该版本暂无 tip</p>}</section></div>
        </>}
        {!inline && historyPanel}
        {!inline && editor}
      </>}
    </>}
  </div>;
}
