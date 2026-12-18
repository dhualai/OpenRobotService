// AI 检视台账：按 UTC+8 自然周展示 PR 检视覆盖、红档意见与人工判定。
// 口径：快筛触发率 = 有 AI Review run（含历史哨兵）的 PR / PR 数；
// 采纳率 = 采纳 /（采纳 + 不予采纳），待判定不计入；点击 ✅/❌ 会回写 PR 评论并落库。
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Loading, Toast } from 'tdesign-mobile-react';
import ReactECharts from '@/shared/components/ReactECharts';
import {
  PERM_AI_REVIEW_LEDGER, getAiReviewLedger, setAiReviewVerdict,
  type LedgerData, type LedgerItem, type LedgerMetrics, type LedgerPR, type LedgerVerdict,
} from '@/api/aiReviewLedger';
import './AiReviewLedgerPage.css';

export { PERM_AI_REVIEW_LEDGER };

type LevelFilter = 'all' | '快筛' | 'AI';
type JudgeFilter = 'all' | 'pending' | 'judged';

/** 不予采纳快捷模板：点击填入原因输入框（可继续修改），再次点击清空。 */
const REJECT_TEMPLATES = [
  '误报：规则/环境不适用，该场景不会触发',
  '报对但不改：快筛意见正确，但本次改动明确需要修改对应源文件，需要放行',
] as const;

function shortWeek(week: string) {
  return week.slice(5);
}

function formatTime(iso: string | null | undefined) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

function stateLabel(state: string) {
  const s = (state || '').toUpperCase();
  if (s === 'MERGED') return '已合并';
  if (s === 'OPEN') return '开放中';
  if (s === 'CLOSED') return '已关闭';
  return state || '未知';
}

function computeMetrics(prs: LedgerPR[]): LedgerMetrics {
  const total = prs.length;
  const covered = prs.filter((p) => p.quick_triggered).length;
  const deep = prs.filter((p) => p.deep_review).length;
  const items = prs.flatMap((p) => p.items);
  const quickItems = items.filter((it) => it.level === '快筛').length;
  const adopt = items.filter((it) => it.verdict === 'adopt').length;
  const reject = items.filter((it) => it.verdict === 'reject').length;
  const judged = adopt + reject;
  return {
    prs: total,
    covered,
    coverage_rate: total ? Math.round((covered / total) * 1000) / 10 : null,
    deep,
    items: items.length,
    quick_items: quickItems,
    ai_items: items.length - quickItems,
    judged,
    adopt,
    reject,
    pending: items.length - judged,
    adopt_rate: judged ? Math.round((adopt / judged) * 1000) / 10 : null,
    gap_prs: prs.filter((p) => !p.quick_triggered).map((p) => p.pr),
  };
}

export default function AiReviewLedgerPage() {
  const [period, setPeriod] = useState('current');
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState<LedgerData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [filterLevel, setFilterLevel] = useState<LevelFilter>('all');
  const [filterJudge, setFilterJudge] = useState<JudgeFilter>('all');
  const [keyword, setKeyword] = useState('');
  const [savingId, setSavingId] = useState<number | null>(null);
  const [rejectFor, setRejectFor] = useState<number | null>(null);
  const [rejectReason, setRejectReason] = useState('');

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    const params = period === 'all'
      ? { scope: 'all' as const }
      : period === 'current'
        ? { scope: 'week' as const }
        : { scope: 'week' as const, week: period };
    getAiReviewLedger(params)
      .then((res) => { if (active) setData(res); })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : '加载台账失败');
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [period, refresh]);

  const prs = data?.prs ?? [];
  const metrics = data?.metrics;

  const applyLocalVerdict = useCallback((itemId: number, updated: LedgerItem) => {
    setData((prev) => {
      if (!prev) return prev;
      const nextPrs = prev.prs.map((pr) => ({
        ...pr,
        items: pr.items.map((it) => (it.id === itemId ? updated : it)),
      }));
      return { ...prev, prs: nextPrs, metrics: computeMetrics(nextPrs) };
    });
  }, []);

  const submitVerdict = useCallback(async (item: LedgerItem, verdict: LedgerVerdict, reason = '') => {
    if (savingId != null) return;
    setSavingId(item.id);
    try {
      const updated = await setAiReviewVerdict(item.id, verdict, reason);
      applyLocalVerdict(item.id, updated);
      setRejectFor(null);
      setRejectReason('');
      Toast({
        message: verdict === 'adopt' ? '已采纳并回写 PR 评论' : '已标为不予采纳并回写 PR 评论',
        theme: 'success',
      });
    } catch (err) {
      Toast({
        message: `回写失败：${err instanceof Error ? err.message : '未知错误'}`,
        theme: 'error',
      });
    } finally {
      setSavingId(null);
    }
  }, [applyLocalVerdict, savingId]);

  const filteredPrs = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    const itemFilterActive = filterLevel !== 'all' || filterJudge !== 'all';
    const result: LedgerPR[] = [];
    for (const pr of prs) {
      const prText = `#${pr.pr} ${pr.title} ${pr.author} ${pr.head_branch}`.toLowerCase();
      const prMatch = !kw || prText.includes(kw);
      const items = pr.items.filter((it) => {
        if (filterLevel !== 'all' && it.level !== filterLevel) return false;
        if (filterJudge === 'pending' && it.verdict) return false;
        if (filterJudge === 'judged' && !it.verdict) return false;
        if (!kw || prMatch) return true;
        return `${it.location} ${it.desc} ${it.verdict_reason ?? ''}`.toLowerCase().includes(kw);
      });
      if (itemFilterActive && items.length === 0) continue;
      if (kw && !prMatch && items.length === 0) continue;
      result.push({ ...pr, items });
    }
    return result;
  }, [prs, filterLevel, filterJudge, keyword]);

  const trend = useMemo(() => data?.trend ?? [], [data?.trend]);
  const chartOption = useMemo(() => ({
    tooltip: { trigger: 'axis', confine: true },
    legend: {
      top: 0, left: 0, itemWidth: 12, itemHeight: 8,
      textStyle: { fontSize: 11, color: '#666b6d' },
    },
    grid: { left: 4, right: 4, top: 34, bottom: 0, containLabel: true },
    xAxis: {
      type: 'category',
      data: trend.map((t) => shortWeek(t.week_start)),
      axisTick: { show: false },
      axisLine: { lineStyle: { color: '#e8eaea' } },
      axisLabel: { color: '#888d8f', fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value', minInterval: 1,
        splitLine: { lineStyle: { color: '#f0f2f2' } },
        axisLabel: { color: '#888d8f', fontSize: 11 },
      },
      {
        type: 'value', min: 0, max: 100,
        splitLine: { show: false },
        axisLabel: { color: '#888d8f', fontSize: 11, formatter: '{value}%' },
      },
    ],
    series: [
      {
        name: 'PR 数', type: 'bar', barMaxWidth: 16,
        data: trend.map((t) => t.prs),
        itemStyle: { color: '#3697c3', borderRadius: [3, 3, 0, 0] },
      },
      {
        name: '红档意见', type: 'bar', barMaxWidth: 16,
        data: trend.map((t) => t.items),
        itemStyle: { color: '#9fd0e6', borderRadius: [3, 3, 0, 0] },
      },
      {
        name: '采纳率', type: 'line', yAxisIndex: 1, smooth: true,
        connectNulls: false, symbolSize: 6,
        data: trend.map((t) => t.adopt_rate),
        itemStyle: { color: '#e6a23c' },
        lineStyle: { color: '#e6a23c', width: 2 },
      },
    ],
  }), [trend]);

  const activeWeek = data?.week_start ?? '';
  const weekPills = data?.available_weeks ?? [];

  return (
    <div className="airv">
      <div className="airv__header">
        <div>
          <div className="airv__title">AI 检视台账</div>
          <div className="airv__subtitle">
            按 UTC+8 自然周汇总 PR 检视覆盖、红档意见与采纳判定；点击 ✅/❌ 会回写 PR 评论并入库。
          </div>
        </div>
        <div className="airv__header-right">
          <span className="airv__updated">
            数据截至 {formatTime(data?.meta.updated_at)}{data?.meta.total_prs != null ? ` · 累计 ${data.meta.total_prs} 个 PR` : ''}
          </span>
          <button type="button" className="airv__refresh" onClick={() => setRefresh((n) => n + 1)} disabled={loading}>
            刷新
          </button>
        </div>
      </div>

      <div className="airv__pills" role="tablist" aria-label="统计周期">
        <button
          type="button"
          className={`airv__pill${period === 'all' ? ' is-on' : ''}`}
          onClick={() => setPeriod('all')}
        >
          全部累计
        </button>
        {weekPills.map((w) => (
          <button
            key={w}
            type="button"
            className={`airv__pill${(period === w || (period === 'current' && w === activeWeek)) ? ' is-on' : ''}`}
            onClick={() => setPeriod(w)}
          >
            {shortWeek(w)} 周{w === data?.current_week_start ? '（本周）' : ''}
          </button>
        ))}
      </div>

      {loading && !data && <div className="airv__empty"><Loading text="加载中..." /></div>}
      {error && !loading && (
        <div className="airv__error">
          加载失败：{error}
          <button type="button" className="airv__refresh" onClick={() => setRefresh((n) => n + 1)}>重试</button>
        </div>
      )}

      {data && (
        <>
          {metrics && (
            <div className="airv__metrics">
              <div className="airv__metric">
                <span className="airv__metric-label">PR 数</span>
                <strong className="airv__metric-value">{metrics.prs}</strong>
                <span className="airv__metric-sub">
                  快筛触发 {metrics.covered}/{metrics.prs}
                  {metrics.coverage_rate != null ? ` · ${metrics.coverage_rate}%` : ''}
                </span>
                {metrics.gap_prs.length > 0 && (
                  <span className="airv__metric-warn">
                    未触发：{metrics.gap_prs.map((n) => `#${n}`).join('、')}
                  </span>
                )}
              </div>
              <div className="airv__metric">
                <span className="airv__metric-label">深度检视</span>
                <strong className="airv__metric-value">{metrics.deep}</strong>
                <span className="airv__metric-sub">存在深度报告评论的 PR</span>
              </div>
              <div className="airv__metric">
                <span className="airv__metric-label">红档意见</span>
                <strong className="airv__metric-value">{metrics.items}</strong>
                <span className="airv__metric-sub">快筛 {metrics.quick_items} · AI {metrics.ai_items}</span>
              </div>
              <div className="airv__metric">
                <span className="airv__metric-label">已判定</span>
                <strong className="airv__metric-value">{metrics.judged}</strong>
                <span className="airv__metric-sub">待判定 {metrics.pending}</span>
              </div>
              <div className="airv__metric">
                <span className="airv__metric-label">采纳率</span>
                <strong className="airv__metric-value">
                  {metrics.adopt_rate != null ? `${metrics.adopt_rate}%` : '—'}
                </strong>
                <span className="airv__metric-sub">采纳 {metrics.adopt} · 不予采纳 {metrics.reject}</span>
              </div>
            </div>
          )}

          {trend.length > 0 && (
            <section className="airv__card">
              <div className="airv__card-head">
                <span className="airv__card-title">周趋势</span>
                <span className="airv__card-note">PR 数 / 红档意见 / 采纳率（右轴）</span>
              </div>
              <div className="airv__chart">
                <ReactECharts option={chartOption} style={{ height: 220, width: '100%' }} notMerge />
              </div>
            </section>
          )}

          <section className="airv__card">
            <div className="airv__card-head airv__filters">
              <div className="airv__filter-group" role="group" aria-label="检视层筛选">
                {(['all', '快筛', 'AI'] as const).map((lv) => (
                  <button
                    key={lv}
                    type="button"
                    className={`airv__filter${filterLevel === lv ? ' is-on' : ''}`}
                    onClick={() => setFilterLevel(lv)}
                  >
                    {lv === 'all' ? '全部层' : lv}
                  </button>
                ))}
              </div>
              <div className="airv__filter-group" role="group" aria-label="判定筛选">
                {([['all', '全部判定'], ['pending', '待判定'], ['judged', '已判定']] as const).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    className={`airv__filter${filterJudge === val ? ' is-on' : ''}`}
                    onClick={() => setFilterJudge(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <input
                className="airv__search"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索 PR / 作者 / 文件 / 意见…"
                aria-label="搜索台账"
              />
            </div>

            {filteredPrs.length === 0 ? (
              <div className="airv__empty">
                {prs.length === 0
                  ? '该周期暂无台账数据：先运行 ledger.py --weeks N --push <backend>/api/admin/ai-review/ingest 推送'
                  : '没有符合筛选条件的 PR'}
              </div>
            ) : (
              <div className="airv__prs">
                {filteredPrs.map((pr) => (
                  <article key={pr.pr} className="airv__pr">
                    <div className="airv__pr-head">
                      <div className="airv__pr-main">
                        <a
                          className="airv__pr-num"
                          href={pr.url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          #{pr.pr}
                        </a>
                        <a
                          className="airv__pr-title"
                          href={pr.url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {pr.title || '（无标题）'}
                        </a>
                      </div>
                      <div className="airv__pr-tags">
                        <span className={`airv__tag${pr.quick_triggered ? '' : ' is-warn'}`}>
                          {pr.quick_triggered ? '快筛已触发' : '未触发快筛'}
                        </span>
                        {pr.deep_review && <span className="airv__tag is-blue">深度检视</span>}
                        <span className="airv__tag is-plain">{stateLabel(pr.state)}</span>
                      </div>
                    </div>
                    <div className="airv__pr-meta">
                      <span>@{pr.author}</span>
                      <span>{shortWeek(pr.week_start)} 周</span>
                      <span>创建 {formatTime(pr.created_at)}</span>
                      {pr.runs > 0 && <span>runs {pr.runs}</span>}
                      {pr.review_layer && <span>评论层 {pr.review_layer === 'deep' ? '深度' : '快筛'}</span>}
                    </div>

                    {pr.items.length === 0 ? (
                      <div className="airv__pr-clean">无红档意见</div>
                    ) : (
                      <ul className="airv__items">
                        {pr.items.map((it) => {
                          const link = it.comment_url || pr.comment_url || pr.url;
                          const saving = savingId === it.id;
                          return (
                            <li key={it.id} className="airv__item">
                              <div className="airv__item-main">
                                <div className="airv__item-top">
                                  <span className={`airv__level${it.level === '快筛' ? ' is-quick' : ' is-ai'}`}>{it.level}</span>
                                  <a
                                    className="airv__loc"
                                    href={link}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    title="打开 PR 评论定位原处"
                                  >
                                    {it.location}
                                  </a>
                                </div>
                                <div className="airv__desc">{it.desc}</div>
                                {it.verdict && (
                                  <div className="airv__verdict-line">
                                    <span
                                      data-testid={`verdict-state-${it.id}`}
                                      className={`airv__verdict${it.verdict === 'adopt' ? ' is-adopt' : ' is-reject'}`}
                                    >
                                      {it.verdict === 'adopt' ? '✅ 采纳' : '❌ 不予采纳'}
                                    </span>
                                    {it.verdict_by && <span className="airv__verdict-by">@{it.verdict_by}</span>}
                                    {it.verdict_reason && <span className="airv__verdict-reason">{it.verdict_reason}</span>}
                                  </div>
                                )}
                              </div>
                              <div className="airv__item-actions">
                                <button
                                  type="button"
                                  data-testid={`verdict-adopt-${it.id}`}
                                  className={`airv__judge-btn${it.verdict === 'adopt' ? ' is-on' : ''}`}
                                  disabled={saving}
                                  onClick={() => void submitVerdict(it, 'adopt')}
                                  aria-label={`采纳 #${pr.pr} ${it.location}`}
                                  title="采纳并回写 PR 评论"
                                >
                                  ✅ 采纳
                                </button>
                                <button
                                  type="button"
                                  data-testid={`verdict-reject-${it.id}`}
                                  className={`airv__judge-btn is-reject${it.verdict === 'reject' ? ' is-on' : ''}`}
                                  disabled={saving}
                                  onClick={() => {
                                    if (rejectFor === it.id) {
                                      setRejectFor(null);
                                      setRejectReason('');
                                    } else {
                                      setRejectFor(it.id);
                                      setRejectReason(it.verdict_reason ?? '');
                                    }
                                  }}
                                  aria-label={`不予采纳 #${pr.pr} ${it.location}`}
                                  title="不予采纳（需填写原因）并回写 PR 评论"
                                >
                                  ❌ 不予采纳
                                </button>
                              </div>
                              {rejectFor === it.id && (
                                <div className="airv__reject-box">
                                  <div className="airv__templates" role="group" aria-label="不予采纳快捷模板">
                                    {REJECT_TEMPLATES.map((tpl) => (
                                      <button
                                        key={tpl}
                                        type="button"
                                        className={`airv__template${rejectReason === tpl ? ' is-on' : ''}`}
                                        aria-pressed={rejectReason === tpl}
                                        onClick={() => setRejectReason((prev) => (prev === tpl ? '' : tpl))}
                                      >
                                        {tpl}
                                      </button>
                                    ))}
                                  </div>
                                  <input
                                    className="airv__reject-input"
                                    value={rejectReason}
                                    onChange={(e) => setRejectReason(e.target.value)}
                                    placeholder="不予采纳原因（必填，可点上方模板或手工填写）"
                                    aria-label="不予采纳原因"
                                    autoFocus
                                    onKeyDown={(e) => {
                                      if (e.key === 'Enter' && rejectReason.trim() && !saving) {
                                        void submitVerdict(it, 'reject', rejectReason.trim());
                                      }
                                    }}
                                  />
                                  <button
                                    type="button"
                                    className="airv__judge-btn is-reject is-on"
                                    disabled={saving || !rejectReason.trim()}
                                    onClick={() => void submitVerdict(it, 'reject', rejectReason.trim())}
                                  >
                                    确认不予采纳
                                  </button>
                                  <button
                                    type="button"
                                    className="airv__judge-btn"
                                    onClick={() => { setRejectFor(null); setRejectReason(''); }}
                                  >
                                    取消
                                  </button>
                                </div>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </article>
                ))}
              </div>
            )}
          </section>

          <section className="airv__foot">
            <div><strong>口径</strong>：自然周按 UTC+8 周一 00:00 分界，PR 以创建时间归周；快筛触发率 = 有 AI Review run（含历史哨兵）的 PR / PR 数；深度检视 = 存在 ors-ai-review:report 报告评论；红档意见来自最新 sticky 报告或快筛评论；采纳率 = 采纳 /（采纳 + 不予采纳），待判定不计入。</div>
            <div><strong>判定</strong>：以 PR 评论行尾 ✅/❌ 标记为准；本页点击先回写评论再落库，AI 重新检视覆盖评论后旧标记失效，需按新报告重判。</div>
            <div><strong>来源</strong>：.github/ai-review/scripts/ledger.py 生成并通过 ingest 接口推送；判定回写依赖后端 AI_REVIEW_GITHUB_TOKEN 与仓库写权限。</div>
          </section>
        </>
      )}
    </div>
  );
}
