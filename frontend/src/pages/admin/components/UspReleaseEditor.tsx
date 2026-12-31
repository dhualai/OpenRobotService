import { Bold, Eye, Heading2, List, PencilLine, Quote, Save, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useAuthStore } from '@/stores/auth';
import { EditionSwitch, publication, ReleaseMarkdown, type Edition } from './ReleasePreview';
import './UspReleaseEditor.css';
import type { UspKnowledgeRelease } from '@/api/usp';
import { useProductApi } from './productApi';
import UspReleaseDraftPicker from './UspReleaseDraftPicker';
import UspReleaseFeatureReview from './UspReleaseFeatureReview';

export default function UspReleaseEditor({ edition, onEditionChange, snapshot, knowledgePath, loadCurrent, onSaved, onClose }: {
  edition: Edition; onEditionChange: (edition: Edition) => void;
  snapshot: UspKnowledgeRelease; knowledgePath?: string; loadCurrent: () => Promise<UspKnowledgeRelease | null>;
  onSaved: (snapshot: UspKnowledgeRelease, draftSaved: boolean) => void; onClose: () => void;
}) {
  const { product, api: { saveUspKnowledgeRelease, saveUspKnowledgeReleaseByPath } } = useProductApi();
  const [base, setBase] = useState(snapshot);
  const [content, setContent] = useState(snapshot.draft_content ?? snapshot.pending_content ?? snapshot.content ?? '');
  const dual = product === 'usp' && snapshot.draft_supported && !knowledgePath;
  const [preview, setPreview] = useState(false);
  const source = useRef<HTMLTextAreaElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (dual && panel.current && panel.current.getBoundingClientRect().top > window.innerHeight * .65) {
      panel.current.scrollIntoView?.({ block: 'start' });
    }
  }, [dual]);
  const [customer, setCustomer] = useState(snapshot.customer_draft_content ?? snapshot.customer_content ?? '');
  const [tip, setTip] = useState(snapshot.draft_tip ?? snapshot.tip ?? '');
  const working = { ...base, draft_content: content, draft_tip: tip, customer_draft_content: customer };
  const plan = publication(working);
  const paired = dual && Boolean(base.release_task_id || base.release_requires_both || plan.updating);
  const [reviewItems, setReviewItems] = useState(snapshot.review_items);
  const [records, setRecords] = useState(snapshot.change_records);
  const [featureChanges, setFeatureChanges] = useState(snapshot.feature_changes);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [compared, setCompared] = useState(false);
  const developer = useAuthStore(state => state.hasPermission('frontend:develop'));
  const retryGeneration = base.generation_status === 'failed';
  const [picking, setPicking] = useState(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);

  const save = async (mode: 'draft' | 'both' | 'development' | 'customer' = 'draft') => {
    const publish = mode === 'both' || mode === 'development';
    const publishCustomer = mode === 'both' || mode === 'customer';
    if (!base.revision || !base.can_edit || needsRefresh || picking || busy) return;
    if (paired && mode !== 'draft' && mode !== 'both') return;
    if (mode === 'both' && plan.blocked === '已发布') return;
    if (publish && !content.trim()) return;
    if (publishCustomer && (!dual || !customer.trim())) return;
    setBusy(true);
    setError('');
    try {
      const saved = knowledgePath
        ? await saveUspKnowledgeReleaseByPath(knowledgePath, { content, revision: base.revision })
        : await saveUspKnowledgeRelease(base.version_id, { content, tip, revision: base.revision, ...(publish ? { publish } : {}),
          ...(dual && customer !== (base.customer_draft_content ?? base.customer_content ?? '') ? { customer_content: customer } : {}),
          ...(publishCustomer ? { customer_content: customer, publish_customer: true } : {}),
          ...(dual && records ? { change_records: records } : {}),
          ...(featureChanges ? { feature_changes: featureChanges } : {}) });
      if (active.current) onSaved(saved, !!dual && mode === 'draft');
    } catch (failure) {
      if (!active.current) return;
      const status = failure && typeof failure === 'object' && 'statusCode' in failure ? failure.statusCode : undefined;
      if (status === 409 || status === 503) {
        setNeedsRefresh(true);
        setError(status === 409 ? '保存冲突：Release 已更新，草稿已保留。请载入最新版本比较后再保存。' : '内容可能已保存但同步未完成，草稿已保留，请刷新确认最新版本后再保存。');
      } else setError(failure instanceof Error ? failure.message : '保存失败，草稿已保留，请重试');
    } finally {
      if (active.current) setBusy(false);
    }
  };

  const refresh = async () => {
    setBusy(true);
    try {
      const latest = await loadCurrent();
      if (!active.current) return;
      if (!latest) throw new Error('Release 关联已失效，草稿已保留，请确认后重试');
      setBase(latest);
      setReviewItems(latest.review_items);
      setCompared(true);
      setNeedsRefresh(false);
      setError('');
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : '刷新失败，草稿已保留');
    } finally {
      if (active.current) setBusy(false);
    }
  };

  const formatSelection = (marker: string) => {
    const input = source.current;
    if (!input || input.disabled) return;
    const { value, selectionStart, selectionEnd } = input;
    const bold = marker === '**';
    const start = bold ? selectionStart : value.lastIndexOf('\n', selectionStart - 1) + 1;
    const selected = value.slice(start, selectionEnd);
    const insert = bold ? marker + selected + marker : selected.split('\n').map(line => marker + line).join('\n');
    const next = value.slice(0, start) + insert + value.slice(selectionEnd);
    if (edition === '客户版') {
      setCustomer(next);
    } else {
      setContent(next);
    }
    input.focus();
    requestAnimationFrame(() => {
      if (source.current === input) input.setSelectionRange(selectionStart + marker.length, start + insert.length - (bold ? 2 : 0));
    });
  };

  const previewLabel = preview ? '编辑 Markdown' : '预览修改';
  const actions = (
    <div className={dual ? 'usp-release-actions' : 'usp-editor__actions'}>
        {dual && <button className="usp-button" type="button" aria-label={previewLabel} title={previewLabel} onClick={() => setPreview(!preview)}>
          {preview ? <PencilLine className="release-mobile-icon" size={17} /> : <Eye className="release-mobile-icon" size={17} />}
          <span className="release-action-label">{previewLabel}</span>
        </button>}
        <button className="usp-button" type="button" disabled={busy} onClick={onClose} aria-label="取消" title="取消">
          {dual && <X className="release-mobile-icon" size={17} />}<span className="release-action-label">取消</span>
        </button>
        <button className={dual ? 'usp-button release-save' : 'usp-button usp-button--primary'} type="button" disabled={busy || picking || needsRefresh || !base.can_edit || !base.revision} onClick={() => save()}
          aria-label={dual ? (busy ? '正在处理…' : '保存草稿') : undefined} title={dual ? '保存草稿' : undefined}>
          {dual && <Save className="release-narrow-icon" size={17} />}
          <span className="release-narrow-label">{busy ? '正在处理…' : base.draft_supported ? '保存草稿' : '保存 Release'}</span>
        </button>
        {(paired || (dual && customer.trim())) && <button className="usp-button usp-button--primary release-publish" type="button"
          disabled={busy || picking || needsRefresh || !base.can_edit || !base.revision || !content.trim() || !customer.trim() || plan.blocked === '已发布'}
          onClick={() => save('both')}>{plan.label}</button>}
        {!paired && base.draft_supported && !knowledgePath && <button className="usp-button" type="button" disabled={busy || picking || needsRefresh || !base.can_edit || !base.revision || !content.trim()} onClick={() => save('development')}>{dual && customer.trim() ? '仅发布研发版' : '确认发布'}</button>}
        {!paired && dual && base.content && customer.trim() && <button className="usp-button" type="button"
          title="只更新客户版，研发版如有修改请先保存草稿"
          disabled={busy || picking || needsRefresh || !base.can_edit || !base.revision ||
            content !== (base.draft_content ?? base.content) || tip !== (base.draft_tip ?? base.tip ?? '') ||
            featureChanges !== base.feature_changes}
          onClick={() => save('customer')}>仅发布客户版</button>}
    </div>
  );

  return <div className={dual ? 'release-inline' : 'usp-editor-backdrop release-overlay'}>
    <div ref={panel} className={dual ? 'release-workspace' : 'usp-editor release-dialog'} role={dual ? 'region' : 'dialog'} aria-modal={dual ? undefined : true} aria-label="编辑 Release 与 tip">
      {!dual && <header className="release-dialog__header">
        <h3>编辑 Release</h3><strong>v{base.version_id}</strong>
      </header>}
      <div className="release-dialog__body">
        {dual && <div className="release-toolbar">
          <EditionSwitch doc={working} value={edition} onChange={onEditionChange} />
          {actions}
        </div>}
        {error && <p className="usp-error" role="alert">{error}</p>}
        {needsRefresh && <button className="usp-button" type="button" disabled={busy || picking} onClick={refresh}>载入最新版本进行比较</button>}
        {dual && <div className="release-byline">
          <span>正在编辑 v{base.version_id} · {edition}{preview ? ' · 预览' : ''}</span>
          {!preview && edition !== '版本 tip' && <div className="release-format" role="group" aria-label="Markdown 格式">
            {([
              ['二级标题', '## ', Heading2], ['加粗', '**', Bold], ['无序列表', '- ', List], ['引用', '> ', Quote],
            ] as const).map(([name, marker, Icon]) =>
              <button type="button" key={name} title={name} aria-label={name} disabled={busy || picking}
                onMouseDown={e => e.preventDefault()} onClick={() => formatSelection(marker)}><Icon size={17} /></button>)}
          </div>}
        </div>}
        {!dual && <>
        <p className="usp-release-notice">Release 将公开，请勿包含敏感信息</p>
        <p className="usp-hint">{base.draft_supported ? '草稿仅编辑人员可见。核对内容后，可在版本页发布。' : '只有点击“保存 Release”才会发布。AI 结果只是可修改的草稿。'}</p>
        </>}
        {dual && base.previous_drafts && <details>
          <summary>交付范围已变化，查看上一轮草稿（仅供对照）</summary>
          <h4>上一轮研发版</h4><pre>{base.previous_drafts.content}</pre>
          <h4>上一轮客户版</h4><pre>{base.previous_drafts.customer_content}</pre>
        </details>}
        {base.sync_warning && <p className="usp-error" role="alert">{base.sync_warning}</p>}
        {(compared || base.pending_content != null) && <section className="usp-release-comparison" aria-label="服务器当前内容">
          <div><h4>服务器当前内容</h4><pre>{base.draft_content ?? base.content ?? ''}</pre><h4>服务器当前 tip</h4><pre>{base.draft_tip ?? base.tip ?? ''}</pre>{dual && <><h4>服务器当前客户版</h4><pre>{base.customer_draft_content ?? base.customer_content}</pre></>}</div>
          {base.pending_content != null && <div><h4>已保存待同步内容</h4><pre>{base.pending_content}</pre></div>}
        </section>}
        {dual && preview ? <ReleaseMarkdown doc={base} edition={edition} draft
          text={edition === '研发版' ? content : edition === '客户版' ? customer : tip} /> :
        <div className="release-dialog__fields">
          {(!dual || edition === '研发版') && <label className="usp-release-field">{dual ? '研发版 Release' : 'Release 内容'}<textarea ref={source} aria-label="Release 内容" rows={12} value={content} disabled={busy || picking} onChange={(event) => setContent(event.target.value)} /></label>}
          {dual && edition === '客户版' && <label className="usp-release-field">客户版发布说明
            <textarea ref={source} aria-label="客户版发布说明" value={customer} rows={8} disabled={busy || picking}
              placeholder="按新增功能、功能优化、问题修复分组，说明用户能做什么、哪些问题已解决。"
              onChange={e => setCustomer(e.target.value)} />
          </label>}
          {!knowledgePath && (!dual || edition === '版本 tip') && <label className="usp-release-field release-dialog__tip">版本 tip<textarea aria-label="版本 tip" rows={2} value={tip} disabled={busy || picking} onChange={(event) => setTip(event.target.value)} /></label>}
        </div>}
        {dual && <p className="release-guidance">
          {paired && base.release_task_id && `发布成功后，版本单 #${base.release_task_id} 将自动标记为处理完成。`}
          保存草稿不会改变已发布内容。
        </p>}
        {knowledgePath && <p className="usp-hint">知识库编辑只更新正文，版本 tip 保持不变。</p>}
        {!picking && base.can_edit && (retryGeneration ? (
          <button className="usp-button" type="button" disabled={busy} onClick={() => setPicking(true)}>重新生成 AI 草稿</button>
        ) : developer && (
          <details className="release-dialog__tools">
            <summary>开发工具</summary>
            <button className="usp-button" type="button" disabled={busy} onClick={() => setPicking(true)}>从工单生成 AI 草稿</button>
          </details>
        ))}
        {picking && <UspReleaseDraftPicker versionId={base.version_id} onCancel={() => setPicking(false)} onDraft={(draft) => {
          setReviewItems(draft.review_items);
          if (!draft.content.trim()) {
            setError('未找到可确认的交付内容，已保留原稿，请核对待审来源。');
            setPicking(false);
            return;
          }
          setContent(draft.content);
          if (dual) {
            setRecords(draft.change_records ?? []);
            if (draft.customer_content) setCustomer(draft.customer_content);
            setError(draft.customer_content ? '' : '未生成客户版，原有客户稿已保留，请重新生成或手动填写。');
          }
          if (base.draft_supported && !knowledgePath) setFeatureChanges(draft.feature_changes ?? []);
          setPicking(false);
        }} />}
        {dual && !!reviewItems?.length && <section aria-label="未列入正文的来源">
          <strong>未列入正文，请核对（{reviewItems.length} 项）</strong>
          {reviewItems.map(item => <p key={item.source} className="usp-hint">
            #{item.source} · {item.outcome} · {item.reason}
          </p>)}
        </section>}
        {dual && !!records?.length && <details>
          <summary>查看生成依据（{records.length} 项，编辑正文后保留原始记录）</summary>
          {records.map(r => <div key={r.sources.join(',')} className="usp-hint">
            <strong>{r.platform} · {r.name}</strong>　{r.sources.map(id => '#' + id).join('、')}
            {r.condition && <div>适用条件 · {r.condition}</div>}
            <div>{r.change}</div>
            <div>客户版 · {r.customer || '仅研发版'}</div>
            {!!r.features.length && <div>功能 · {r.features.join('、')}</div>}
            {!!r.steps.length && <div>关联环节 · {r.steps.join('、')}</div>}
            {!!r.evidence_refs?.length && <div>生成时参考的任务与文档 · {r.evidence_refs.join('、')}</div>}
            {!!r.history.length && <div>历史参考（版本/行） · {r.history.join('、')}</div>}
          </div>)}
        </details>}
        {base.draft_supported && !knowledgePath && !!featureChanges?.length && <UspReleaseFeatureReview
          changes={featureChanges} content={content} disabled={busy || picking} onChange={setFeatureChanges} />}
      </div>
      {!dual && <div className="release-dialog__footer">{actions}</div>}
    </div>
  </div>;
}
