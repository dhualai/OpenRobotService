import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Loading } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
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

type Discussion = {
  id: string;
  content: string;
  author: string;
  is_teacher: boolean;
  created_at: string;
  reply_to: string | null;
};

type TicketContext = {
  title: string;
  description: string;
  status: string;
  comments: Discussion[];
};

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '排查分析');
const base = '/dispatch-dev/task-agent/evaluation';
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'short',
});
const statusLabels: Record<string, string> = { archiving: '归档中', archived: '已归档' };

function keyDiscussion(comments: Discussion[], anchor: string, evidenceId: string | null) {
  const visibleIds = new Set([anchor, evidenceId]);
  let previous: Discussion | undefined;
  let teacherSeen = false;
  const followUps: Discussion[] = [];
  for (const comment of comments) {
    if (comment.is_teacher) {
      visibleIds.add(comment.id);
      visibleIds.add(comment.reply_to ?? previous?.id ?? null);
      teacherSeen = true;
    } else {
      previous = comment;
      if (teacherSeen) followUps.push(comment);
    }
  }
  for (const comment of followUps.slice(-3)) visibleIds.add(comment.id);
  return comments.filter((comment) => visibleIds.has(comment.id));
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
  const [showAll, setShowAll] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | ''>(ticket.outcome ?? '');
  const [note, setNote] = useState(ticket.evidence);
  const [evidenceId, setEvidenceId] = useState(ticket.evidence_comment_id);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');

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

  const keyComments = context ? keyDiscussion(context.comments, ticket.comment_id, evidenceId) : [];
  const shown = showAll ? context?.comments ?? [] : keyComments;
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
          <ul className="task-agent-evaluation__list task-agent-evaluation__discussion">
            {shown.map((comment) => (
              <li key={comment.id} className={evidenceId === comment.id ? 'is-evidence' : undefined}>
                <div className="dispatch-dev__head">
                  <span>
                    <strong>{comment.author}</strong> · <time dateTime={comment.created_at}>{dateFormat.format(new Date(comment.created_at))}</time>
                    {comment.id === ticket.comment_id && ' · 审核关联回复'}
                  </span>
                  <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                    aria-pressed={evidenceId === comment.id} disabled={saving}
                    onClick={() => setEvidenceId(evidenceId === comment.id ? null : comment.id)}>
                    {evidenceId === comment.id ? '已选为依据' : '用作依据'}
                  </button>
                </div>
                <MarkdownRenderer content={comment.content} compact breaks />
              </li>
            ))}
          </ul>
          {keyComments.length < context.comments.length && (
            <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" aria-expanded={showAll}
              onClick={() => setShowAll((value) => !value)}>
              {showAll ? '收起其他讨论' : `展开完整讨论（${context.comments.length} 条）`}
            </button>
          )}
        </>
      )}
      <form className="task-agent-evaluation__form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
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
