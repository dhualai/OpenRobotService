// 工单数据看板 —— 工单相关的四张数据看板（2026-10-07 用户口径，从后台管理首页拆出）：
//   ① 工单监测     —— 状态分组环图 + 图例（图例可点，下钻 /admin/dashboard/tickets/:key）
//   ② 工单类型分布 —— 类型环图（百分比标在扇区上）+ 各类型平均完单耗时条形图 + 颜色图例
//   ③ 接单人响应时间 —— 响应时间分桶环图（处理人第一次点开工单耗时 - 新建时间）
//   ④ 提单人公司/部门分布 —— 按提单人公司/部门归组的工单数量环图（公司下拉：不选=按公司，选=按该公司部门）
// 入口：后台管理首页「工单数据看板」小节右侧「其他数据统计」→ /admin/ticket-dashboard。
// 数据走 /dashboard/summary-all 聚合接口，与首页共用 dashboardCache
// （先渲染上次快照、返回后覆盖刷新）；②③④ 沿用原首页权限（frontend:admin:other:show），① 所有人可见。
//
// 时间窗口（2026-12 需求）：顶部「全部 / 日 / 周 / 月 / 季 / 年」分段切换。
//   「全部」= 原有全量口径（上面的 summary-all）；其余粒度走 /dashboard/tickets/period-stats。
//   时间筛选（粒度 + 时间窗 + 前后翻页）只作用于趋势图：趋势图横坐标 = 窗口内各期，
//   窗口多大就显示多少期；四张环图/条形图保持全量口径不变（不随筛选变化）。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Navbar } from 'tdesign-mobile-react';
import { useNavigate } from 'react-router-dom';
import { getTicketStatusCount, TICKET_STATUS_LIST } from '@/shared/constants/dashboard';
import {
  fetchDashboardSummaryAll, fetchTicketCreatorOrgAnalysis, fetchTicketPeriodStats,
  type TicketSummary, type TicketSourceAnalysis, type TicketResponseTime, type TicketAvgCloseTime,
  type TicketCreatorOrgAnalysis, type TicketPeriodStats, type TicketAgingAnalysis,
} from '@/api/dashboard';
import { TICKET_TYPE_DISPLAY_MAP } from '@/shared/constants/ticket';
import { MacDonut, MacLegend, macTone } from '@/shared/components/macaronBits';
import { MacChevronRight } from '@/shared/components/macaronIcons';
import { navigateInWechat } from '@/shared/utils/wechatJsSdk';
import { useAuthStore, PERMISSION_VIEW_ALL } from '@/stores/auth';
import QuestionModuleCard from './QuestionModuleCard';
import TicketTrendChart from './TicketTrendChart';
import {
  DEFAULT_WINDOW_SIZE, GRANULARITY_OPTIONS, MAX_WINDOW_SIZE, WINDOW_SIZE_OPTIONS, clampWindowSize,
  shiftWindowAnchor, todayIso, windowSizeLabel, windowSizeUnit, type DashboardGranularity,
} from './ticketPeriod';
import {
  buildDashboardFilterKey, loadDashboardCache, saveDashboardCache,
} from '@/stores/dashboardCache';

// 粒度分段 + 时间窗大小（自定义输入/快捷预设） + 周期导航（‹ 标题 ›，回到本期）
function PeriodBar({
  granularity, onGranularityChange, title, loading, error,
  canGoNext, isCurrent, onPrev, onNext, onReset,
  windowSize, onWindowSizeChange,
}: {
  granularity: DashboardGranularity;
  onGranularityChange: (g: DashboardGranularity) => void;
  title: string;
  loading: boolean;
  error: boolean;
  canGoNext: boolean;
  isCurrent: boolean;
  onPrev: () => void;
  onNext: () => void;
  onReset: () => void;
  /** 当前时间窗大小（周期数），1=单周期；「全部」粒度不展示 */
  windowSize: number;
  onWindowSizeChange: (size: number) => void;
}) {
  // 自定义输入：数字框任意输入（防抖提交），失焦/回车立即提交；外部窗口值变化（切粒度重置/快捷预设）时同步
  const [input, setInput] = useState(String(windowSize));
  const inputTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => { setInput(String(windowSize)); }, [windowSize]);

  const commitInput = (raw: string) => {
    if (granularity === 'all') return; // 「全部」粒度不展示时间窗，无需提交
    const n = Number(raw);
    if (Number.isFinite(n) && n >= 1) {
      onWindowSizeChange(clampWindowSize(granularity, n));
    } else {
      setInput(String(windowSize)); // 非法输入恢复当前窗口值
    }
  };
  const handleInputChange = (raw: string) => {
    setInput(raw);
    if (inputTimer.current) clearTimeout(inputTimer.current);
    inputTimer.current = setTimeout(() => commitInput(raw), 500);
  };
  const handleInputBlur = () => {
    if (inputTimer.current) clearTimeout(inputTimer.current);
    commitInput(input);
  };
  const applyPreset = (size: number) => {
    if (inputTimer.current) clearTimeout(inputTimer.current);
    setInput(String(size));
    onWindowSizeChange(size);
  };

  return (
    <section className="mac-card mac-card--pad mac-period-bar" data-testid="period-bar">
      <div className="mac-period-bar__seg" role="tablist" aria-label="统计周期">
        {GRANULARITY_OPTIONS.map((opt) => (
          <button
            key={opt.key}
            type="button"
            role="tab"
            aria-selected={granularity === opt.key}
            className={`mac-period-bar__btn${granularity === opt.key ? ' is-active' : ''}`}
            onClick={() => onGranularityChange(opt.key)}
          >
            {opt.label}
          </button>
        ))}
      </div>
      {granularity !== 'all' && (
        <div className="mac-period-nav">
          <button type="button" className="mac-period-nav__arrow" aria-label="上一周期" onClick={onPrev}>‹</button>
          <span className="mac-period-nav__title" data-testid="period-title">
            {title || (loading ? '加载中…' : error ? '加载失败' : '')}
            {loading && title && <i className="mac-period-nav__loading">更新中</i>}
          </span>
          <button
            type="button"
            className="mac-period-nav__arrow"
            aria-label="下一周期"
            disabled={!canGoNext}
            onClick={onNext}
          >
            ›
          </button>
          {!isCurrent && (
            <button type="button" className="mac-period-nav__reset" onClick={onReset}>回到本期</button>
          )}
        </div>
      )}
      {granularity !== 'all' && (
        <div className="mac-period-window" role="group" aria-label="时间窗大小">
          <span className="mac-period-window__label">时间窗</span>
          <input
            className="mac-period-window__input"
            type="number"
            min={1}
            max={MAX_WINDOW_SIZE[granularity]}
            value={input}
            aria-label="自定义时间窗大小"
            data-testid="window-size-input"
            title={`1 - ${MAX_WINDOW_SIZE[granularity]} ${windowSizeUnit(granularity)}`}
            onChange={(e) => handleInputChange(e.target.value)}
            onBlur={handleInputBlur}
            onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
          />
          <span className="mac-period-window__unit">{windowSizeUnit(granularity)}</span>
          <span className="mac-period-window__divider" aria-hidden="true" />
          {WINDOW_SIZE_OPTIONS[granularity].map((size) => (
            <button
              key={size}
              type="button"
              aria-pressed={windowSize === size}
              className={`mac-period-window__btn${windowSize === size ? ' is-active' : ''}`}
              onClick={() => applyPreset(size)}
            >
              {windowSizeLabel(granularity, size)}
            </button>
          ))}
        </div>
      )}
      {granularity !== 'all' && (
        <div className="mac-period-bar__hint">
          时间窗可自定义 · 同比 = 对比去年同期同起止（上限 {MAX_WINDOW_SIZE[granularity]} {windowSizeUnit(granularity)}）
        </div>
      )}
    </section>
  );
}

// 公司下拉「除智能规划研究院」哨兵值：选中后按公司归组但剔除该部门提单人的工单（与公司选项互斥）
export const EXCLUDE_ZHINENG = '__exclude_zhineng__';
const EXCLUDE_ZHINENG_LABEL = '智能规划研究院';

// 工单分布类卡片：类型分布按固定色阶（同类颜色稳定），响应时间按 快到慢 递进取色
const SOURCE_TONES = ['blue-1', 'blue-2', 'blue-3', 'blue-4', 'blue-5'];
const TYPE_TONE_ORDER = ['bug', 'feature', 'support', 'problem', 'other'];
// 接单人响应时间分桶 tone：越快越深（blue-1 最快 → blue-4 最慢「其他」）
const RESPONSE_TONE_MAP: Record<string, string> = {
  within_15m: 'blue-1',
  within_1h: 'blue-2',
  within_4h: 'blue-3',
  other: 'blue-4',
};

// 提单人组织分布 tone：组织按工单数排序循环取 status 蓝阶（与全页同族蓝、亮度等距拉开），
// 「其他/未分配公司/未分配部门」归灰色，与真实组织区分
const ORG_TONES = ['status-1', 'status-2', 'status-3', 'status-4', 'status-5', 'status-6'];
const GRAY_ORG_LABELS = new Set(['其他', '未分配公司', '未分配部门']);
function orgTone(label: string, index: number): string {
  return GRAY_ORG_LABELS.has(label)
    ? 'gray'
    : ORG_TONES[index % ORG_TONES.length];
}

// 工单账龄分桶 tone：账龄越长越警示（浅蓝 → 深蓝 → 橙 → 红），与「越快越深」的响应时间取色反向
const AGING_TONE_MAP: Record<string, string> = {
  within_3d: 'blue-5',
  within_7d: 'blue-4',
  within_14d: 'blue-3',
  within_30d: 'status-3',
  over_30d: 'status-6',
};

// 工单类型 → 固定色阶（环图扇区 / 条形图 / 下方颜色图例共用，同类颜色稳定）
function typeTone(key: string): string {
  return TYPE_TONE_ORDER.includes(key)
    ? SOURCE_TONES[TYPE_TONE_ORDER.indexOf(key)]
    : 'gray';
}

// 同比堆叠柱多色相调色板（马卡龙柔和色）：工单类型分布 / 提单人公司分布两张趋势图
// 的堆叠段用不同色相区分，不能同色系；「其他/未分配」仍归灰，与环图口径一致
const STACK_TONES = ['#3697c3', '#45b8a8', '#f0a25e', '#a58ad8', '#e88fa7', '#96bf60', '#e6c34d', '#dd8a6c'];
const STACK_GRAY = '#888d8f';
// 组织堆叠段颜色：按接口返回顺序循环取色相（灰色特例同 orgTone）
function stackOrgColor(label: string, index: number): string {
  return GRAY_ORG_LABELS.has(label)
    ? STACK_GRAY
    : STACK_TONES[index % STACK_TONES.length];
}

// 工单分布类卡片：环形图 + 可选图例的组合块（环图中心=总数，图例含百分比/数量）
function SourceDonut({
  title,
  items,
  centerLabel = '工单数',
  showLegend = true,
  header,
}: {
  title: string;
  items: { label: string; value: number; tone: string; extra?: ReactNode }[];
  centerLabel?: string;
  /** 是否渲染右侧图例（百分比/数量）；类型分布图百分比标在下方颜色图例行，省略侧图例 */
  showLegend?: boolean;
  /** 标题下附加内容（周期模式的本期/去年同期对照行） */
  header?: ReactNode;
}) {
  const total = items.reduce((s, i) => s + i.value, 0);
  return (
    <div className="mac-source-block">
      <h4 className="mac-source-block__title">{title}</h4>
      {header}
      <div className="mac-source-block__body">
        <MacDonut
          segments={items.map((i) => ({ value: i.value, tone: i.tone }))}
          centerValue={total}
          centerLabel={centerLabel}
        />
        {showLegend && (
          <MacLegend
            items={items.map((i) => ({
              key: i.label,
              label: i.label,
              value: i.value,
              tone: i.tone,
              percent: total > 0 ? Math.round((i.value / total) * 100) : 0,
              extra: i.extra,
            }))}
          />
        )}
      </div>
    </div>
  );
}

// 秒 → 人类可读耗时：<1h 分钟、<24h 小时、否则天（保留 1 位小数）
function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds}秒`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}分钟`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}小时`;
  return `${Math.round((seconds / 86400) * 10) / 10}天`;
}

// 各类型平均完单耗时：横向条形图（长度按最大耗时等比缩放，右侧标注格式化耗时）
function AvgCloseBars({
  title,
  items,
}: {
  title: string;
  items: { label: string; value: number; tone: string }[];
}) {
  const max = Math.max(...items.map((i) => i.value), 1);
  return (
    <div className="mac-source-block">
      <h4 className="mac-source-block__title">{title}</h4>
      {items.length === 0 ? (
        <div style={{ padding: '28px 0', textAlign: 'center', fontSize: 12, color: 'var(--mac-muted-fg)' }}>
          暂无已关闭工单
        </div>
      ) : (
        <div>
          {items.map((it) => (
            <div key={it.label} className="mac-avgclose-bar">
              <span className="mac-avgclose-bar__label">{it.label}</span>
              <span className="mac-avgclose-bar__track">
                <span
                  className="mac-avgclose-bar__fill"
                  style={{
                    width: `${Math.max((it.value / max) * 100, 2)}%`,
                    background: macTone(it.tone),
                  }}
                />
              </span>
              <span className="mac-avgclose-bar__val">{formatDuration(it.value)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function TicketDashboard() {
  const navigate = useNavigate();
  const { hasPermission, projectIds, username } = useAuthStore();
  // 与首页同口径：②③ 两张分布图只对有后台「其他」入口权限的人展示
  const canAccessAdminEntries = hasPermission('frontend:admin:other:show');
  // 拥有此权限的用户不受「仅看自己关联项目」限制，可查看全部项目和工单
  const canViewAll = hasPermission(PERMISSION_VIEW_ALL);
  // stale-while-revalidate：优先用上次缓存的看板数据立即渲染图表（与首页共用缓存），
  // 本次 summary-all 返回后覆盖刷新；换账号/口径变化/过期则回退空态
  const filterKey = useMemo(
    () => buildDashboardFilterKey(canViewAll, projectIds ?? []),
    [canViewAll, projectIds],
  );
  const cachedRef = useRef(
    loadDashboardCache(username ?? '', filterKey)?.data ?? null,
  );
  const [ticketSummary, setTicketSummary] = useState<TicketSummary | null>(cachedRef.current?.tickets ?? null);
  const [sourceAnalysis, setSourceAnalysis] = useState<TicketSourceAnalysis | null>(cachedRef.current?.source ?? null);
  const [responseTime, setResponseTime] = useState<TicketResponseTime | null>(cachedRef.current?.response_time ?? null);
  const [avgCloseTime, setAvgCloseTime] = useState<TicketAvgCloseTime | null>(cachedRef.current?.avg_close_time ?? null);
  const [ticketAging, setTicketAging] = useState<TicketAgingAnalysis | null>(cachedRef.current?.aging ?? null);
  // ④ 提单人公司/部门分布：独立于 summary-all 拉取（公司下拉切换维度需单独重拉，不进聚合缓存）
  const [orgAnalysis, setOrgAnalysis] = useState<TicketCreatorOrgAnalysis | null>(null);
  const [orgCompanyId, setOrgCompanyId] = useState<string>('');

  const loadAll = useCallback(async () => {
    // canViewAll 时不传 projectIds（后端不过滤，返回全部）；否则仅统计当前用户关联项目
    const filterIds = canViewAll ? undefined : projectIds;
    fetchDashboardSummaryAll(filterIds)
      .then((all) => {
        setTicketSummary(all.tickets);
        setSourceAnalysis(all.source);
        setResponseTime(all.response_time);
        setAvgCloseTime(all.avg_close_time);
        setTicketAging(all.aging);
        saveDashboardCache(username ?? '', buildDashboardFilterKey(canViewAll, projectIds ?? []), all);
      })
      .catch(() => {
        // 接口失败保持当前（缓存/空态）展示，不打断页面
      });
  }, [projectIds, canViewAll, username]);

  useEffect(() => { loadAll(); }, [loadAll]);

  const loadOrg = useCallback(async () => {
    // 口径与全页一致：canViewAll 时不传 projectIds；orgCompanyId 空=按公司，非空=按该公司部门；
    // 哨兵值「除智能规划研究院」→ 剔除该部门提单人，仍按公司归组
    const filterIds = canViewAll ? undefined : projectIds;
    const excludeDept = orgCompanyId === EXCLUDE_ZHINENG ? EXCLUDE_ZHINENG_LABEL : undefined;
    const companyId = orgCompanyId && !excludeDept ? orgCompanyId : undefined;
    fetchTicketCreatorOrgAnalysis(filterIds, companyId, excludeDept)
      .then(setOrgAnalysis)
      .catch(() => {
        // 接口失败保持当前展示，不打断页面
      });
  }, [projectIds, canViewAll, orgCompanyId]);

  useEffect(() => { loadOrg(); }, [loadOrg]);

  // ===== 限定时间窗（日/周/月/季/年）+ 同比 =====
  // 'all' 维持原有全量口径，不请求 period-stats；其余粒度按 anchor 所在周期往前 window_size 个周期拉取。
  // 切粒度/窗口/翻页期间沿用上一次结果继续显示（带「更新中」提示），请求序号防乱序覆盖。
  const [granularity, setGranularity] = useState<DashboardGranularity>('all');
  const [anchor, setAnchor] = useState<string>(() => todayIso());
  // 时间窗大小（周期数）：默认 10 期（用户口径）；切粒度时重置为默认值
  const [windowSize, setWindowSize] = useState<number>(DEFAULT_WINDOW_SIZE);
  const [periodStats, setPeriodStats] = useState<TicketPeriodStats | null>(null);
  const [periodLoading, setPeriodLoading] = useState(false);
  const [periodError, setPeriodError] = useState(false);
  const periodSeq = useRef(0);
  const isPeriodMode = granularity !== 'all';

  const handleGranularityChange = useCallback((g: DashboardGranularity) => {
    setGranularity(g);
    setWindowSize(DEFAULT_WINDOW_SIZE);
  }, []);

  useEffect(() => {
    if (granularity === 'all') return;
    const seq = ++periodSeq.current;
    setPeriodLoading(true);
    setPeriodError(false);
    const filterIds = canViewAll ? undefined : projectIds;
    const excludeDept = orgCompanyId === EXCLUDE_ZHINENG ? EXCLUDE_ZHINENG_LABEL : undefined;
    const companyId = orgCompanyId && !excludeDept ? orgCompanyId : undefined;
    fetchTicketPeriodStats(granularity, anchor, windowSize, filterIds, companyId, excludeDept)
      .then((data) => {
        if (seq !== periodSeq.current) return;
        setPeriodStats(data);
      })
      .catch(() => {
        if (seq !== periodSeq.current) return;
        setPeriodError(true);
      })
      .finally(() => {
        if (seq === periodSeq.current) setPeriodLoading(false);
      });
  }, [granularity, anchor, windowSize, projectIds, canViewAll, orgCompanyId]);

  // 周期模式下仅趋势图用窗口内各期数据（period.trend）；结果粒度与当前选择不一致（刚切换还没回来）时趋势图按空态隐藏
  const period = isPeriodMode && periodStats && periodStats.granularity === granularity ? periodStats : null;
  // 四张环图/条形图保持全量口径：时间筛选（粒度/窗口/翻页）只影响趋势图
  const shownTickets = ticketSummary;
  const shownSource = sourceAnalysis;
  const shownAvgClose = avgCloseTime;
  const shownResponse = responseTime;
  const shownOrg = orgAnalysis;
  const orgTotal = (shownOrg?.by_org ?? []).reduce((s, o) => s + o.count, 0);
  const typeLabels = useMemo(
    () => Object.fromEntries((period?.trend.source.keys ?? []).map((k) => [k, TICKET_TYPE_DISPLAY_MAP[k] ?? k])),
    [period],
  );
  // 堆叠柱颜色：类型按固定顺序取色相（同类颜色稳定），组织按接口顺序循环取色相
  const typeColors = useMemo(
    () => Object.fromEntries(
      (period?.trend.source.keys ?? []).map((k) => [
        k,
        TYPE_TONE_ORDER.includes(k) ? STACK_TONES[TYPE_TONE_ORDER.indexOf(k)] : STACK_GRAY,
      ]),
    ),
    [period],
  );
  const orgColors = useMemo(
    () => Object.fromEntries(
      (period?.trend.creator_org.keys ?? []).map((k, i) => [k, stackOrgColor(k, i)]),
    ),
    [period],
  );
  const formatMinutes = useCallback((v: number) => formatDuration(Math.round(v * 60)), []);

  // 下一周期：本期窗口已经覆盖今天则不能再往后翻（end 不含，> 今天即含今天）
  const today = todayIso();
  const canGoNext = !!period && period.window.end <= today;
  const isCurrentPeriod = !period || (period.window.start <= today && period.window.end > today);
  const shiftPeriod = (delta: number) => {
    if (granularity === 'all') return;
    // 翻页按整个时间窗长度平移（如 7 天窗口 ‹ 往前 7 天）
    setAnchor((a) => shiftWindowAnchor(granularity, a, windowSize, delta));
  };

  return (
    <div>
      <Navbar title="工单数据看板" leftArrow onLeftClick={() => navigate(-1)} fixed />
      <div style={{ padding: '16px 16px 32px', paddingTop: 64 }}>
        <PeriodBar
          granularity={granularity}
          onGranularityChange={handleGranularityChange}
          title={period?.window.title ?? ''}
          loading={periodLoading}
          error={periodError}
          canGoNext={canGoNext}
          isCurrent={isCurrentPeriod}
          onPrev={() => shiftPeriod(-1)}
          onNext={() => shiftPeriod(1)}
          onReset={() => setAnchor(todayIso())}
          windowSize={windowSize}
          onWindowSizeChange={setWindowSize}
        />
        {/* ============ ① 工单监测：状态分布环图 + 图例（点图例下钻该状态工单明细） ============ */}
        <section className="mac-card mac-card--pad" style={{ marginTop: 12 }}>
          <div className="mac-source-block__title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>工单监测</span>
            <span
              className="mac-section-title__more"
              style={{ marginLeft: 'auto' }}
              onClick={() => navigate('/tasks')}
            >
              查看明细 <MacChevronRight size={14} />
            </span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
            <MacDonut
              segments={TICKET_STATUS_LIST.map((s) => ({
                value: getTicketStatusCount(shownTickets?.by_status, s),
                tone: s.tone,
              }))}
              centerValue={shownTickets?.total ?? 0}
              centerLabel="工单总数"
            />
            <MacLegend
              items={TICKET_STATUS_LIST.map((s) => {
                const value = getTicketStatusCount(shownTickets?.by_status, s);
                const total = shownTickets?.total ?? 0;
                return {
                  key: s.key,
                  label: s.label,
                  value,
                  tone: s.tone,
                  percent: total > 0 ? Math.round((value / total) * 100) : 0,
                  pending: !s.backendReady,
                };
              })}
              onItemClick={(key) => navigate(`/admin/dashboard/tickets/${key}`)}
            />
          </div>
          {period && (
            <TicketTrendChart
              periods={period.trend.periods}
              comparePeriods={period.trend.compare_periods}
              series={period.trend.tickets}
              mode="line"
              metricKey="total"
              minInterval={1}
            />
          )}
        </section>

        {/* ============ ⑤ 工单账龄积压：流转中（未关闭）工单按存活天数分桶。
             与①同权限所有人可见；图例可点下钻各账龄桶明细，>30天桶有积压时加红点预警，
             底部列出 >30 天积压 TOP 5（最老在前），点击跳工单详情。 ============ */}
        <section className="mac-card mac-card--pad" style={{ marginTop: 12 }}>
          <div className="mac-source-block__title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>工单账龄积压</span>
            <span
              className="mac-section-title__more"
              style={{ marginLeft: 'auto' }}
              onClick={() => navigate('/tasks')}
            >
              查看明细 <MacChevronRight size={14} />
            </span>
          </div>
          <div className="mac-source-block__body">
            <MacDonut
              segments={(ticketAging?.by_bucket ?? []).map((b) => ({
                value: b.count,
                tone: AGING_TONE_MAP[b.key] ?? 'gray',
              }))}
              centerValue={ticketAging?.total_open ?? 0}
              centerLabel="流转中"
            />
            <MacLegend
              items={(ticketAging?.by_bucket ?? []).map((b) => {
                const total = ticketAging?.total_open ?? 0;
                return {
                  key: b.key,
                  label: b.label,
                  value: b.count,
                  tone: AGING_TONE_MAP[b.key] ?? 'gray',
                  percent: total > 0 ? Math.round((b.count / total) * 100) : 0,
                  extra: b.key === 'over_30d' && b.count > 0 ? (
                    <span
                      data-testid="aging-warning-dot"
                      aria-label="存在30天以上积压工单"
                      style={{
                        display: 'inline-block', width: 6, height: 6, marginLeft: 4,
                        borderRadius: '50%', background: '#d54941', verticalAlign: 'middle',
                      }}
                    />
                  ) : null,
                };
              })}
              onItemClick={(key) => navigate(`/admin/dashboard/tickets/${key}`)}
            />
          </div>
          {ticketAging && ticketAging.max_age_days > 0 && (
            <div style={{ fontSize: 12, color: 'var(--mac-muted-fg)', marginBottom: 6 }}>
              最老工单已挂 {ticketAging.max_age_days} 天
            </div>
          )}
          {ticketAging && ticketAging.top_stale.length > 0 && (
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, color: '#d54941', marginBottom: 4 }}>
                30天以上积压 TOP {ticketAging.top_stale.length}
              </div>
              {ticketAging.top_stale.map((t) => (
                <div
                  key={t.id}
                  data-testid="aging-stale-item"
                  onClick={() => navigateInWechat(navigate, `/tasks/${t.id}`)}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 6, padding: '6px 0',
                    cursor: 'pointer', borderBottom: '1px solid var(--mac-border)',
                  }}
                >
                  <span style={{ flexShrink: 0, fontSize: 11, color: '#d54941', fontWeight: 600 }}>
                    {t.age_days}天
                  </span>
                  <span
                    style={{
                      flex: 1, minWidth: 0, fontSize: 13,
                      overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                    }}
                  >
                    {t.title || '无标题'}
                  </span>
                  {t.assignee_name && (
                    <span style={{ flexShrink: 0, fontSize: 12, color: 'var(--mac-muted-fg)' }}>
                      {t.assignee_name}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        {/* ============ ② 工单类型分布（左环图，百分比标在下方颜色图例行）+ 各类型平均完单耗时（右条形图） ============ */}
        {/* 环图只呈现类型构成，百分比统一在下方颜色图例行读取，扇区上不放数字 */}
        {canAccessAdminEntries && (
          <>
            <section className="mac-card mac-card--pad" style={{ marginTop: 12 }}>
              <div className="mac-source-split">
                <div className="mac-source-split__col">
                  <SourceDonut
                    title="工单类型分布"
                    showLegend={false}
                    items={(shownSource?.by_type ?? []).map((t) => ({
                      label: TICKET_TYPE_DISPLAY_MAP[t.key] ?? t.key,
                      value: t.count,
                      tone: typeTone(t.key),
                    }))}
                  />
                </div>
                <div className="mac-source-split__col">
                  {/* 完单耗时 = 关闭时间 - 创建时间，按类型取平均 */}
                  <AvgCloseBars
                    title="平均完单耗时"
                    items={(shownAvgClose?.by_type ?? []).map((t) => ({
                      label: TICKET_TYPE_DISPLAY_MAP[t.key] ?? t.key,
                      value: t.avg_seconds,
                      tone: typeTone(t.key),
                    }))}
                  />
                </div>
              </div>
              {/* 颜色图例：不同颜色代表不同工单类型，一排均分整行；每项附占比，
                  与环图口径一致（Math.round），小扇区在图例上也能读到数字 */}
              <div className="mac-donut-legend">
                {(shownSource?.by_type ?? []).map((t, _i, arr) => {
                  const total = arr.reduce((s, x) => s + x.count, 0);
                  return (
                    <span key={t.key} className="mac-donut-legend__item">
                      <i className="mac-donut-legend__dot" style={{ background: macTone(typeTone(t.key)) }} />
                      {TICKET_TYPE_DISPLAY_MAP[t.key] ?? t.key}
                      <b className="mac-donut-legend__pct">{total > 0 ? Math.round((t.count / total) * 100) : 0}%</b>
                    </span>
                  );
                })}
              </div>
              {period && (
                <TicketTrendChart
                  periods={period.trend.periods}
                  comparePeriods={period.trend.compare_periods}
                  series={period.trend.source}
                  labels={typeLabels}
                  colors={typeColors}
                  mode="stack"
                  minInterval={1}
                />
              )}
            </section>
            {/* ============ ③ 接单人响应时间（处理人第一次点开工单时间 - 新建时间，按区间分桶） ============ */}
            <section className="mac-card mac-card--pad" style={{ marginTop: 12 }}>
              <SourceDonut
                title="接单人响应时间"
                centerLabel="已响应工单"
                items={(shownResponse?.by_bucket ?? []).map((b) => ({
                  label: b.label,
                  value: b.count,
                  tone: RESPONSE_TONE_MAP[b.key] ?? 'gray',
                }))}
              />
              {period && (
                <TicketTrendChart
                  periods={period.trend.periods}
                  comparePeriods={period.trend.compare_periods}
                  series={period.trend.response_time}
                  mode="line"
                  metricKey="avg_minutes"
                  formatValue={formatMinutes}
                />
              )}
            </section>
            {/* ============ ④ 提单人公司/部门分布（按提单人公司/部门归组累加工单数量；
                 下拉不选默认按公司统计，选择公司后按该公司下的部门统计；范围与全页一致） ============ */}
            <section className="mac-card mac-card--pad" style={{ marginTop: 12 }}>
              <div className="mac-source-block__title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>
                  {shownOrg?.dimension === 'department' ? '提单人部门分布' : '提单人公司分布'}
                  {orgCompanyId === EXCLUDE_ZHINENG && `（除${EXCLUDE_ZHINENG_LABEL}）`}
                </span>
                {/* 公司下拉筛选：不选按公司归组；选中后切换为该公司部门维度（全量/周期两套接口同步重拉）；
                    「除智能规划研究院」剔除该部门提单人，仍按公司归组 */}
                <select
                  value={orgCompanyId}
                  onChange={(e) => setOrgCompanyId(e.target.value)}
                  style={{
                    marginLeft: 'auto', maxWidth: '52%', padding: '4px 8px', fontSize: 12,
                    color: 'var(--mac-fg)', background: 'var(--mac-secondary)',
                    border: '1px solid var(--mac-border)', borderRadius: 8,
                  }}
                >
                  <option value="">全部公司</option>
                  <option value={EXCLUDE_ZHINENG}>除{EXCLUDE_ZHINENG_LABEL}</option>
                  {((shownOrg ?? orgAnalysis)?.companies ?? []).map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              </div>
              <div className="mac-source-block__body">
                <MacDonut
                  segments={(shownOrg?.by_org ?? []).map((o, i) => ({
                    value: o.count,
                    tone: orgTone(o.label, i),
                  }))}
                  centerValue={orgTotal}
                  centerLabel="工单数"
                />
                <MacLegend
                  items={(shownOrg?.by_org ?? []).map((o, i) => ({
                    key: o.label,
                    label: o.label,
                    value: o.count,
                    tone: orgTone(o.label, i),
                    percent: orgTotal > 0 ? Math.round((o.count / orgTotal) * 100) : 0,
                  }))}
                />
              </div>
              {period && (
                <TicketTrendChart
                  periods={period.trend.periods}
                  comparePeriods={period.trend.compare_periods}
                  series={period.trend.creator_org}
                  colors={orgColors}
                  mode="stack"
                  minInterval={1}
                />
              )}
            </section>
          </>
        )}
        {canViewAll && <QuestionModuleCard key={username} />}
      </div>
    </div>
  );
}
