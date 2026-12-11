import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { Loading } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { FunnelBridge, FunnelStepRow, funnelWidthPct, rateOf } from '@/shared/components/funnelBits';
import './TaskAgentEvaluationPanel.css';

export const TASK_AGENT_EVALUATION_TITLE = '排查分析';
const request = createRequest(API_CONFIG.ADMIN.BASE_URL, TASK_AGENT_EVALUATION_TITLE);
const PAGE_SIZE = 20;
const labels = {
  resolved: '直接解决',
  root_cause: '定位根因',
  advanced: '有效推进',
  no_progress: '未推进',
  misleading: '误导',
  undetermined: '待判定',
  out_of_scope: '非排查回复',
} as const;
type Outcome = keyof typeof labels;

type Reply = {
  comment_id: string;
  task_id: string;
  created_at: string;
  outcome: Outcome | null;
  evidence: string | null;
};

type Evaluation = {
  week_start: string | null;
  current_week_start: string;
  counts: Record<
    'tickets' | 'participated' | 'judged_tickets' | 'advanced_tickets' | 'resolved_tickets'
    | 'replies' | 'unreviewed' | 'undetermined' | 'misleading', number
  >;
  items: Reply[];
};

const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'short',
});

function weekOptions(currentWeekStart: string) {
  const monday = new Date(`${currentWeekStart}T00:00:00Z`);
  return Array.from({ length: 9 }, (_, index) => {
    const sunday = new Date(monday);
    sunday.setUTCDate(sunday.getUTCDate() + 6);
    const value = monday.toISOString().slice(0, 10);
    const end = sunday.toISOString().slice(0, 10);
    const label = `${value} 至 ${end}${index === 0 ? '（本周进行中）' : ''}`;
    monday.setUTCDate(monday.getUTCDate() - 7);
    return { value, label };
  });
}

function ProgressFunnel({ counts }: { counts: Evaluation['counts'] }) {
  const { tickets, participated, judged_tickets: judged, advanced_tickets: advanced, resolved_tickets: resolved } = counts;

  return (
    <section className="dispatch-dev__funnel task-agent-evaluation__funnel" aria-labelledby="task-agent-progress-funnel">
      <div className="dispatch-dev__funnel-head">
        <strong id="task-agent-progress-funnel">工单参与与推进漏斗</strong>
        <em>已判定 {judged} / {participated} 张有回复工单</em>
      </div>
      <FunnelStepRow title="工单数" countLabel={`${tickets} 张`} widthPct={100}
        right={tickets ? '占全部 100%' : '当前范围暂无工单'} />
      <FunnelBridge deductLabel="无公开回复" deduct={tickets - participated} remain={participated} />
      <FunnelStepRow title="有回复" countLabel={`${participated} 张`} widthPct={funnelWidthPct(participated, tickets)}
        rateLabel="参与率" rate={rateOf(participated, tickets)} rateHint={`${participated} / ${tickets} 张工单`} />
      <FunnelBridge deductLabel="尚未确认推进" deduct={participated - advanced} remain={advanced} />
      <FunnelStepRow title="有效推进" countLabel={`${advanced} 张`} widthPct={funnelWidthPct(advanced, tickets)}
        rateLabel="有效推进率" rate={rateOf(advanced, judged)}
        rateHint={judged ? `${advanced} / ${judged} 张已判定工单` : '尚无人工判定'} />
      <FunnelBridge deductLabel="尚未确认直接解决" deduct={advanced - resolved} remain={resolved} />
      <FunnelStepRow title="直接解决" countLabel={`${resolved} 张`} widthPct={funnelWidthPct(resolved, tickets)}
        rateLabel="占有效推进" rate={rateOf(resolved, advanced)} rateHint={`${resolved} / ${advanced} 张有效推进工单`}
        tone="warn" />
    </section>
  );
}

function ReviewForm({ reply, onSaved, onCancel }: {
  reply: Reply;
  onSaved: (outcome: Outcome) => void;
  onCancel: () => void;
}) {
  const [outcome, setOutcome] = useState<Outcome | ''>(reply.outcome ?? '');
  const [evidence, setEvidence] = useState(reply.evidence ?? '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!outcome || !evidence.trim() || saving) return;
    setSaving(true);
    setError('');
    try {
      await request(`/dispatch-dev/task-agent/evaluation/${reply.comment_id}`, {
        method: 'PUT',
        body: JSON.stringify({ outcome, evidence: evidence.trim() }),
      });
      onSaved(outcome);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="task-agent-evaluation__form" onSubmit={(event) => void save(event)}>
      <label>
        审核结论
        <select required value={outcome} disabled={saving} onChange={(event) => setOutcome(event.target.value as Outcome | '')}>
          <option value="">选择结论</option>
          {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
      <label>
        判定依据
        <textarea required maxLength={1000} rows={3} value={evidence} disabled={saving}
          onChange={(event) => setEvidence(event.target.value)}
          placeholder={outcome === 'resolved' ? '填写采用 U 老师建议后解决问题的核验依据' : '填写证据位置或工程师确认的下一步'} />
      </label>
      {error && <p role="alert" className="dispatch-dev__hint dispatch-dev__hint--error">{error}</p>}
      <div className="dispatch-dev__review-btns">
        <button className="dispatch-dev__btn" type="submit" disabled={saving || !outcome || !evidence.trim()}>
          {saving ? '保存中…' : '保存审核'}
        </button>
        <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" disabled={saving} onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  );
}

export default function TaskAgentEvaluationPanel() {
  const [period, setPeriod] = useState('all');
  const [pendingOnly, setPendingOnly] = useState(false);
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState<string | null>(null);
  const [data, setData] = useState<Evaluation | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    const params = new URLSearchParams({
      offset: String(page * PAGE_SIZE), limit: String(PAGE_SIZE), pending_only: String(pendingOnly),
    });
    if (period === 'all') {
      params.set('scope', 'all');
    } else if (period) {
      params.set('week', period);
    }
    request<{ code: number; data: Evaluation }>(`/dispatch-dev/task-agent/evaluation?${params}`, { skipCache: true })
      .then((result) => { if (active) setData(result.data); })
      .catch((err: unknown) => { if (active) setError(err instanceof Error ? err.message : '加载评价失败'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [period, page, pendingOnly, refresh]);

  const counts = data?.counts;
  const total = counts ? (pendingOnly ? counts.unreviewed + counts.undetermined : counts.replies) : 0;

  return (
    <div className="task-agent-evaluation">
      <section className="dispatch-dev__card">
        <div className="dispatch-dev__head">
          <h2 className="dispatch-dev__title">{TASK_AGENT_EVALUATION_TITLE}</h2>
          {data && (
            <label className="task-agent-evaluation__filter">
              统计范围
              <select value={period || data.week_start || 'all'} disabled={loading || editing !== null} onChange={(event) => {
                setPage(0);
                setPeriod(event.target.value);
              }}>
                <option value="all">整体累计</option>
                {weekOptions(data.current_week_start).map(({ value, label }) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </label>
          )}
        </div>
        <p className="dispatch-dev__hint">
          {period === 'all'
            ? '累计统计历史报障、缺陷和支持工单。收到公开 U 老师回复即计参与，含跨周回复，每张工单只计一次。'
            : '按北京时间周一至周日统计。该周提交的报障、缺陷和支持工单，收到当周公开 U 老师回复即计参与，每张工单只计一次。'}
        </p>
        {loading && <div className="dispatch-dev__empty"><Loading text="加载评价…" /></div>}
        {error && (
          <div role="alert">
            <p className="dispatch-dev__hint dispatch-dev__hint--error">{error}</p>
            <button className="dispatch-dev__btn" type="button" onClick={() => setRefresh((value) => value + 1)}>重试</button>
          </div>
        )}
        {counts && !loading && !error && <ProgressFunnel counts={counts} />}
      </section>
      {data && !loading && !error && (
        <section className="dispatch-dev__card">
          <div className="dispatch-dev__head">
            <h2 className="dispatch-dev__title">人工审核</h2>
            <label className="task-agent-evaluation__filter">
              <input type="checkbox" checked={pendingOnly} disabled={editing !== null} onChange={(event) => {
                setPage(0);
                setPendingOnly(event.target.checked);
              }} />
              只看待审核或待判定
            </label>
          </div>
          <p className="dispatch-dev__hint">
            未审核 {data.counts.unreviewed} 条 · 待判定 {data.counts.undetermined} 条 · 误导 {data.counts.misleading} 条
          </p>
          {data.items.length === 0 && (
            <div className="dispatch-dev__empty">
              <p>{pendingOnly ? '当前范围内没有待审核或待判定的回复' : '当前范围内没有回复'}</p>
              {period !== 'all' && (
                <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" onClick={() => {
                  setPage(0);
                  setPeriod('all');
                }}>
                  查看整体累计
                </button>
              )}
            </div>
          )}
          <ul className="task-agent-evaluation__list">
            {data.items.map((reply) => (
              <li key={reply.comment_id}>
                <div className="dispatch-dev__head">
                  <Link className="dispatch-dev__ticket-link" target="_blank" rel="noopener noreferrer"
                    to={`/tasks/${reply.task_id}?focus=discussion&commentId=${reply.comment_id}`}>
                    工单 #{reply.task_id} · 查看原回复
                  </Link>
                  {editing !== reply.comment_id && (
                    <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                      disabled={editing !== null} onClick={() => setEditing(reply.comment_id)}>
                      {reply.outcome ? '修改审核' : '审核'}
                    </button>
                  )}
                </div>
                <p className="dispatch-dev__hint">
                  {dateFormat.format(new Date(reply.created_at))} · {reply.outcome ? labels[reply.outcome] : '未审核'}
                </p>
                {reply.evidence && editing !== reply.comment_id && <p className="task-agent-evaluation__evidence">{reply.evidence}</p>}
                {editing === reply.comment_id && (
                  <ReviewForm key={reply.comment_id} reply={reply} onCancel={() => setEditing(null)} onSaved={(outcome) => {
                    setEditing(null);
                    if (pendingOnly && outcome !== 'undetermined' && data.items.length === 1 && page > 0) setPage(page - 1);
                    setRefresh((value) => value + 1);
                  }} />
                )}
              </li>
            ))}
          </ul>
          {(page > 0 || total > PAGE_SIZE) && (
            <div className="dispatch-dev__review-btns">
              <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                disabled={page === 0 || editing !== null} onClick={() => setPage(page - 1)}>上一页</button>
              <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                disabled={(page + 1) * PAGE_SIZE >= total || editing !== null} onClick={() => setPage(page + 1)}>下一页</button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
