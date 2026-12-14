import { useEffect, useState } from 'react';
import { Loading } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { FunnelBridge, FunnelStepRow, funnelWidthPct, rateOf } from '@/shared/components/funnelBits';
import TaskAgentTicketReview, { type AuditTicket, type Outcome } from './TaskAgentTicketReview';
import './TaskAgentEvaluationPanel.css';

export const TASK_AGENT_EVALUATION_TITLE = '排查分析';
const request = createRequest(API_CONFIG.ADMIN.BASE_URL, TASK_AGENT_EVALUATION_TITLE);
const PAGE_SIZE = 20;
const reviewLabels: Record<Outcome, string> = {
  resolved: '直接解决',
  root_cause: '定位根因',
  advanced: '有效推进',
  no_progress: '未推进',
  misleading: '误导',
  undetermined: '待判定',
  out_of_scope: '非排查回复',
};

type Evaluation = {
  week_start: string | null;
  current_week_start: string;
  counts: Record<
    'tickets' | 'participated' | 'judged_tickets' | 'advanced_tickets' | 'resolved_tickets'
    | 'replies' | 'unreviewed' | 'undetermined' | 'misleading', number
  >;
  reply_sources?: Record<'mention_only' | 'automatic_only' | 'mixed' | 'unknown', number>;
  items: AuditTicket[];
};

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

function ProgressFunnel({ counts, replySources }: {
  counts: Evaluation['counts'];
  replySources: Evaluation['reply_sources'];
}) {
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
      {replySources && (
        <ul className="task-agent-evaluation__reply-sources" aria-label="有回复工单的触发来源">
          <li>仅用户 @ <strong>{replySources.mention_only}</strong> 张</li>
          <li>仅系统自动 <strong>{replySources.automatic_only}</strong> 张</li>
          <li>两者都有 <strong>{replySources.mixed}</strong> 张</li>
          <li>来源未知 <strong>{replySources.unknown}</strong> 张</li>
        </ul>
      )}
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

export default function TaskAgentEvaluationPanel() {
  const [period, setPeriod] = useState('all');
  const [pendingOnly, setPendingOnly] = useState(true);
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [selection, setSelection] = useState(0);
  const [saving, setSaving] = useState(false);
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
  const total = counts ? (pendingOnly ? counts.unreviewed + counts.undetermined : counts.participated) : 0;
  const selectedIndex = data ? Math.min(selection, data.items.length - 1) : -1;
  const selected = data?.items[selectedIndex];

  function goToPage(nextPage: number) {
    setSelection(0);
    setPage(nextPage);
  }

  function afterSave(outcome: Outcome) {
    if (data) {
      if (pendingOnly && outcome !== 'undetermined') {
        // 完成后本单从队列移除，下一单会补到原来的位置。
        if (data.items.length === 1 && page > 0) goToPage(page - 1);
      } else if (selectedIndex + 1 < data.items.length) {
        setSelection(selectedIndex + 1);
      } else if ((page + 1) * PAGE_SIZE < total) {
        goToPage(page + 1);
      }
    }
    setRefresh((value) => value + 1);
  }

  return (
    <div className="task-agent-evaluation">
      <section className="dispatch-dev__card">
        <div className="dispatch-dev__head">
          <h2 className="dispatch-dev__title">{TASK_AGENT_EVALUATION_TITLE}</h2>
          {data && (
            <label className="task-agent-evaluation__filter">
              统计范围
              <select value={period || data.week_start || 'all'} disabled={loading || saving} onChange={(event) => {
                goToPage(0);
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
            : '按北京时间的提单周统计。后续公开回复和人工审核结果会回填到提单周，每张工单只计一次。'}
        </p>
        {loading && <div className="dispatch-dev__empty"><Loading text="加载评价…" /></div>}
        {error && (
          <div role="alert">
            <p className="dispatch-dev__hint dispatch-dev__hint--error">{error}</p>
            <button className="dispatch-dev__btn" type="button" onClick={() => setRefresh((value) => value + 1)}>重试</button>
          </div>
        )}
        {data && !loading && !error && <ProgressFunnel counts={data.counts} replySources={data.reply_sources} />}
      </section>
      {data && !loading && !error && (
        <section className="dispatch-dev__card">
          <div className="dispatch-dev__head">
            <h2 className="dispatch-dev__title">人工审核</h2>
            <label className="task-agent-evaluation__filter">
              <input type="checkbox" checked={pendingOnly} disabled={saving} onChange={(event) => {
                goToPage(0);
                setPendingOnly(event.target.checked);
              }} />
              只看待审核或待判定
            </label>
          </div>
          <p className="dispatch-dev__hint">
            未审核 {data.counts.unreviewed} 张 · 待判定 {data.counts.undetermined} 张 · 误导 {data.counts.misleading} 张
          </p>
          {data.items.length === 0 && (
            <div className="dispatch-dev__empty">
              <p>{pendingOnly ? '当前范围内没有待审核或待判定的工单' : '当前范围内没有收到回复的工单'}</p>
              {period !== 'all' && (
                <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" onClick={() => {
                  goToPage(0);
                  setPeriod('all');
                }}>
                  查看整体累计
                </button>
              )}
            </div>
          )}
          <div className="task-agent-evaluation__workbench">
            <div>
              <ul className="task-agent-evaluation__list task-agent-evaluation__queue" aria-label="审核工单列表">
                {data.items.map((ticket, index) => (
                  <li key={ticket.task_id}>
                    <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" disabled={saving}
                      aria-pressed={index === selectedIndex} onClick={() => setSelection(index)}>
                      <strong>工单 #{ticket.task_id}</strong>
                      <span>{ticket.reply_count} 条回复 · {ticket.outcome ? reviewLabels[ticket.outcome] : '未审核'}</span>
                    </button>
                  </li>
                ))}
              </ul>
              {(page > 0 || total > PAGE_SIZE) && (
                <div className="dispatch-dev__review-btns">
                  <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                    disabled={page === 0 || saving} onClick={() => goToPage(page - 1)}>上一页</button>
                  <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button"
                    disabled={(page + 1) * PAGE_SIZE >= total || saving} onClick={() => goToPage(page + 1)}>下一页</button>
                </div>
              )}
            </div>
            {selected && (
              <TaskAgentTicketReview key={selected.task_id} ticket={selected} labels={reviewLabels}
                onSaved={afterSave} onSavingChange={setSaving} />
            )}
          </div>
        </section>
      )}
    </div>
  );
}
