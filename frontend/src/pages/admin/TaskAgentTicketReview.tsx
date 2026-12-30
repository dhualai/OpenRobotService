import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Loading } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import AttachmentViewer, { type AttachmentViewItem } from '@/shared/components/AttachmentViewer';
import { attachmentPreviewKind, commentFileProxyUrl } from '@/shared/utils/attachmentPreview';
import { TICKET_STATUS_MAP } from '@/shared/constants/dashboard';

export type Outcome = 'resolved' | 'root_cause' | 'advanced' | 'no_progress' | 'misleading' | 'undetermined' | 'out_of_scope';

export interface AuditTicket {
  task_id: string;
  comment_id: string;
  reply_count: number;
  outcome: Outcome | null;
  evidence: string;
  evidence_comment_id: string | null;
}

type CommentAttachment = string | { path?: string; object_path?: string; filename?: string; size?: number };

type Discussion = {
  id: string;
  content: string;
  author: string;
  is_teacher: boolean;
  trigger?: string | null;
  created_at: string;
  reply_to: string | null;
  attachments?: CommentAttachment[];
};

type TicketContext = {
  title: string;
  description: string;
  status: string;
  attachments?: CommentAttachment[];
  resolution_summary?: string;
  comments: Discussion[];
};

type AiSuggestion = {
  comment_id: string;
  outcome: Outcome;
  verdict: string;
  reason: string;
  evidence_comment_id: string | null;
  confidence: number;
  model?: string;
};

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '排查分析');
const base = '/dispatch-dev/task-agent/evaluation';
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'short',
});
const statusLabels: Record<string, string> = { archiving: '归档中', archived: '已归档' };

function normalizeAttachmentPath(rawPath: string): string {
  if (!/^https?:\/\//i.test(rawPath)) return rawPath.replace(/^\/+/, '');
  try {
    const url = new URL(rawPath);
    return decodeURIComponent(url.pathname).replace(/^\/+/, '');
  } catch {
    return rawPath;
  }
}

function parseCommentAttachment(attachment: CommentAttachment) {
  const rawPath = typeof attachment === 'string'
    ? attachment
    : (attachment.object_path || attachment.path || '');
  const objectPath = normalizeAttachmentPath(rawPath);
  const fallbackName = objectPath.split('/').pop() || objectPath;
  const filename = typeof attachment === 'string'
    ? fallbackName
    : (attachment.filename || fallbackName || '文件');
  return { objectPath, filename, size: typeof attachment === 'object' ? attachment.size : undefined };
}

function AttachmentGrid({ attachments, onOpen }: {
  attachments?: CommentAttachment[];
  onOpen: (item: AttachmentViewItem) => void;
}) {
  if (!attachments?.length) return null;
  return (
    <div className="detail-chat-attachments">
      {attachments.map((attachment, index) => {
        const { objectPath, filename, size } = parseCommentAttachment(attachment);
        if (!objectPath) return null;
        const url = commentFileProxyUrl(API_CONFIG.TASKS.BASE_URL, objectPath);
        const kind = attachmentPreviewKind(filename, url);
        const openViewer = () => onOpen({
          filename,
          size,
          previewUrl: url,
          downloadUrl: url,
          previewKind: kind,
        });
        if (kind === 'image') {
          return (
            <img
              key={`${objectPath}-${index}`}
              src={url}
              alt={filename}
              title={filename}
              className="detail-chat-attachment-img"
              loading="lazy"
              decoding="async"
              onClick={openViewer}
            />
          );
        }
        return (
          <button
            key={`${objectPath}-${index}`}
            type="button"
            className="detail-chat-attachment-file"
            onClick={openViewer}
          >
            📎 {filename}
          </button>
        );
      })}
    </div>
  );
}

export default function TaskAgentTicketReview({ ticket, labels, onSaved, onSavingChange }: {
  ticket: AuditTicket;
  labels: Record<Outcome, string>;
  onSaved: (outcome: Outcome) => void;
  onSavingChange: (saving: boolean) => void;
}) {
  const [context, setContext] = useState<TicketContext | null>(null);
  const [contextError, setContextError] = useState('');
  const [retry, setRetry] = useState(0);
  const [outcome, setOutcome] = useState<Outcome | ''>(ticket.outcome ?? '');
  const [note, setNote] = useState(ticket.evidence);
  const [evidenceId, setEvidenceId] = useState(ticket.evidence_comment_id);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [viewer, setViewer] = useState<AttachmentViewItem | null>(null);
  const [aiSuggestion, setAiSuggestion] = useState<AiSuggestion | null>(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiError, setAiError] = useState('');


  useEffect(() => {
    let active = true;
    setContextError('');
    request<{ data: TicketContext }>(`${base}/tickets/${ticket.task_id}`, { skipCache: true })
      .then(({ data }) => { if (active) setContext(data); })
      .catch((err: unknown) => {
        if (active) setContextError(err instanceof Error ? err.message : '加载工单讨论失败');
      });
    return () => { active = false; };
  }, [ticket.task_id, retry]);

  async function requestAiSuggestion() {
    if (aiLoading || saving) return;
    setAiLoading(true);
    setAiError('');
    try {
      const { data } = await request<{ data: AiSuggestion }>(
        `${base}/${ticket.comment_id}/ai-suggestion`, { method: 'POST', skipCache: true },
      );
      setAiSuggestion(data);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'AI 预判失败');
    } finally {
      setAiLoading(false);
    }
  }

  const aiEvidence = aiSuggestion?.evidence_comment_id
    ? context?.comments.find((comment) => comment.id === aiSuggestion.evidence_comment_id)
    : undefined;

  function applyAiSuggestion() {
    if (!aiSuggestion) return;
    setOutcome(aiSuggestion.outcome);
    setEvidenceId(aiEvidence?.id ?? null);
    if (!note.trim() && aiSuggestion.reason) setNote(aiSuggestion.reason);
  }

  const optionalEvidence = outcome === 'no_progress' || outcome === 'undetermined' || outcome === 'out_of_scope';
  const selectedEvidence = context?.comments.find((comment) => comment.id === evidenceId);
  const needsConfirmation = outcome === 'resolved' && selectedEvidence?.is_teacher;
  const canSave = outcome && (optionalEvidence || note.trim() || (selectedEvidence && !needsConfirmation));
  const status = context && (statusLabels[context.status] || TICKET_STATUS_MAP[context.status]?.label);

  async function save() {
    if (!outcome || !canSave || saving) return;
    setSaving(true);
    onSavingChange(true);
    setSaveError('');
    try {
      await request(`${base}/${ticket.comment_id}`, {
        method: 'PUT',
        body: JSON.stringify({
          outcome,
          expected_outcome: ticket.outcome,
          evidence: note.trim(),
          evidence_comment_id: selectedEvidence?.id ?? null,
        }),
      });
      onSaved(outcome);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
      onSavingChange(false);
    }
  }

  return (
    <div className="task-agent-evaluation__detail">
      <div className="dispatch-dev__head">
        <h3 className="dispatch-dev__title">工单 #{ticket.task_id}{context && ` · ${context.title}`}</h3>
        <Link className="dispatch-dev__ticket-link" target="_blank" rel="noopener noreferrer"
          to={`/tasks/${ticket.task_id}?focus=discussion&commentId=${ticket.comment_id}`}>打开原工单</Link>
      </div>
      <div className="task-agent-evaluation__reader" role="region" aria-label="工单描述与讨论" tabIndex={0}>
        {!context && !contextError && <div className="dispatch-dev__empty"><Loading text="加载工单讨论…" /></div>}
        {contextError && (
          <div role="alert">
            <p className="dispatch-dev__hint dispatch-dev__hint--error">{contextError}</p>
            <button className="dispatch-dev__btn" type="button" onClick={() => setRetry((value) => value + 1)}>重试</button>
          </div>
        )}
        {context && (
          <>
            {status && <p className="dispatch-dev__hint">{status}</p>}
            {context.description && (
              <details open>
                <summary>工单描述</summary>
                <MarkdownRenderer content={context.description} compact breaks />
              </details>
            )}
            {context.attachments && context.attachments.length > 0 && (
              <details open>
                <summary>工单附件 · {context.attachments.length}</summary>
                <AttachmentGrid attachments={context.attachments} onOpen={setViewer} />
              </details>
            )}
            {context.resolution_summary?.trim() && (
              <details open>
                <summary>解决方式</summary>
                <MarkdownRenderer content={context.resolution_summary} compact breaks />
              </details>
            )}
            <strong className="task-agent-evaluation__discussion-title">全部公开讨论 · {context.comments.length} 条</strong>
            <ul className="task-agent-evaluation__list task-agent-evaluation__discussion">
              {context.comments.map((comment) => (
                <li key={comment.id} className={evidenceId === comment.id ? 'is-evidence' : undefined}>
                  <div className="dispatch-dev__head">
                    <span>
                      <strong>{comment.author}</strong> · <time dateTime={comment.created_at}>{dateFormat.format(new Date(comment.created_at))}</time>
                      {comment.is_teacher && comment.trigger === 'mention' && <strong className="task-agent-evaluation__mention">手动 @ 触发</strong>}
                      {comment.id === ticket.comment_id && ' · 审核关联回复'}
                    </span>
                    <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                      aria-pressed={evidenceId === comment.id} disabled={saving}
                      onClick={() => setEvidenceId(evidenceId === comment.id ? null : comment.id)}>
                      {evidenceId === comment.id ? '已选为依据' : '用作依据'}
                    </button>
                  </div>
                  <MarkdownRenderer content={comment.content} compact breaks />
                  <AttachmentGrid attachments={comment.attachments} onOpen={setViewer} />
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      <AttachmentViewer item={viewer} onClose={() => setViewer(null)} />
      <form className="task-agent-evaluation__form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <div className={`task-agent-evaluation__ai-suggestion${
          aiSuggestion && ['resolved', 'root_cause', 'advanced'].includes(aiSuggestion.outcome) ? ' is-advanced' : ''
        }`}>
          <div className="task-agent-evaluation__ai-head">
            <strong>AI 建议</strong>
            {!aiLoading && !aiSuggestion && !aiError && (
              <button type="button" className="dispatch-dev__btn dispatch-dev__btn--ghost"
                disabled={saving || !context} onClick={requestAiSuggestion}>生成审核建议</button>
            )}
            {aiLoading && <span>AI 预判中…</span>}
            {aiSuggestion && (
              <>
                <span className="task-agent-evaluation__ai-verdict">
                  {aiSuggestion.verdict} · {labels[aiSuggestion.outcome]}
                </span>
                {aiSuggestion.confidence > 0 && (
                  <span>置信度 {Math.round(aiSuggestion.confidence * 100)}%</span>
                )}
                <button type="button" className="dispatch-dev__btn dispatch-dev__btn--ghost"
                  disabled={saving} onClick={applyAiSuggestion}>
                  采用 AI 建议
                </button>
              </>
            )}
          </div>
          {aiSuggestion && (
            <>
              {aiSuggestion.reason && <p className="task-agent-evaluation__ai-reason">{aiSuggestion.reason}</p>}
              {aiEvidence && (
                <p className="task-agent-evaluation__ai-evidence">
                  参考评论：{aiEvidence.author}：{aiEvidence.content.slice(0, 80)}
                  {aiEvidence.content.length > 80 ? '…' : ''}
                </p>
              )}
            </>
          )}
          {aiError && (
            <p className="dispatch-dev__hint dispatch-dev__hint--error">
              {aiError}{' '}
              <button type="button" className="task-agent-evaluation__drill-link"
                onClick={requestAiSuggestion}>重试</button>
            </p>
          )}
        </div>
        <fieldset disabled={saving || !context} className="task-agent-evaluation__outcomes">
          <legend>审核结论</legend>
          {Object.entries(labels).map(([key, label]) => (
            <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" key={key}
              aria-pressed={outcome === key} onClick={() => setOutcome(key as Outcome)}>{label}</button>
          ))}
        </fieldset>
        <label>
          {optionalEvidence || (selectedEvidence && !needsConfirmation) ? '补充说明（可选）' : '判定依据'}
          <textarea maxLength={evidenceId ? 970 : 1000} rows={2} value={note} disabled={saving || !context}
            onChange={(event) => setNote(event.target.value)}
            placeholder={outcome === 'resolved' ? '选一条确认解决的讨论，或填写验证结果' : '可选择上方讨论作为依据'} />
        </label>
        {saveError && <p role="alert" className="dispatch-dev__hint dispatch-dev__hint--error">{saveError}</p>}
        <div className="dispatch-dev__review-btns">
          <button className="dispatch-dev__btn" type="submit" disabled={saving || !context || !canSave}>
            {saving ? '保存中…' : '保存并下一单'}
          </button>
        </div>
      </form>
    </div>
  );
}
