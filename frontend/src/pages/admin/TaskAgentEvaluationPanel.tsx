import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Loading } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { FunnelBridge, FunnelStepRow, funnelWidthPct, pct, rateOf } from '@/shared/components/funnelBits';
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
  queue_total?: number;
  excluded_canceled?: number;
  week_start: string | null;
  current_week_start: string;
  counts: Record<
    'tickets' | 'participated' | 'judged_tickets' | 'advanced_tickets' | 'resolved_tickets'
    | 'replies' | 'unreviewed' | Outcome, number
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

type DrillTicket = { task_id: string; title: string | null; created_at: string };

const drillLabels = {
  total: '工单总数', canceled: '已取消', tickets: '纳入排查', unanswered: '无公开回复',
  participated: '有回复', automatic_only: '仅系统自动', mentioned: '有手动 @', unknown: '来源未知',
  mention_only: '仅手动 @', mixed: '自动和手动都有', judged_tickets: '已判定',
  ...reviewLabels,
  advanced: '仅有效推进', advanced_tickets: '有效推进合计', not_resolved: '尚未确认直接解决',
  resolved_tickets: '直接解决', unreviewed: '未审核',
} as const;
const outcomeGroups = [
  'resolved', 'root_cause', 'advanced', 'no_progress',
  'misleading', 'out_of_scope', 'undetermined', 'unreviewed',
] as const;
type DrillKind = keyof typeof drillLabels;

function DrillList({ kind, period, total, close }: {
  kind: DrillKind; period: string; total: number; close: () => void;
}) {
  const label = drillLabels[kind];
  const [page, setPage] = useState(0);
  const [items, setItems] = useState<DrillTicket[] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const pages = Math.ceil(total / PAGE_SIZE);
  useEffect(() => {
    let active = true;
    if (!total) return;
    setItems(null);
    setError(false);
    const params = new URLSearchParams({ offset: String(page * PAGE_SIZE), limit: String(PAGE_SIZE) });
    if (period === 'all') params.set('scope', 'all');
    else if (period) params.set('week', period);
    request<{ data: DrillTicket[] }>(`/dispatch-dev/task-agent/evaluation/drill/${kind}?${params}`, { skipCache: true })
      .then(result => { if (active) setItems(result.data); })
      .catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [kind, page, period, retry, total]);

  return (
    <div className="dispatch-dev__drill">
      <div className="dispatch-dev__drill-head">
        <span>{kind === 'unanswered' ? '无 U 老师公开回复' : label} · {total} 张</span>
        {pages > 1 && <select aria-label={`${label}明细页`} value={page} onChange={e => setPage(Number(e.target.value))}>
          {Array.from({ length: pages }, (_, i) => <option key={i} value={i}>第 {i + 1} / {pages} 页</option>)}
        </select>}
        <button type="button" className="dispatch-dev__btn dispatch-dev__btn--ghost" onClick={close}>收起</button>
      </div>
      {!total ? <div className="dispatch-dev__empty-row">这一类暂时没有工单</div>
        : error ? <div role="alert">明细加载失败 <button type="button" className="dispatch-dev__btn" onClick={() => setRetry(v => v + 1)}>重试</button></div>
        : !items ? <Loading text="加载工单…" />
        : !items.length ? <div className="dispatch-dev__empty-row">本页暂无工单</div>
        : <ul className="dispatch-dev__list" aria-label={`${label}工单列表`}>
          {items.map(item => (
            <li key={item.task_id}>
              {item.title === null ? <span>匿名审核中</span> : (
                <Link className="dispatch-dev__ticket-link" to={`/tasks/${item.task_id}`} target="_blank" rel="noopener noreferrer">
                  #{item.task_id} {item.title || '（无标题）'}
                </Link>
              )}
              <span>{new Date(item.created_at).toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai' })}</span>
            </li>
          ))}
        </ul>}
    </div>
  );
}

function ProgressFunnel({ counts, replySources, period, canceled = 0 }: {
  canceled?: number;
  period: string;
  counts: Evaluation['counts'];
  replySources: Evaluation['reply_sources'];
}) {
  const { tickets, participated, judged_tickets: judged, advanced_tickets: advanced, resolved_tickets: resolved } = counts;
  const [expanded, setExpanded] = useState<DrillKind | null>(null);
  const total = tickets + canceled;
  function toggle(kind: DrillKind) {
    setExpanded(value => value === kind ? null : kind);
  }
  function bar(kind: DrillKind) {
    return { active: expanded === kind, onClick: () => toggle(kind) };
  }
  function detail(kind: DrillKind, count: number) {
    return expanded === kind && <DrillList key={kind} kind={kind} period={period} total={count} close={() => setExpanded(null)} />;
  }
  function deduction(kind: DrillKind, count: number, remain: number) {
    return (
      <>
        <FunnelBridge deductLabel={drillLabels[kind]} deduct={count} remain={remain}
          deductActive={expanded === kind} onDeductClick={() => toggle(kind)} />
        {detail(kind, count)}
      </>
    );
  }
  const unanswered = tickets - participated;
  const sources = replySources && [
    { kind: 'automatic_only' as const, count: replySources.automatic_only, color: '#d7ebf4', hint: '' },
    { kind: 'mentioned' as const, count: replySources.mention_only + replySources.mixed, color: '#a9dfcd',
      hint: `仅手动 @ ${replySources.mention_only} 张，自动和手动都有 ${replySources.mixed} 张` },
    ...(replySources.unknown ? [{ kind: 'unknown' as const, count: replySources.unknown, color: '#dedfe3', hint: '' }] : []),
  ];

  return (
    <section className="dispatch-dev__funnel task-agent-evaluation__funnel" aria-labelledby="task-agent-progress-funnel">
      <div className="dispatch-dev__funnel-head">
        <strong id="task-agent-progress-funnel">工单参与与推进漏斗</strong>
        <button className="task-agent-evaluation__drill-link" type="button" aria-expanded={expanded === 'judged_tickets'}
          onClick={() => toggle('judged_tickets')}>已判定 {judged} / {participated} 张有回复工单</button>
      </div>
      {detail('judged_tickets', judged)}
      <FunnelStepRow {...bar('total')} title={drillLabels.total} countLabel={`${total} 张`} widthPct={100}
        right={total ? '占全部 100%' : '当前范围暂无工单'} />
      {detail('total', total)}
      {deduction('canceled', canceled, tickets)}
      <FunnelStepRow {...bar('tickets')} title={drillLabels.tickets} countLabel={`${tickets} 张`} widthPct={funnelWidthPct(tickets, total)}
        right="参与率分母" />
      {detail('tickets', tickets)}
      {deduction('unanswered', unanswered, participated)}
      {sources && participated > 0 ? (
        <div className="dispatch-dev__funnel-row task-agent-evaluation__split">
          <div className="dispatch-dev__funnel-name">有回复</div>
          <div className="dispatch-dev__funnel-track">
            <button type="button" aria-label={`有回复 ${participated} 张`} aria-expanded={expanded === 'participated'}
              onClick={() => toggle('participated')} className="dispatch-dev__funnel-step" style={{ width: `${funnelWidthPct(participated, total)}%` }}>
              <span aria-hidden="true">
                {sources.map(s => <span key={s.kind} style={{ flex: s.count, background: s.color }} />)}
              </span>
              <strong>{participated} 张</strong>
            </button>
          </div>
          <div className="dispatch-dev__funnel-rate">
            <em>参与率 {pct(rateOf(participated, tickets))}</em>
            <i>{participated} / {tickets} 张工单</i>
          </div>
          <ul className="task-agent-evaluation__reply-sources" aria-label="有回复工单的触发来源">
            {sources.map(s => <li key={s.kind} title={s.hint}>
              <button className="task-agent-evaluation__drill-link" type="button" aria-expanded={expanded === s.kind}
                onClick={() => toggle(s.kind)}>
                <i style={{ background: s.color }} />{drillLabels[s.kind]} <strong>{s.count}</strong> 张
              </button>
            </li>)}
          </ul>
        </div>
      ) : (
        <FunnelStepRow {...bar('participated')} title={drillLabels.participated} countLabel={`${participated} 张`} widthPct={funnelWidthPct(participated, total)}
          rateLabel="参与率" rate={rateOf(participated, tickets)} rateHint={`${participated} / ${tickets} 张工单`} />
      )}
      {detail('participated', participated)}
      {replySources && (expanded === 'mentioned' || expanded === 'mixed' || expanded === 'mention_only') && (
        <div className="task-agent-evaluation__source-filter">
          {(['mentioned', 'mention_only', 'mixed'] as const).map(key => (
            <button type="button" className="dispatch-dev__btn" key={key} aria-pressed={expanded === key}
              onClick={() => setExpanded(key)}>
              {key === 'mentioned' ? '全部手动 @' : drillLabels[key]} {key === 'mentioned'
                ? replySources.mention_only + replySources.mixed : replySources[key]} 张
            </button>
          ))}
        </div>
      )}
      {sources?.map(s => detail(s.kind, s.count))}
      {replySources && detail('mention_only', replySources.mention_only)}
      {replySources && detail('mixed', replySources.mixed)}
      <div className="task-agent-evaluation__results">
        <div className="task-agent-evaluation__results-heading">
          <strong>审核结果分布</strong>
          <span>按每张工单最新审核结果归类 · 占有回复工单比例</span>
        </div>
        {counts.out_of_scope == null ? <span>当前接口暂未提供完整分类</span> : <>
          <div className="task-agent-evaluation__outcomes">
            {outcomeGroups.map(kind => (
              <button key={kind} type="button" data-outcome={kind} aria-expanded={expanded === kind}
                onClick={() => toggle(kind)}>
                <span>{drillLabels[kind]}</span>
                <strong>{counts[kind]} 张</strong>
                <small>{pct(rateOf(counts[kind], participated))}</small>
              </button>
            ))}
          </div>
          {outcomeGroups.map(kind => detail(kind, counts[kind]))}
        </>}
        <span>有效推进合计 = 直接解决 + 定位根因 + 仅有效推进。未审核、待判定和非排查回复不计入已判定。</span>
      </div>
      <FunnelStepRow {...bar('advanced_tickets')} title={drillLabels.advanced_tickets} countLabel={`${advanced} 张`} widthPct={funnelWidthPct(advanced, total)}
        rateLabel="有效推进率" rate={rateOf(advanced, judged)}
        rateHint={judged ? `${advanced} / ${judged} 张已判定工单` : '尚无人工判定'} />
      {detail('advanced_tickets', advanced)}
      {deduction('not_resolved', advanced - resolved, resolved)}
      <FunnelStepRow {...bar('resolved_tickets')} title={drillLabels.resolved_tickets} countLabel={`${resolved} 张`} widthPct={funnelWidthPct(resolved, total)}
        rateLabel="占有效推进" rate={rateOf(resolved, advanced)} rateHint={`${resolved} / ${advanced} 张有效推进工单`}
        tone="warn" />
      {detail('resolved_tickets', resolved)}
    </section>
  );
}

export default function TaskAgentEvaluationPanel() {
  const [period, setPeriod] = useState('all');
  const [reviewGroup, setReviewGroup] = useState<'unreviewed' | 'undetermined' | 'misleading' | null>(null);
  const [pendingOnly, setPendingOnly] = useState(true);
  const [source, setSource] = useState(() =>
    new URLSearchParams(window.location.search).get('review') === 'mentioned' ? 'mentioned' : 'all');
  const [order, setOrder] = useState('oldest');
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [selection, setSelection] = useState(0);
  const [saving, setSaving] = useState(false);
  const [data, setData] = useState<Evaluation | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const workbench = useRef<HTMLDivElement>(null);
  const resumeReview = useRef(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    const params = new URLSearchParams({
      offset: String(page * PAGE_SIZE), limit: String(PAGE_SIZE), pending_only: String(pendingOnly), order,
      reply_source: source,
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
  }, [period, page, pendingOnly, order, source, refresh]);

  const counts = data?.counts;
  const total = data?.queue_total ?? (counts ? (pendingOnly ? counts.unreviewed + counts.undetermined : counts.participated) : 0);
  const pages = Math.ceil(total / PAGE_SIZE);
  const selectedIndex = data ? Math.min(selection, data.items.length - 1) : -1;
  const selected = data?.items[selectedIndex];

  useEffect(() => {
    if (loading || !resumeReview.current) return;
    resumeReview.current = false;
    workbench.current?.querySelector('button[aria-pressed="true"]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    workbench.current?.scrollIntoView?.({ block: 'nearest' });
  }, [loading]);

  function goToPage(nextPage: number) {
    setSelection(0);
    setPage(nextPage);
  }

  function afterSave(outcome: Outcome) {
    resumeReview.current = true;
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
          {' '}已取消工单仅计入总数，不计入参与率、推进率或人工审核。
        </p>
        {loading && <div className="dispatch-dev__empty"><Loading text="加载评价…" /></div>}
        {error && (
          <div role="alert">
            <p className="dispatch-dev__hint dispatch-dev__hint--error">{error}</p>
            <button className="dispatch-dev__btn" type="button" onClick={() => setRefresh((value) => value + 1)}>重试</button>
          </div>
        )}
        {data && !loading && !error && <ProgressFunnel canceled={data.excluded_canceled} counts={data.counts} replySources={data.reply_sources} period={period} />}
      </section>
      {data && !loading && !error && (
        <section className="dispatch-dev__card">
          <div className="dispatch-dev__head task-agent-evaluation__review-head">
            <h2 className="dispatch-dev__title">人工审核 · {total} 张</h2>
            <label className="task-agent-evaluation__filter">
              回复来源
              <select value={source} disabled={saving} onChange={event => {
                resumeReview.current = true;
                goToPage(0);
                setReviewGroup(null);
                setSource(event.target.value);
              }}>
                <option value="all">全部来源</option>
                <option value="mentioned">有手动 @（含混合）</option>
                <option value="mention_only">仅手动 @</option>
                <option value="mixed">自动和手动都有</option>
                <option value="automatic_only">仅系统自动</option>
                <option value="unknown">来源未知</option>
              </select>
            </label>
            <label className="task-agent-evaluation__filter">
              提单时间
              <select value={order} disabled={saving} onChange={(event) => {
                resumeReview.current = true;
                goToPage(0);
                setOrder(event.target.value);
              }}>
                <option value="oldest">最早优先</option>
                <option value="newest">最新优先</option>
              </select>
            </label>
            {pages > 1 && (
              <select aria-label="跳转审核页" value={page} disabled={saving} onChange={(event) => {
                resumeReview.current = true;
                goToPage(Number(event.target.value));
              }}>
                {Array.from({ length: pages }, (_, i) => (
                  <option key={i} value={i}>第 {i + 1} / {pages} 页</option>
                ))}
              </select>
            )}
            <label className="task-agent-evaluation__filter">
              <input type="checkbox" checked={pendingOnly} disabled={saving} onChange={(event) => {
                goToPage(0);
                setPendingOnly(event.target.checked);
              }} />
              只看待审核或待判定
            </label>
          </div>
          <p className="dispatch-dev__hint">
            {source !== 'all' && '全部来源 · '}
            {(['unreviewed', 'undetermined', 'misleading'] as const).map(key => (
              <button key={key} className="task-agent-evaluation__drill-link" type="button" aria-expanded={reviewGroup === key}
                onClick={() => setReviewGroup(reviewGroup === key ? null : key)}>
                {drillLabels[key]} {data.counts[key]} 张
              </button>
            ))}
          </p>
          {reviewGroup && <DrillList key={reviewGroup} kind={reviewGroup} period={period} total={data.counts[reviewGroup]}
            close={() => setReviewGroup(null)} />}
          {data.items.length === 0 && (
            <div className="dispatch-dev__empty">
              <p>{pendingOnly ? '当前范围内没有待审核或待判定的工单' : '当前范围内没有符合条件的工单'}</p>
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
          {selected && <div className="task-agent-evaluation__workbench" ref={workbench}>
            <div className="task-agent-evaluation__sidebar">
              <ul className="task-agent-evaluation__list task-agent-evaluation__queue" aria-label="审核工单列表">
                {data.items.map((ticket, index) => (
                  <li key={ticket.task_id}>
                    <button className="dispatch-dev__btn dispatch-dev__btn--ghost" type="button" disabled={saving}
                      aria-pressed={index === selectedIndex} onClick={() => {
                        setSelection(index);
                        workbench.current?.scrollIntoView?.({ block: 'nearest' });
                      }}>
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
            <TaskAgentTicketReview key={selected.comment_id} ticket={selected} labels={reviewLabels}
              onSaved={afterSave} onSavingChange={setSaving} />
          </div>}
        </section>
      )}
    </div>
  );
}
