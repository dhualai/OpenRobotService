// 问答反馈（1203 v1）—— 后台「知识库 → 问答反馈」列表。
// 服务号「我要摇人」回答后的用户反馈：原因 + 描述 + 关联问题/回答快照。
// 支持一键采纳为「知识补充」待补充知识点（走现有提工单/审核/即时入库链路）。

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  fetchAdminFeedbacks,
  feedbackToSupplement,
  setFeedbackStatus,
  type AdminFeedback,
} from '@/api/feedback';
import { toAppUrl } from '@/shared/utils/markdown';
import { formatDateTime } from '@/shared/utils/url';

const CSS = `
.af-page { padding: 16px 14px 40px; }
.af-head { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.af-head button { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 6px 12px; font-size: 14px; color: #2563eb; cursor: pointer; }
.af-head .t { font-size: 16px; font-weight: 700; color: #111827; }
.af-stat { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.af-stat span { font-size: 12.5px; color: #475569; background: #fff; border: 1px solid #e5e7eb; border-radius: 999px; padding: 4px 10px; cursor: pointer; }
.af-stat span.on { background: #2563eb; border-color: #2563eb; color: #fff; }
.af-card { background: #fff; border-radius: 12px; padding: 14px; margin-bottom: 10px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.af-q { font-size: 15px; font-weight: 600; color: #111827; line-height: 1.5; }
.af-answer { font-size: 12.5px; color: #6b7280; background: #f8fafc; border-radius: 8px; padding: 8px 10px; margin-top: 8px; line-height: 1.6; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.af-content { font-size: 13.5px; color: #1f2937; margin-top: 8px; line-height: 1.7; white-space: pre-wrap; }
.af-context { margin-top: 8px; font-size: 12.5px; }
.af-context summary { cursor: pointer; color: #2563eb; }
.af-context__list { margin-top: 6px; background: #f8fafc; border-radius: 8px; padding: 8px 10px; }
.af-ct { display: flex; gap: 6px; margin-bottom: 6px; line-height: 1.6; }
.af-ct:last-child { margin-bottom: 0; }
.af-ct__role { flex-shrink: 0; color: #64748b; font-weight: 600; }
.af-ct__text { white-space: pre-wrap; overflow-wrap: anywhere; }
.af-ct.is-user .af-ct__text { color: #1f2937; }
.af-ct.is-ai .af-ct__text { color: #475569; }
.af-meta { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; align-items: center; }
.af-chip { font-size: 11.5px; border-radius: 6px; padding: 2px 8px; color: #475569; background: #f1f5f9; }
.af-chip.reason { background: #fef3c7; color: #92400e; }
.af-chip.st { background: #e0f2fe; color: #0e7490; }
.af-imgs { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.af-imgs img { width: 88px; height: 88px; object-fit: cover; border-radius: 8px; border: 1px solid #e5e7eb; cursor: zoom-in; }
.af-acts { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }
.af-act { border: 1px solid #e5e7eb; background: #fff; color: #374151; border-radius: 8px; padding: 6px 12px; font-size: 13px; cursor: pointer; }
.af-act.pri { border-color: #2563eb; background: #2563eb; color: #fff; }
.af-act.warn { border-color: #fca5a5; color: #b91c1c; }
.af-act:disabled { opacity: .5; cursor: not-allowed; }
.af-empty { text-align: center; color: #9ca3af; font-size: 14px; padding: 40px 0; }
.af-msg { position: sticky; bottom: 12px; background: #111827; color: #fff; border-radius: 10px; padding: 10px 14px; font-size: 13px; margin-top: 12px; }
`;

const FILTERS: Array<{ key: 'pending' | 'accepted' | 'rejected'; label: string }> = [
  { key: 'pending', label: '待处理' },
  { key: 'accepted', label: '已采纳' },
  { key: 'rejected', label: '已驳回' },
];

const STATUS_LABEL: Record<string, string> = {
  pending: '待处理', accepted: '已采纳', rejected: '已驳回',
};

export default function AnswerFeedback() {
  const nav = useNavigate();
  const [items, setItems] = useState<AdminFeedback[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({ pending: 0, accepted: 0, rejected: 0 });
  const [status, setStatus] = useState<'pending' | 'accepted' | 'rejected'>('pending');
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState('');
  const [msg, setMsg] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetchAdminFeedbacks(status);
      setItems(r.items);
      setCounts(r.counts);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => { void load(); }, [load]);

  const act = async (id: string, fn: () => Promise<unknown>, okMsg: string) => {
    if (busyId) return;
    setBusyId(id);
    setMsg('');
    try {
      await fn();
      setMsg(okMsg);
      await load();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId('');
    }
  };

  return (
    <div className="af-page">
      <style>{CSS}</style>
      <div className="af-head">
        <button onClick={() => nav('/admin/kb')}>← 知识库</button>
        <span className="t">问答反馈</span>
        <span
          style={{ marginLeft: 'auto', fontSize: 12.5, color: '#2563eb', cursor: 'pointer' }}
          onClick={() => nav('/admin/kb/supplement')}
        >
          待补充知识点 →
        </span>
      </div>
      <div className="af-stat">
        {FILTERS.map((f) => (
          <span
            key={f.key}
            className={status === f.key ? 'on' : ''}
            onClick={() => setStatus(f.key)}
          >
            {f.label} {counts[f.key] ?? 0}
          </span>
        ))}
      </div>

      {loading && <div className="af-empty">加载中…</div>}
      {!loading && !items.length && (
        <div className="af-empty">{status === 'pending' ? '没有待处理的反馈 🎉' : '这个状态下没有内容'}</div>
      )}

      {items.map((it) => (
        <div key={it.id} className="af-card">
          <div className="af-q">{it.question || '（无问题快照）'}</div>
          {it.answer_excerpt && <div className="af-answer">{it.answer_excerpt}</div>}
          {!!it.dialog_context.length && (
            <details className="af-context">
              <summary>前几轮对话（{it.dialog_context.length} 条，点击展开）</summary>
              <div className="af-context__list">
                {it.dialog_context.map((m, i) => (
                  <div key={`${it.id}-ctx-${i}`} className={`af-ct ${m.role === 'user' ? 'is-user' : 'is-ai'}`}>
                    <span className="af-ct__role">{m.role === 'user' ? '用户' : 'AI'}</span>
                    <span className="af-ct__text">{m.content}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
          {it.content && <div className="af-content">{it.content}</div>}
          {!!it.images.length && (
            <div className="af-imgs">
              {it.images.map((u) => (
                <img key={u} src={toAppUrl(u)} alt="反馈截图" onClick={() => window.open(toAppUrl(u), '_blank')} />
              ))}
            </div>
          )}
          <div className="af-meta">
            <span className="af-chip reason">{it.reason_label}</span>
            <span className="af-chip st">{STATUS_LABEL[it.status] || it.status}</span>
            <span className="af-chip">{it.user_name || it.username || it.user_id}</span>
            {it.created_at && <span className="af-chip">{formatDateTime(it.created_at)}</span>}
            {it.supplement_question_id && <span className="af-chip st">已转知识补充</span>}
          </div>
          <div className="af-acts">
            {!it.supplement_question_id && (
              <button
                className="af-act pri"
                disabled={busyId === it.id}
                onClick={() => void act(it.id, () => feedbackToSupplement(it.id), '已采纳为知识补充，可在「待补充」列表安排接单')}
              >
                采纳为知识补充
              </button>
            )}
            {it.status !== 'rejected' && (
              <button
                className="af-act warn"
                disabled={busyId === it.id}
                onClick={() => void act(it.id, () => setFeedbackStatus(it.id, 'rejected'), '已标记为无效反馈')}
              >
                标记无效
              </button>
            )}
            {it.status !== 'pending' && (
              <button
                className="af-act"
                disabled={busyId === it.id}
                onClick={() => void act(it.id, () => setFeedbackStatus(it.id, 'pending'), '已恢复为待处理')}
              >
                恢复待处理
              </button>
            )}
          </div>
        </div>
      ))}

      {msg && <div className="af-msg">{msg}</div>}
    </div>
  );
}
