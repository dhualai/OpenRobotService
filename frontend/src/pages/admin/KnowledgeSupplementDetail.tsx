// 知识补充 · 知识点详情（ORS-1159）—— 提单制：提工单给专人补，答案在工单里写；
// 这里负责「提工单」入口、历史草稿只读、以及审核（通过后写 kb/team/kb_supplement/{标题}.md 并增量入库）。

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import {
  approveSupplement,
  fetchSupplementDetail,
  rejectSupplement,
  revokeSupplementTicket,
  updateSupplementDeadline,
  SUPPLEMENT_STATUS_LABEL,
  SUPPLEMENT_STATUS_TONE,
  type SupplementDraft,
  type SupplementMe,
  type SupplementQuestion,
} from '@/api/kbSupplement';
import SupplementTicketPopup from './SupplementTicketPopup';
import { formatDateTime } from '@/shared/utils/url';

const CSS = `
.ksd-page { padding: 16px 14px 60px; }
.ksd-head { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.ksd-head button { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 6px 12px; font-size: 14px; color: #2563eb; cursor: pointer; }
.ksd-head .st { margin-left: auto; font-size: 12px; color: #fff; border-radius: 6px; padding: 3px 10px; }
.ksd-title { font-size: 18px; font-weight: 700; color: #111827; line-height: 1.5; margin-bottom: 6px; }
.ksd-desc { font-size: 13.5px; color: #6b7280; line-height: 1.7; margin-bottom: 14px; white-space: pre-wrap; }
.ksd-meta { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }
.ksd-chip { font-size: 11.5px; border-radius: 6px; padding: 2px 8px; color: #475569; background: #f1f5f9; }
.ksd-chip.tk { background: #e0f2fe; color: #0e7490; }
.ksd-chip.link { background: #eff6ff; color: #2563eb; cursor: pointer; }
.ksd-act { border: 1px solid #2563eb; background: #fff; color: #2563eb; border-radius: 8px; padding: 3px 10px; font-size: 12px; cursor: pointer; }
.ksd-sec { background: #fff; border-radius: 12px; padding: 14px; margin-bottom: 12px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.ksd-sec h4 { margin: 0 0 10px; font-size: 14px; color: #111827; display: flex; align-items: center; gap: 8px; }
.ksd-sec h4 .who { font-size: 12px; color: #9ca3af; font-weight: 400; }
.ksd-md { font-size: 14px; line-height: 1.75; color: #1f2937; overflow-wrap: break-word; }
.ksd-md h1 { font-size: 17px; } .ksd-md h2 { font-size: 15.5px; margin: 14px 0 8px; }
.ksd-md ul, .ksd-md ol { padding-left: 22px; }
.ksd-md pre { background: #0f172a; color: #e2e8f0; padding: 10px; border-radius: 8px; overflow-x: auto; font-size: 12.5px; }
.ksd-md code { background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12.5px; }
.ksd-md table { display: block; overflow-x: auto; border-collapse: collapse; font-size: 13px; }
.ksd-md th, .ksd-md td { border: 1px solid #e5e7eb; padding: 5px 8px; }
.ksd-ta { width: 100%; min-height: 180px; border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px 12px; font-size: 14px; line-height: 1.7; resize: vertical; }
.ksd-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 10px; }
.ksd-btn { border: 1px solid #e5e7eb; background: #fff; border-radius: 8px; padding: 8px 14px; font-size: 14px; color: #374151; cursor: pointer; }
.ksd-btn.pri { background: #2563eb; border-color: #2563eb; color: #fff; }
.ksd-btn.warn { background: #dc2626; border-color: #dc2626; color: #fff; }
.ksd-btn:disabled { opacity: .5; cursor: not-allowed; }
.ksd-note { font-size: 12px; color: #94a3b8; }
.ksd-merged { border: 1px solid #ddd6fe; background: #faf5ff; }
.ksd-empty { text-align: center; color: #9ca3af; font-size: 14px; padding: 40px 0; }
.ksd-msg { position: sticky; bottom: 12px; background: #111827; color: #fff; border-radius: 10px; padding: 10px 14px; font-size: 13px; margin-top: 12px; }
`;

/** Date → datetime-local 输入框值（本地时区，精确到分钟） */
function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function KnowledgeSupplementDetail() {
  const { id = '' } = useParams();
  const nav = useNavigate();
  const [q, setQ] = useState<SupplementQuestion | null>(null);
  const [drafts, setDrafts] = useState<SupplementDraft[]>([]);
  const [me, setMe] = useState<SupplementMe | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const [rejectReason, setRejectReason] = useState('');
  const [showReject, setShowReject] = useState(false);
  const [loadErr, setLoadErr] = useState('');
  const [ticketOpen, setTicketOpen] = useState(false);
  // 管理员撤回/改期（在途工单）
  const [showRevoke, setShowRevoke] = useState(false);
  const [showDeadline, setShowDeadline] = useState(false);
  const [deadlineLocal, setDeadlineLocal] = useState('');
  const [rewardYuan, setRewardYuan] = useState('5');

  const load = useCallback(async () => {
    const r = await fetchSupplementDetail(id);
    if (!r) {
      setLoadErr('知识点不存在，或加载失败（可能已被清理）');
      return;
    }
    setLoadErr('');
    setQ(r.data);
    setDrafts(r.drafts);
    setMe(r.me);
  }, [id]);

  useEffect(() => { void load(); }, [load]);

  // 用户投稿：审核通过时按稿件质量定档；默认沿用现值，否则 5 元
  useEffect(() => {
    if (q?.source === 'user') {
      setRewardYuan(String(q.reward_cents ? q.reward_cents / 100 : 5));
    }
  }, [q?.id, q?.source, q?.reward_cents]);

  const merged = useMemo(() => drafts.find((d) => d.is_merged), [drafts]);
  const others = useMemo(() => drafts.filter((d) => !d.is_merged), [drafts]);
  const canWrite = !!me?.can_write;
  const canReview = !!me?.can_review;
  const locked = q?.status === 'approved';
  // 已提补充工单：答案改到工单里写，这里不再出补充编辑器（只保留审核区）
  const inTicket = !!q?.ticket_id;

  const act = async (fn: () => Promise<void>, okMsg: string) => {
    if (busy) return;
    setBusy(true);
    setMsg('');
    try {
      await fn();
      setMsg(okMsg);
      await load();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!q) {
    return (
      <div className="ksd-page">
        <style>{CSS}</style>
        {loadErr ? (
          <>
            <div className="ksd-empty">{loadErr}</div>
            <div style={{ textAlign: 'center' }}>
              <button className="ksd-btn" onClick={() => nav('/admin/kb/supplement')}>← 返回待补充列表</button>
            </div>
          </>
        ) : (
          <div className="ksd-empty">加载中…</div>
        )}
      </div>
    );
  }

  return (
    <div className="ksd-page">
      <style>{CSS}</style>
      <div className="ksd-head">
        <button onClick={() => nav('/admin/kb/supplement')}>← 待补充</button>
        <span className="st" style={{ background: SUPPLEMENT_STATUS_TONE[q.status] }}>
          {SUPPLEMENT_STATUS_LABEL[q.status]}
        </span>
      </div>

      <div className="ksd-title">{q.title}</div>
      {q.description && <div className="ksd-desc">{q.description}</div>}
      <div className="ksd-meta">
        <span className="ksd-chip">{q.qtype}</span>
        {q.source === 'user' ? (
          <>
            <span className="ksd-chip" style={{ background: '#eef2ff', color: '#4338ca' }}>用户投稿</span>
            <span className="ksd-chip">投稿人 {q.submitter_name || q.submitter_id || '—'}</span>
            {q.usp_version && <span className="ksd-chip">USP v{q.usp_version}</span>}
            {q.duplicate_ack && <span className="ksd-chip" style={{ background: '#fffbeb', color: '#b45309' }}>已确认存在相似知识</span>}
          </>
        ) : (
          <span className="ksd-chip">出现 {q.hit_count} 次</span>
        )}
        <span className="ksd-chip">{others.length} 份草稿</span>
        {!!q.ticket_no && (
          <span
            className="ksd-chip tk"
            style={{ cursor: q.ticket_id ? 'pointer' : 'default' }}
            onClick={() => { if (q.ticket_id) nav(`/tasks/${q.ticket_id}`); }}
          >
            知识补充 #{q.ticket_no}{` · ${q.ticket_assignee_name || q.assignee_name || '自动派单'}`}
          </span>
        )}
        {!!q.reward_cents && q.reward_cents > 0 && (
          <span className="ksd-chip" style={{ background: '#fffbeb', color: '#b45309', fontWeight: 600 }}>
            奖励 ¥{(q.reward_cents / 100).toFixed(2)}
          </span>
        )}
        {!!me?.can_ticket && !inTicket && q.source !== 'user' && (q.status === 'open' || q.status === 'rejected') && (
          <button className="ksd-act" onClick={() => setTicketOpen(true)}>提工单</button>
        )}
      </div>

      {/* 用户投稿：提交时系统检索到的已入库相似知识，供审核判断是否重复 */}

      {/* 审核驳回 / 接单人退回原因（此前退回原因只写服务端日志、页面看不到） */}
      {/* 驳回意见只给知识库审核侧（审核人/管理员）看，避免被转派的新接单人看到前任的驳回原因 */}
      {(me?.can_review || me?.can_ticket) && !!q.review_comment && (
        <div className="ksd-sec" style={{ background: '#fef2f2', border: '1px solid #fecaca' }}>
          <h4>审核驳回 <span className="who">最近一次审核意见</span></h4>
          <div style={{ fontSize: 13.5, color: '#991b1b', lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
            {q.review_comment}
          </div>
        </div>
      )}
      {!!q.ticket_reassign_reason && (
        <div className="ksd-sec" style={{ background: '#f0f9ff', border: '1px solid #bae6fd' }}>
          <h4>转派原因 <span className="who">最近一次人工转派说明</span></h4>
          <div style={{ fontSize: 13.5, color: '#0e7490', lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
            {q.ticket_reassign_reason}
          </div>
        </div>
      )}
      {!!q.return_reason && (
        <div className="ksd-sec" style={{ background: '#fff7ed', border: '1px solid #fed7aa' }}>
          <h4>
            接单人退回
            <span className="who">
              {q.returned_by || '—'}
              {q.returned_at ? ` · ${formatDateTime(q.returned_at)}` : ''}
            </span>
          </h4>
          <div style={{ fontSize: 13.5, color: '#9a3412', lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
            {q.return_reason}
          </div>
        </div>
      )}

      {/* 用户投稿：提交时系统检索到的已入库相似知识，供审核判断是否重复 */}
      {q.source === 'user' && !!q.similar_hits && (() => {
        let hits: Array<{ title?: string; score?: number; kind?: string }> = [];
        try { hits = JSON.parse(q.similar_hits); } catch { hits = []; }
        if (!hits.length) return null;
        return (
          <div className="ksd-sec" style={{ background: '#fffbeb', border: '1px solid #fcd34d' }}>
            <h4>系统检索到的已入库相似知识 <span className="who">仅作审核参考，用户侧展示的是 AI 回答预览</span></h4>
            <ul style={{ margin: 0, paddingLeft: 20, fontSize: 13, lineHeight: 1.8, color: '#78350f' }}>
              {hits.slice(0, 8).map((hit, index) => (
                <li key={`${hit.title}-${index}`}>
                  {hit.title || '(无标题)'}
                  {typeof hit.score === 'number' ? `（相似度 ${Math.round(hit.score * 100)}%）` : ''}
                </li>
              ))}
            </ul>
          </div>
        );
      })()}

      {/* 已提工单：答案在工单里写 */}
      {inTicket && (
        <div className="ksd-sec" style={{ background: '#f0f9ff', border: '1px solid #bae6fd' }}>
          <div style={{ fontSize: 13.5, color: '#0e7490', lineHeight: 1.7 }}>
            已提补充工单「知识补充 #{q.ticket_no}」，接单人 {(q.ticket_assignee_name || q.assignee_name) || '（等待系统自动派单）'}。
            答案在工单里填写、提交；提交后在这里审核。
          </div>
          <div className="ksd-bar">
            <button className="ksd-btn pri" onClick={() => nav(`/tasks/${q.ticket_id}`)}>去工单 →</button>
            {!!me?.can_ticket && (
              <>
                <button
                  className="ksd-btn"
                  onClick={() => {
                    const d = q.ticket_deadline_at ? new Date(q.ticket_deadline_at) : new Date(Date.now() + 30 * 86400000);
                    setDeadlineLocal(toLocalInput(d));
                    setShowDeadline((v) => !v);
                    setShowRevoke(false);
                  }}
                >
                  修改截止时间
                </button>
                <button
                  className="ksd-btn warn"
                  onClick={() => { setShowRevoke((v) => !v); setShowDeadline(false); }}
                >
                  撤回工单
                </button>
              </>
            )}
          </div>
          {q.ticket_deadline_at && (
            <div style={{ marginTop: 8, fontSize: 12.5, color: '#64748b' }}>
              当前截止时间：{formatDateTime(q.ticket_deadline_at)}
            </div>
          )}
          {showDeadline && me?.can_ticket && (
            <div style={{ marginTop: 10 }}>
              <input
                className="ksd-ta"
                style={{ minHeight: 0, padding: '8px 12px' }}
                type="datetime-local"
                value={deadlineLocal}
                min={toLocalInput(new Date())}
                onChange={(e) => setDeadlineLocal(e.target.value)}
              />
              <div className="ksd-bar">
                <button
                  className="ksd-btn pri"
                  disabled={busy || !deadlineLocal}
                  onClick={() => void act(async () => {
                    await updateSupplementDeadline(id, new Date(deadlineLocal).toISOString());
                    setShowDeadline(false);
                  }, '截止时间已更新')}
                >
                  保存
                </button>
                <button className="ksd-btn" onClick={() => setShowDeadline(false)}>取消</button>
              </div>
            </div>
          )}
          {showRevoke && me?.can_ticket && (
            <div
              className="ksd-note"
              style={{ marginTop: 10, background: '#fef2f2', borderColor: '#fecaca', color: '#b91c1c' }}
            >
              撤回后工单关闭，接单人未提交的草稿不会入库；知识点回到「待补充」，可重新提工单（新号）。
              <div className="ksd-bar">
                <button
                  className="ksd-btn warn"
                  disabled={busy}
                  onClick={() => void act(async () => {
                    await revokeSupplementTicket(id);
                    setShowRevoke(false);
                  }, '已撤回工单，知识点回到待补充')}
                >
                  确认撤回
                </button>
                <button className="ksd-btn" onClick={() => setShowRevoke(false)}>取消</button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* AI 汇总稿 */}
      {merged && (
        <div className="ksd-sec ksd-merged">
          <h4>✨ AI 汇总稿 <span className="who">（可继续人工补充，审核通过以汇总稿为准）</span></h4>
          <div className="ksd-md">
            <MarkdownRenderer content={merged.content_md} compact />
          </div>
        </div>
      )}

      {/* 答案草稿（提单制下由接单人在工单里写；这里只读展示，供审核参考） */}
      {others.length > 0 && (
        <div className="ksd-sec">
          <h4>答案草稿 <span className="who">{others.length} 份 · 只读</span></h4>
          {others.map((d) => (
            <div key={d.id} style={{ borderTop: '1px dashed #e5e7eb', paddingTop: 10, marginTop: 10 }}>
              <div style={{ fontSize: 12.5, color: '#64748b', marginBottom: 6 }}>
                {d.author_name || d.author_id}
                {d.author_id === me?.user_id ? '（我）' : ''}
                {d.updated_at ? ` · ${formatDateTime(d.updated_at)}` : ''}
              </div>
              <div className="ksd-md">
                <MarkdownRenderer content={d.content_md} compact />
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 共创模式已下线（改为提单制）：这里不再出补充编辑器，答案一律在补充工单里写 */}
      {canWrite && !locked && !inTicket && (
        <div className="ksd-note" style={{ marginTop: 4 }}>
          共创补充已下线：请在列表点「提工单」，指派专人到工单里补充答案。
        </div>
      )}

      {/* 审核区 */}
      {canReview && !locked && (
        <div className="ksd-sec">
          <h4>审核 <span className="who">通过后写入知识库 team/kb_supplement，并立即生效（可直接在「我要摇人」问到）</span></h4>
          {q.source === 'user' && (
            <div className="ksd-bar" style={{ marginTop: 0, marginBottom: 10 }}>
              <span style={{ fontSize: 13, color: '#374151' }}>奖励定档</span>
              {[2, 5, 10].map((yuan) => (
                <button
                  key={yuan}
                  type="button"
                  className={`ksd-btn${Number(rewardYuan) === yuan ? ' pri' : ''}`}
                  onClick={() => setRewardYuan(String(yuan))}
                >
                  ¥{yuan}
                </button>
              ))}
              <input
                className="ksd-ta"
                style={{ minHeight: 0, width: 100, padding: '7px 10px' }}
                type="number"
                min={0}
                max={500}
                step={1}
                value={rewardYuan}
                onChange={(e) => setRewardYuan(e.target.value)}
                aria-label="自定义奖励金额（元）"
              />
              <span className="ksd-note">元 · 0 = 不奖励；每周每人上限 50 元</span>
            </div>
          )}
          <div className="ksd-bar">
            <button className="ksd-btn pri" disabled={busy || !drafts.length}
              onClick={() => act(async () => {
                const cents = q.source === 'user' ? Math.round(Number(rewardYuan || 0) * 100) : undefined;
                const r = await approveSupplement(id, cents);
                setMsg(r?.ingested
                  ? `已入库并立即生效，现在就能在「我要摇人」里问到：${r.file || ''}`
                  : `已写入知识库（下次入库生效）：${r?.file || ''}`);
              }, '审核通过，已写入知识库')}>
              通过入库
            </button>
            <button className="ksd-btn warn" disabled={busy}
              onClick={() => setShowReject((v) => !v)}>
              驳回
            </button>
          </div>
          {showReject && (
            <div style={{ marginTop: 10 }}>
              <textarea className="ksd-ta" style={{ minHeight: 80 }} value={rejectReason}
                placeholder="驳回理由（必填）" onChange={(e) => setRejectReason(e.target.value)} />
              <div className="ksd-bar">
                <button className="ksd-btn warn" disabled={busy || !rejectReason.trim()}
                  onClick={() => act(async () => {
                    await rejectSupplement(id, rejectReason);
                    setShowReject(false);
                    setRejectReason('');
                  }, '已驳回')}>
                  确认驳回
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {!canWrite && !canReview && (
        <div className="ksd-note">当前账号没有补充或审核权限（仅智能规划研究院成员可补充，审核人名单见后台配置）。</div>
      )}

      {msg && <div className="ksd-msg">{msg}</div>}

      <SupplementTicketPopup
        visible={ticketOpen}
        questionId={q.id}
        questionTitle={q.title}
        onClose={() => setTicketOpen(false)}
        onDone={() => { setTicketOpen(false); void load(); }}
      />
    </div>
  );
}
