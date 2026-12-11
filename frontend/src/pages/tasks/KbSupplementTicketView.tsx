// 知识补充工单 · 精简详情视图（ORS-1159 提单制，P2）
//
// 入口：TaskDetailPage 发现 metadata_info.ticket_kind === 'kb_supplement' 时早退到这里。
// 这类单是「待补充知识点 → 工单」的专属单：只保留
//   标题 / 状态 / 知识补充 #n / 要补充什么 / 答案 / 保存草稿 / 提交审核 / 转派 / 退回
// 提交审核后工单转给提单人（知识库管理员）：审核人在这里直接看到提交的答案，
// 并可通过并入库 / 驳回，不用再跳到知识库侧操作（审核接口同一套）。
import { useCallback, useEffect, useRef, useState } from 'react';
import { Navbar, Button, Dialog, Popup, Textarea, Toast, Loading } from 'tdesign-mobile-react';
import ArchiveReportRichEditor, {
  type ArchiveReportRichEditorHandle,
} from '@/shared/components/ArchiveReportRichEditor';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import UserSelect from '@/shared/components/UserSelect';
import DispatchFold from '@/shared/components/DispatchFold';
import type { UserItem } from '@/api/users';
import { formatDateTime } from '@/shared/utils/url';
import { isKbSupplementEditable } from '@/shared/utils/kbSupplement';
import { uploadCommentAttachment } from '@/api/ticket';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import {
  approveSupplement,
  convertSupplementDocument,
  fetchSupplementDetail,
  rejectSupplement,
  returnSupplementTicket,
  saveSupplementDraft,
  submitSupplementReview,
  type SupplementMe,
  type SupplementQuestion,
} from '@/api/kbSupplement';
import { pickSupplementAnswer } from './kbSupplementAnswer';

const CSS = `
.kbt-page { padding: 16px 14px 60px; }
.kbt-card { background: #fff; border-radius: 12px; padding: 14px; margin-bottom: 10px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.kbt-meta { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px; }
.kbt-chip { font-size: 11.5px; border-radius: 6px; padding: 2px 8px; color: #475569; background: #f1f5f9; }
.kbt-chip.tk { background: #e0f2fe; color: #0e7490; }
.kbt-reward { font-size: 12px; border-radius: 6px; padding: 2px 9px; color: #b45309; background: #fffbeb; border: 1px solid #fde68a; font-weight: 700; }
.kbt-tag { font-size: 11.5px; border-radius: 999px; padding: 2px 10px; color: #fff; font-weight: 600; }
.kbt-title { font-size: 17px; font-weight: 700; color: #111827; line-height: 1.55; }
.kbt-sub { font-size: 12px; color: #94a3b8; margin-top: 6px; }
.kbt-h { font-size: 14px; font-weight: 700; color: #111827; margin: 0 0 8px; display: flex; align-items: center; gap: 8px; }
.kbt-h .who { font-size: 12px; font-weight: 400; color: #9ca3af; }
.kbt-body { font-size: 14px; line-height: 1.75; color: #1f2937; white-space: pre-wrap; overflow-wrap: break-word; }
.kbt-preview { border: 1px solid #eef2f7; background: #fff; border-radius: 10px; padding: 12px 12px 2px; font-size: 14px; line-height: 1.75; overflow-wrap: break-word; }
.kbt-preview img { max-width: 100%; height: auto; border-radius: 8px; }
.kbt-reject { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; border-radius: 10px; padding: 10px 12px; font-size: 13px; line-height: 1.7; margin-bottom: 10px; white-space: pre-wrap; }
.kbt-note { background: #f0f9ff; border: 1px solid #bae6fd; color: #0e7490; border-radius: 10px; padding: 10px 12px; font-size: 13px; line-height: 1.7; margin-bottom: 10px; }
.kbt-note.ok { background: #f0fdf4; border-color: #bbf7d0; color: #15803d; }
.kbt-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 12px; }
.kbt-empty { text-align: center; color: #9ca3af; font-size: 14px; padding: 40px 0; }
.kbt-pop { padding: 18px 16px 28px; }
.kbt-pop h4 { margin: 0 0 12px; font-size: 15px; }
`;

const Q_STATUS_LABEL: Record<string, string> = {
  open: '待补充',
  ticketed: '待填写',
  drafting: '补充中',
  merged: '已汇总',
  reviewing: '待审核',
  approved: '已入库',
  rejected: '已驳回',
};
const Q_STATUS_TONE: Record<string, string> = {
  open: '#64748b',
  ticketed: '#0e7490',
  drafting: '#2563eb',
  merged: '#7c3aed',
  reviewing: '#d97706',
  approved: '#16a34a',
  rejected: '#dc2626',
};

/** 建单时的描述首行是「【知识补充】标题」，标题已经在上面展示，这里剥掉避免重复 */
const DESC_TITLE_LINE = /^【知识补充】[^\n]*\n+/;

export interface KbSupplementTicketLike {
  id: string;
  title: string;
  description: string;
  status: string;
  assigned_to_name?: string;
  deadline_at?: string | null;
  // 派单原因 / 转派原因（与常规工单同一数据源，后端已按角色过滤）
  redispatch?: {
    reassign_reason?: string | null;
    result?: { reasoning?: string | null } | null;
  } | null;
  metadata_info?: Record<string, unknown>;
}

interface Props {
  ticket: KbSupplementTicketLike;
  onBack: () => void;
  /** 重新拉工单详情（转派后处理人变化） */
  onRefresh: () => void;
}

export default function KbSupplementTicketView({ ticket, onBack, onRefresh }: Props) {
  const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
  const meta = ticket.metadata_info || {};
  const qid = typeof meta.supplement_question_id === 'string' ? meta.supplement_question_id : '';
  const kbNo = typeof meta.kb_no === 'number' ? meta.kb_no : null;

  const [q, setQ] = useState<SupplementQuestion | null>(null);
  const [me, setMe] = useState<SupplementMe | null>(null);
  const [content, setContent] = useState('');
  // 审核人看到的答案是谁写的（AI 汇总稿则显示「AI 汇总」）
  const [answerAuthor, setAnswerAuthor] = useState('');
  const [draftCount, setDraftCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  // 上传文档 → AI 转换成 Markdown（docx/pdf/txt/md）
  const [converting, setConverting] = useState(false);
  // 编辑 / 预览切换：预览用与知识库浏览页同源的 MarkdownRenderer，提前看最终展示效果
  const [previewMode, setPreviewMode] = useState(false);
  const [loadErr, setLoadErr] = useState('');
  const loadedOnce = useRef(false);
  const editorRef = useRef<ArchiveReportRichEditorHandle | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const docInputRef = useRef<HTMLInputElement | null>(null);

  const [showReassign, setShowReassign] = useState(false);
  const [reassignUser, setReassignUser] = useState<UserItem | null>(null);
  const [reassignReason, setReassignReason] = useState('');
  // 转派类型与常规工单保持一致：派错了（进入派单学习）/ 阶段转派 / 其它
  const [reassignKind, setReassignKind] = useState<'misassign' | 'stage' | 'other' | ''>('');
  const [showReturn, setShowReturn] = useState(false);
  const [returnReason, setReturnReason] = useState('');
  const [showReject, setShowReject] = useState(false);
  const [rejectReason, setRejectReason] = useState('');

  const load = useCallback(async () => {
    if (!qid) {
      setLoading(false);
      setLoadErr('这张工单没有关联知识点（metadata 缺失）');
      return;
    }
    const r = await fetchSupplementDetail(qid);
    setLoading(false);
    if (!r) {
      setLoadErr('知识点加载失败');
      return;
    }
    setLoadErr('');
    setQ(r.data);
    setMe(r.me);
    const view = pickSupplementAnswer({
      drafts: r.drafts,
      status: r.data.status,
      canWrite: r.me.can_write,
      closed: ['closed', 'canceled', 'cancelled'].includes((ticket.status || '').toLowerCase()),
      meUserId: r.me.user_id,
    });
    setAnswerAuthor(view.authorName);
    setDraftCount(r.drafts.length);
    if (!loadedOnce.current) {
      // 可编辑时只填自己的草稿；审核人/只读查看者填「将被审核的那一份」
      setContent(view.content);
      loadedOnce.current = true;
    }
  }, [qid, ticket.status]);

  useEffect(() => { void load(); }, [load]);

  const closed = ['closed', 'canceled', 'cancelled'].includes((ticket.status || '').toLowerCase());
  // 与后端 save_draft 口径对齐：只有「已入库 / 审核中」冻结；
  // 草稿保存后问题状态会从 ticketed 变 drafting，刷新/关机重开后必须仍可写。
  const editable = isKbSupplementEditable(q?.status, me?.can_write, closed);

  const saveDraft = async (): Promise<boolean> => {
    if (!qid) return false;
    try {
      await saveSupplementDraft(qid, content);
      return true;
    } catch (e) {
      Toast({ message: `保存失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
      return false;
    }
  };

  const handleSave = async () => {
    if (busy) return;
    setBusy(true);
    const ok = await saveDraft();
    setBusy(false);
    if (ok) Toast({ message: '草稿已保存', theme: 'success' });
  };

  const handleSubmit = async () => {
    if (busy) return;
    if (!content.trim()) {
      Toast({ message: '答案还是空的', theme: 'warning' });
      return;
    }
    setBusy(true);
    const ok = await saveDraft();
    if (ok) {
      try {
        await submitSupplementReview(qid);
        Toast({ message: '已提交审核', theme: 'success' });
        await load();
        onRefresh();
      } catch (e) {
        Toast({ message: `提交失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
      }
    }
    setBusy(false);
  };

  const handleUploadImages = async (files: File[]) => {
    if (!files.length || uploading) return;
    setUploading(true);
    try {
      const inserts: { path: string; name: string }[] = [];
      for (const f of files) {
        const objectPath = await uploadCommentAttachment(f, `kb-supplement-${Date.now()}`);
        inserts.push({ path: objectPath, name: f.name });
      }
      if (editorRef.current) {
        editorRef.current.insertImages(inserts);
      } else {
        // 编辑器还没挂载（极少见）：降级成 markdown 追加到末尾
        const md = inserts
          .map(({ path, name }) => `![${name}](/api/tasks/attachments/download?path=${encodeURIComponent(path)})`)
          .join('\n');
        setContent((prev) => `${prev || ''}${prev?.trim() ? '\n' : ''}${md}\n`);
      }
    } catch (e) {
      Toast({ message: `图片上传失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setUploading(false);
    }
  };

  // 上传文档（docx/pdf/txt/md）：AI 转成 Markdown 插入答案，原件留底为附件链接。
  // 转换接口：POST /api/ai/kb/convert-document（登录即可用；docx 走 pandoc，内嵌图片落桶）。
  const handleUploadDoc = async (file: File | null) => {
    if (!file || converting) return;
    const MAX_BYTES = 30 * 1024 * 1024;
    if (file.size > MAX_BYTES) {
      Toast({ message: '文档不能超过 30MB', theme: 'warning' });
      return;
    }
    setConverting(true);
    try {
      const doc = await convertSupplementDocument(file);
      if (!doc?.markdown) throw new Error('转换结果为空');
      const enc = encodeURIComponent(doc.object_path)
        .replace(/\(/g, '%28').replace(/\)/g, '%29');
      const origLink = doc.object_path
        ? `\n\n原件：[${file.name}](/api/tasks/attachments/download?path=${enc})\n`
        : '\n';
      const text = `## 文档：${file.name}\n\n${doc.markdown}${origLink}`;
      if (editorRef.current) {
        editorRef.current.insertMarkdown(text);
      } else {
        setContent((prev) => `${prev || ''}${prev?.trim() ? '\n\n' : ''}${text}`);
      }
      const bits = [`已插入「${file.name}」`];
      if (doc.images > 0) bits.push(`含 ${doc.images} 张图片`);
      if (doc.truncated) bits.push('内容较长，已截断');
      Toast({ message: bits.join('，'), theme: 'success' });
      if (!doc.object_path) {
        Toast({ message: '原件留底失败，正文已插入（建议另存原件）', theme: 'warning' });
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '';
      Toast({ message: `文档转换失败：${msg || '请换一个文件重试'}`, theme: 'error' });
    } finally {
      setConverting(false);
    }
  };

  const resetReassign = () => {
    setShowReassign(false);
    setReassignUser(null);
    setReassignReason('');
    setReassignKind('');
  };

  // 与常规工单（TicketDetailPage）完全一致的转派链路：
  // 处理人 + 转派类型（必选）+ 选填原因；填写原因时同步留一条公开评论。
  const handleReassign = async () => {
    if (!reassignUser) {
      Toast({ message: '请选择处理人', theme: 'warning' });
      return;
    }
    if (!reassignKind) {
      Toast({ message: '请选择转派类型', theme: 'warning' });
      return;
    }
    const target = reassignUser.name || reassignUser.username;
    const remark = reassignReason.trim();
    setBusy(true);
    try {
      await request(`/${ticket.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          assigned_to: reassignUser.id || reassignUser.username,
          operation_type: 'reassign',
          reassign_kind: reassignKind,
          reassign_reason: remark || undefined,
        }),
      });
      if (remark) {
        try {
          await request(`/${ticket.id}/comments`, {
            method: 'POST',
            body: JSON.stringify({ content: `重新指派原因：${remark}`, is_public: true }),
          });
        } catch { /* 评论写入失败不阻断主流程 */ }
      }
      Toast({ message: `已重新指派给 ${target}`, theme: 'success' });
      resetReassign();
      onRefresh();
      await load();
    } catch (e) {
      Toast({ message: `重新指派失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setBusy(false);
    }
  };

  const handleReturn = async () => {
    if (!returnReason.trim()) {
      Toast({ message: '退回原因必填', theme: 'warning' });
      return;
    }
    setBusy(true);
    try {
      await returnSupplementTicket(qid, returnReason.trim());
      Toast({ message: '已退回知识库管理员', theme: 'success' });
      setShowReturn(false);
      setReturnReason('');
      onRefresh();
      await load();
    } catch (e) {
      Toast({ message: `退回失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setBusy(false);
    }
  };

  // 审核人：通过 → 写 kb/team/kb_supplement 并立即增量入库，工单自动关闭（与知识库侧同一接口）
  const doApprove = async () => {
    if (busy || !qid) return;
    setBusy(true);
    try {
      const r = await approveSupplement(qid);
      Toast({
        message: r.ingested === false
          ? '已通过并写入知识库；增量索引失败，下次入库生效'
          : '已通过并入库',
        theme: r.ingested === false ? 'warning' : 'success',
      });
      await load();
      onRefresh();
    } catch (e) {
      Toast({ message: `审核失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = () => {
    if (busy) return;
    Dialog.confirm?.({
      title: '通过并入库',
      content: '通过后会立即写入知识库并自动关闭本工单，确认通过？',
      onConfirm: doApprove,
    });
  };

  const handleReject = async () => {
    if (busy || !qid) return;
    if (!rejectReason.trim()) {
      Toast({ message: '请填写驳回理由', theme: 'warning' });
      return;
    }
    setBusy(true);
    try {
      await rejectSupplement(qid, rejectReason.trim());
      Toast({ message: '已驳回，工单已退回接单人', theme: 'success' });
      setShowReject(false);
      setRejectReason('');
      await load();
      onRefresh();
    } catch (e) {
      Toast({ message: `驳回失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setBusy(false);
    }
  };
  const descBody = (ticket.description || '').replace(DESC_TITLE_LINE, '').trim();
  const st = q?.status || '';
  // 审核人视角：提交审核后工单转给提单人，答案在这里直接可审（不必跳知识库）
  const reviewMode = !!me?.can_review && st === 'reviewing' && !closed;
  // 自动派单还没派到人：状态显示「待派单」，别显示「待填写」（此时没人能填）
  const waitingDispatch =
    st === 'ticketed' && !ticket.assigned_to_name && !q?.assignee_name;
  const statusLabel = waitingDispatch
    ? '待派单'
    : Q_STATUS_LABEL[st] || (closed ? '已关闭' : '处理中');
  const statusTone = Q_STATUS_TONE[st] || '#64748b';

  return (
    <div className="task-detail-page kbt-page">
      <style>{CSS}</style>
      <Navbar title="工单详情" fixed leftArrow onLeftClick={onBack} />
      <div className="page-container" style={{ paddingTop: 56 }}>
        {/* 头部：标题 + 状态 + 专属号 */}
        <div className="kbt-card">
          <div className="kbt-meta">
            <span className="kbt-tag" style={{ background: statusTone }}>{statusLabel}</span>
            {kbNo != null && <span className="kbt-chip tk">知识补充 #{kbNo}</span>}
            {!!q?.reward_cents && q.reward_cents > 0 && (
              <span className="kbt-reward">完成后奖励 ¥{(q.reward_cents / 100).toFixed(2)}</span>
            )}
            {(ticket.deadline_at || q?.ticket_deadline_at) && (
              <span className="kbt-chip">
                截止 {formatDateTime(String(ticket.deadline_at || q?.ticket_deadline_at))}
              </span>
            )}
            {(q?.assignee_name || ticket.assigned_to_name) ? (
              <span className="kbt-chip">接单人 {q?.assignee_name || ticket.assigned_to_name}</span>
            ) : (
              !closed && <span className="kbt-chip">自动派单中</span>
            )}
          </div>
          <div className="kbt-title">{ticket.title}</div>
          {q && <div className="kbt-sub">累计出现 {q.hit_count} 次 · 类型 {q.qtype}</div>}
        </div>

        {/* 要补充什么 */}
        <div className="kbt-card">
          <h4 className="kbt-h">要补充什么</h4>
          <div className="kbt-body">{descBody || '（无描述，按标题补充通用答案）'}</div>
        </div>

        {/* 派单说明（与常规工单同源）：为什么派给我 / 最近一次转派原因。
            数据取 ticket.redispatch，后端已按「接单人 / 提单人 / 管理员」过滤。 */}
        {(() => {
          const dispatchReason = (ticket.redispatch?.result?.reasoning || '').trim();
          const reassignReason = (ticket.redispatch?.reassign_reason || '').trim();
          if (!dispatchReason && !reassignReason) return null;
          return (
            <div className="kbt-card">
              <h4 className="kbt-h">派单说明</h4>
              {dispatchReason && (
                <DispatchFold label="派单原因" text={dispatchReason} variant="reason" />
              )}
              {reassignReason && (
                <DispatchFold label="转派原因" text={reassignReason} variant="reason" />
              )}
            </div>
          );
        })()}

        {/* 驳回原因：贴在答案区上方 */}
        {st === 'rejected' && !!q?.review_comment && (
          <div className="kbt-reject">审核驳回：{q.review_comment}</div>
        )}

        {/* 答案：可编辑时是接单人的编辑器；审核人/只读查看者展示待审核的那一份 */}
        <div className="kbt-card">
          <h4 className="kbt-h">
            {editable ? '你的答案' : '补充的答案'}
            {!editable && (
              <span className="who">
                {reviewMode && answerAuthor
                  ? `提交人 ${answerAuthor}${draftCount > 1 ? ` · 共 ${draftCount} 份草稿，展示待入库版本` : ''}`
                  : st === 'reviewing' ? '已提交，只读' : '只读'}
              </span>
            )}
          </h4>
          {!loading && !loadErr && (
            <div className="kbt-bar" style={{ marginTop: 0, marginBottom: 8 }}>
              {editable && (
                <>
                  <button
                    type="button"
                    onClick={() => imageInputRef.current?.click()}
                    disabled={uploading || converting}
                    style={{ border: '1px solid #e5e7eb', background: '#fff', borderRadius: 8, padding: '5px 12px', fontSize: 13, color: '#374151', cursor: 'pointer' }}
                  >
                    {uploading ? '上传中…' : '＋ 插入图片'}
                  </button>
                  <button
                    type="button"
                    onClick={() => docInputRef.current?.click()}
                    disabled={uploading || converting}
                    style={{ border: '1px solid #e5e7eb', background: '#fff', borderRadius: 8, padding: '5px 12px', fontSize: 13, color: '#374151', cursor: 'pointer' }}
                  >
                    {converting ? '转换中…' : '＋ 上传文档'}
                  </button>
                  <span style={{ fontSize: 12, color: '#94a3b8' }}>
                    文档支持 docx / pdf / txt / md（≤30MB），转换后插入正文，原件留底
                  </span>
                </>
              )}
              <button
                type="button"
                onClick={() => setPreviewMode((v) => !v)}
                disabled={!content.trim()}
                style={{
                  marginLeft: 'auto',
                  border: '1px solid #bfdbfe', background: previewMode ? '#2563eb' : '#eff6ff',
                  color: previewMode ? '#fff' : '#1d4ed8', borderRadius: 8,
                  padding: '5px 12px', fontSize: 13, cursor: 'pointer',
                }}
              >
                {previewMode ? '← 返回编辑' : '预览效果'}
              </button>
              <input
                ref={imageInputRef}
                type="file"
                accept="image/*"
                multiple
                style={{ display: 'none' }}
                onChange={(e) => {
                  const files = Array.from(e.target.files || []);
                  e.target.value = '';
                  void handleUploadImages(files);
                }}
              />
              <input
                ref={docInputRef}
                type="file"
                accept=".docx,.pdf,.txt,.md,.markdown"
                style={{ display: 'none' }}
                onChange={(e) => {
                  const file = (e.target.files || [])[0] || null;
                  e.target.value = '';
                  void handleUploadDoc(file);
                }}
              />
            </div>
          )}
          {loading ? (
            <Loading text="加载中…" />
          ) : loadErr ? (
            <div className="kbt-empty">{loadErr}</div>
          ) : (
            <>
              {/* 编辑器保持挂载（预览时隐藏），切回编辑不丢光标与撤销栈 */}
              <div style={{ display: previewMode ? 'none' : undefined }}>
                <ArchiveReportRichEditor
                  ref={editorRef}
                  value={content}
                  onChange={setContent}
                  readOnly={!editable}
                  onUploadImages={editable ? handleUploadImages : undefined}
                />
              </div>
              {previewMode && (
                <div className="kbt-preview">
                  {content.trim()
                    ? <MarkdownRenderer content={content} />
                    : <div className="kbt-empty">还没有内容</div>}
                </div>
              )}
            </>
          )}

          {reviewMode && (
            <>
              <div className="kbt-bar">
                <Button size="small" theme="primary" onClick={handleApprove} loading={busy}>
                  通过并入库
                </Button>
                <Button size="small" theme="danger" onClick={() => setShowReject(true)} disabled={busy}>
                  驳回
                </Button>
              </div>
              {!content.trim() && (
                <div className="kbt-note" style={{ marginTop: 10, marginBottom: 0 }}>
                  没有读到提交的答案：建议先驳回让接单人重新提交，别直接通过。
                </div>
              )}
            </>
          )}

          {editable && (
            <>
              <div className="kbt-bar">
                <Button size="small" theme="default" onClick={handleSave} loading={busy} disabled={!content.trim()}>
                  保存草稿
                </Button>
                <Button size="small" theme="primary" onClick={handleSubmit} loading={busy}>
                  提交审核
                </Button>
                {uploading && <span style={{ fontSize: 12, color: '#94a3b8' }}>图片上传中…</span>}
              </div>
              <div className="kbt-bar">
                <button
                  type="button"
                  onClick={() => setShowReassign(true)}
                  style={{ border: '1px solid #e5e7eb', background: '#fff', borderRadius: 8, padding: '6px 12px', fontSize: 13, color: '#374151', cursor: 'pointer' }}
                >
                  转派
                </button>
                <button
                  type="button"
                  onClick={() => setShowReturn(true)}
                  style={{ border: '1px solid #fecaca', background: '#fff', borderRadius: 8, padding: '6px 12px', fontSize: 13, color: '#b91c1c', cursor: 'pointer' }}
                >
                  退回
                </button>
              </div>
            </>
          )}

          {st === 'ticketed' && !ticket.assigned_to_name && !q?.assignee_name && (
            <div className="kbt-note" style={{ marginTop: 12, marginBottom: 0 }}>
              已提交自动派单，系统派到接单人后由其填写答案。
            </div>
          )}
          {st === 'reviewing' && (
            <div className="kbt-note" style={{ marginTop: 12, marginBottom: 0 }}>
              {reviewMode
                ? '通过后会立即写入知识库并自动关闭本工单；驳回会退回接单人修改后重新提交。'
                : '已提交审核，等待审核人处理；审核通过后自动关单，审核期间不能修改、转派或退回。'}
            </div>
          )}
          {st === 'approved' && (
            <div className="kbt-note ok" style={{ marginTop: 12, marginBottom: 0 }}>
              审核通过，已写入知识库；本工单已自动关闭。
            </div>
          )}
          {closed && st !== 'approved' && (
            <div className="kbt-note" style={{ marginTop: 12, marginBottom: 0 }}>
              工单已关闭。
            </div>
          )}
        </div>
      </div>

      {/* 重新指派（与常规工单同一条链路：处理人 + 转派类型 + 选填原因） */}
      <Popup visible={showReassign} onClose={resetReassign} placement="bottom" showOverlay destroyOnClose>
        <div className="kbt-pop">
          <h4>重新指派</h4>
          <p style={{ color: '#6b7280', fontSize: 13, margin: '0 0 12px' }}>选择新的处理人</p>
          <UserSelect
            value={reassignUser?.id ?? null}
            onChange={setReassignUser}
            placeholder="请选择处理人"
            title="选择处理人"
          />
          <div style={{ margin: '12px 0 8px', fontSize: 14 }}>
            转派类型<span style={{ color: '#dc2626' }}> *</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 12 }}>
            {([
              { id: 'misassign' as const, label: '派错了', hint: '不该派给当前处理人，同类单会学习' },
              { id: 'stage' as const, label: '阶段转派', hint: '做到这个阶段该换人，不进入学习' },
              { id: 'other' as const, label: '其它', hint: '太忙、请假等，不进入学习' },
            ]).map((opt) => {
              const on = reassignKind === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setReassignKind(opt.id)}
                  style={{
                    textAlign: 'left',
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: on ? '1px solid #2563eb' : '1px solid #e5e7eb',
                    background: on ? '#eff6ff' : '#fff',
                    cursor: 'pointer',
                  }}
                >
                  <div style={{ fontSize: 14, fontWeight: 600, color: '#111827' }}>{opt.label}</div>
                  <div style={{ fontSize: 12, color: '#6b7280', marginTop: 2 }}>{opt.hint}</div>
                </button>
              );
            })}
          </div>
          <div style={{ margin: '0 0 6px', fontSize: 14 }}>变更原因</div>
          <Textarea
            value={reassignReason}
            onChange={(v) => setReassignReason(String(v))}
            placeholder="选填，补充说明（派错了时写上更有助于下次派准）"
            autosize={{ minRows: 3, maxRows: 6 }}
            maxlength={500}
          />
          <div className="kbt-bar">
            <Button size="small" theme="default" onClick={resetReassign}>取消</Button>
            <Button
              size="small"
              theme="primary"
              onClick={handleReassign}
              loading={busy}
              disabled={!reassignUser || !reassignKind}
            >
              确认指派
            </Button>
          </div>
        </div>
      </Popup>

      {/* 退回 */}
      <Popup visible={showReturn} onClose={() => setShowReturn(false)} placement="bottom" showOverlay destroyOnClose>
        <div className="kbt-pop">
          <h4>退回给知识库管理员</h4>
          <div style={{ fontSize: 12.5, color: '#94a3b8', marginBottom: 10, lineHeight: 1.6 }}>
            退回后本工单关闭，知识点回到「待补充」由管理员重新安排。
          </div>
          <Textarea
            value={returnReason}
            onChange={(v) => setReturnReason(String(v))}
            placeholder="说明退回原因（必填）"
            autosize={{ minRows: 3, maxRows: 6 }}
            maxlength={300}
          />
          <div className="kbt-bar">
            <Button size="small" theme="default" onClick={() => setShowReturn(false)}>取消</Button>
            <Button size="small" theme="danger" onClick={handleReturn} loading={busy}>确认退回</Button>
          </div>
        </div>
      </Popup>

      {/* 审核驳回（审核人）：退回接单人修改后重新提交 */}
      <Popup visible={showReject} onClose={() => setShowReject(false)} placement="bottom" showOverlay destroyOnClose>
        <div className="kbt-pop">
          <h4>驳回答案</h4>
          <div style={{ fontSize: 12.5, color: '#94a3b8', marginBottom: 10, lineHeight: 1.6 }}>
            驳回后工单退回接单人，理由会显示在他的工单页里；修改后可重新提交审核。
          </div>
          <Textarea
            value={rejectReason}
            onChange={(v) => setRejectReason(String(v))}
            placeholder="驳回理由（必填）"
            autosize={{ minRows: 3, maxRows: 6 }}
            maxlength={500}
          />
          <div className="kbt-bar">
            <Button size="small" theme="default" onClick={() => setShowReject(false)}>取消</Button>
            <Button
              size="small"
              theme="danger"
              onClick={handleReject}
              loading={busy}
              disabled={!rejectReason.trim()}
            >
              确认驳回
            </Button>
          </div>
        </div>
      </Popup>
    </div>
  );
}
