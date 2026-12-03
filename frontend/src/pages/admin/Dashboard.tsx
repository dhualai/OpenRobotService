// 后台管理首页仪表盘 —— 上中下三段式看板
// 上：工单数据看板 —— 蓝阶状态环图 + 图例（点图例下钻工单明细）+ 四指标卡（总工单数/待处理/超时工单/解决率）；
//     右侧「其他数据统计」进工单数据看板页（工单监测 / 工单类型分布 / 接单人响应时间 / 提单人角色分布，
//     pages/admin/TicketDashboard.tsx，2026-10-07 用户口径）
// 中：跨项目看板 —— 按月项目数量柱状图 + 同步按钮 + 四指标卡 + 紧急度四象限卡片
// 下：更多功能 —— 项目管理 / 数据资源 / 日报周报 / 其他 快捷入口
//
// 数据接口见 src/api/dashboard.ts；接口未就绪时一律优雅降级为「0/暂无数据」，不阻塞页面渲染。
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Navbar, Toast, Popup } from 'tdesign-mobile-react';
import { UserCircleIcon } from 'tdesign-icons-react';
import { Link, useNavigate } from 'react-router-dom';
import { getTicketStatusCount, TICKET_STATUS_LIST, URGENCY_LIST } from '@/shared/constants/dashboard';
import { canViewKbEntry } from '@/shared/constants/kbDepartment';
import { ENV_PREFIX } from '@/config/api';
import {
  fetchDashboardSummaryAll, syncWecomProjects,
  type TicketSummary, type ProjectMonthlySummary, type UrgencySummary, type ProjectBriefItem,
} from '@/api/dashboard';
import UserAvatarMenu from '@/shared/components/UserAvatarMenu';
import AvatarImg from '@/shared/components/AvatarImg';
import SubscriptionReminder from '@/shared/components/SubscriptionReminder';
import { MacDonut, MacLegend, MacStat } from '@/shared/components/macaronBits';
import { MacChevronRight, MacRefreshCw } from '@/shared/components/macaronIcons';
import { ProjectMonthBars } from '@/shared/components/macaronMonthBars';
import { currentYearMonth, normalizeSettlementPeriod } from '@/shared/utils/settlement';
import {
  useAuthStore,
  PERMISSION_VIEW_ALL,
  PERMISSION_RESOURCE_READ,
} from '@/stores/auth';
import {
  buildDashboardFilterKey, loadDashboardCache, saveDashboardCache,
} from '@/stores/dashboardCache';
import { avatarUrl } from '@/api/profile';
import KnowledgeContributionCard from './KnowledgeContributionCard';
import HighValueQuestionCard from './HighValueQuestionCard';
import { fetchRewardStats, fenToYuan } from '@/api/wxpay';
import { PERM_LEARNING } from '@/api/learning';
import { POLL_INTERVAL_MS } from '@/config/poll';
import { setShareMeta, shareImageUrl } from '@/shared/utils/shareMeta';
import { setupWechatShare } from '@/shared/utils/wechatJsSdk';
import { getClientMode } from '@/shared/utils/clientMode';
import { MORE_FUNCTION_ENTRIES, type MoreEntryIconKind } from './moreEntries';

/** 更多功能入口图标：与 macaron admin 页的 lucide 图标同款线条 */
function MoreEntryIcon({ kind }: { kind: MoreEntryIconKind }) {
  const common = {
    width: 18,
    height: 18,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
  };
  if (kind === 'projects') {
    // lucide folder-kanban
    return (
      <svg {...common}>
        <path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z" />
        <path d="M8 10v4" />
        <path d="M12 10v2" />
        <path d="M16 10v6" />
      </svg>
    );
  }
  if (kind === 'data') {
    // lucide database
    return (
      <svg {...common}>
        <ellipse cx="12" cy="5" rx="9" ry="3" />
        <path d="M3 5V19A9 3 0 0 0 21 19V5" />
        <path d="M3 12A9 3 0 0 0 21 12" />
      </svg>
    );
  }
  if (kind === 'reports') {
    // lucide file-bar-chart
    return (
      <svg {...common}>
        <path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" />
        <path d="M15 2v5h5" />
        <path d="M8 18v-1" />
        <path d="M12 18v-6" />
        <path d="M16 18v-3" />
      </svg>
    );
  }
  // lucide more-horizontal
  return (
    <svg {...common}>
      <circle cx="12" cy="12" r="1" />
      <circle cx="19" cy="12" r="1" />
      <circle cx="5" cy="12" r="1" />
    </svg>
  );
}

export default function Dashboard() {
  const navigate = useNavigate();
  const { hasPermission, projectIds, username, name, avatarResourceId, departmentId, isAdmin } = useAuthStore();

  // 转发卡片（ORS-1086）：后台首页也预置标题与描述，企微读 head、微信走 JS-SDK。
  useEffect(() => {
    const title = '后台管理 · 摇人吧';
    const desc = '摇人吧后台：工单数据、跨项目进度与项目管理入口一屏总览。';
    setShareMeta({ title, description: desc });
    void setupWechatShare({ title, desc, link: window.location.href, imgUrl: shareImageUrl() });
  }, []);

  const canAccessAdminEntries = hasPermission('frontend:admin:other:show') || hasPermission(PERM_LEARNING);
  // 拥有此权限的用户不受「仅看自己关联项目」限制，可查看全部项目和工单
  const canViewAll = hasPermission(PERMISSION_VIEW_ALL);
  // 资源管理入口需 backend:resource:base:read 权限（隐藏「数据资源」弹层中相应入口）
  const canReadResource = hasPermission(PERMISSION_RESOURCE_READ);
  // 知识库只对「智能规划研究院」开放（admin 直通）；后端 /api/admin/kb/* 同口径拦截
  // 知识库：生产仅部门/admin/超管名单；测试环境（/t）登录即可见（只有研发用）
  const canViewKb = canViewKbEntry(ENV_PREFIX === '/p', isAdmin, departmentId, name, username);
  // stale-while-revalidate：优先用上次缓存的看板数据立即渲染图表（产品口径），
  // 本次 summary-all 返回后覆盖刷新；换账号/口径变化/过期则回退空态
  const filterKey = useMemo(
    () => buildDashboardFilterKey(canViewAll, projectIds ?? []),
    [canViewAll, projectIds],
  );
  const cachedRef = useRef(
    loadDashboardCache(username ?? '', filterKey)?.data ?? null,
  );
  const [ticketSummary, setTicketSummary] = useState<TicketSummary | null>(cachedRef.current?.tickets ?? null);
  const [monthlySummary, setMonthlySummary] = useState<ProjectMonthlySummary | null>(cachedRef.current?.monthly ?? null);
  const [urgencySummary, setUrgencySummary] = useState<UrgencySummary | null>(cachedRef.current?.urgency ?? null);
  const [projects, setProjects] = useState<ProjectBriefItem[]>(cachedRef.current?.projects_brief ?? []);
  const [syncing, setSyncing] = useState(false);
  const [dataResourceSheetVisible, setDataResourceSheetVisible] = useState(false);
  // 「我的奖励」汇总卡数据：待提现金额/笔数 + 累计已到账；接口失败/未启用时静默降级为 0，不影响看板渲染
  const [pendingReward, setPendingReward] = useState<{ amount: number; count: number; withdrawn: number } | null>(null);

  const loadAll = useCallback(async () => {
    // canViewAll 时不传 projectIds（后端不过滤，返回全部）；否则仅统计当前用户关联项目
    const filterIds = canViewAll ? undefined : projectIds;
    // 首屏只发 summary-all 一个聚合请求（含轻量项目列表 projects_brief），
    // 不再单独请求 /projects?include_analysis=true（重分析字段首屏用不到）；
    // 返回前界面用上次缓存渲染（无缓存则空态），返回后覆盖刷新并写缓存
    fetchDashboardSummaryAll(filterIds)
      .then((all) => {
        setTicketSummary(all.tickets);
        setMonthlySummary(all.monthly);
        setUrgencySummary(all.urgency);
        setProjects(all.projects_brief ?? []);
        // 缓存整包（含工单监测/类型分布/响应时间）：本页只消费部分字段，
        // 「工单数据看板」页读同一份缓存，两页首屏都能先渲染上次快照
        saveDashboardCache(username ?? '', buildDashboardFilterKey(canViewAll, projectIds ?? []), all);
      })
      .catch(() => {
        // 接口失败保持当前（缓存/空态）展示，不打断页面
      });
  }, [projectIds, canViewAll, username]);

  const handleSync = useCallback(async () => {
    setSyncing(true);
    const result = await syncWecomProjects();
    if (result) {
      Toast({ message: `同步完成：新增 ${result.created}，更新 ${result.updated}`, theme: 'success' });
      await loadAll();
    } else {
      Toast({ message: '同步失败，请稍后重试', theme: 'error' });
    }
    setSyncing(false);
  }, [loadAll]);

  // 柱状图年份筛选列表：接口返回的出现年份 ∪ 当前年（保证可切到今年查看空月份）
  const monthlyYears = useMemo(() => {
    const set = new Set<number>(monthlySummary?.years ?? []);
    set.add(new Date().getFullYear());
    return Array.from(set).sort((a, b) => a - b);
  }, [monthlySummary]);

  useEffect(() => { loadAll(); }, [loadAll]);

  // 奖励汇总数据独立拉取：失败不影响看板，新 Section 照常渲染（0/暂无）
  useEffect(() => {
    setPendingReward(null);
    if (!username) return;
    let alive = true;
    let fetching = false;
    const refresh = async () => {
      if (!alive || fetching) return;
      fetching = true;
      try {
        const stats = await fetchRewardStats();
        if (alive) {
          setPendingReward({ amount: stats.withdrawing_amount, count: stats.withdrawing_count, withdrawn: stats.withdrawn_amount ?? 0 });
        }
      } catch {
        // 接口异常时保留上次成功的金额，后续刷新自动重试。
      } finally {
        fetching = false;
      }
    };
    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') void refresh();
    };
    void refresh();
    const timer = window.setInterval(refreshWhenVisible, POLL_INTERVAL_MS);
    window.addEventListener('focus', refreshWhenVisible);
    document.addEventListener('visibilitychange', refreshWhenVisible);
    return () => {
      alive = false;
      window.clearInterval(timer);
      window.removeEventListener('focus', refreshWhenVisible);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
    };
  }, [username]);

  return (
    <div className="dashboard-page">
      <SubscriptionReminder username={username} />
      <Navbar
        title="后台管理"
        right={<UserAvatarMenu />}
        fixed
      />

      <div style={{ padding: '16px 16px 32px' }}>
        {/* ============ 顶：欢迎区（左侧头像 + 右侧两排：Hello / 用户名） ============ */}
        <div className="admin-welcome">
          <div className="admin-welcome__avatar">
            <AvatarImg
              src={avatarResourceId ? avatarUrl(avatarResourceId) : null}
              alt="头像"
              fallback={<UserCircleIcon size="40px" />}
            />
          </div>
          <div className="admin-welcome__text">
            <span className="admin-welcome__hello">Hello</span>
            <span className="admin-welcome__name">{name || username || '用户'}</span>
          </div>
        </div>

        {/* ============ 奖励汇总卡：待提现 / 累计已到账；点击整张卡进入 /rewards ============ */}
        {/* 提现走微信商家转账，网页版（浏览器）隐藏整块入口（ORS-1250/E13） */}
        {getClientMode() === 'wechat' && (<>
        <SectionTitle title="我的奖励" moreText="奖励记录" onMore={() => navigate('/rewards')} />
        <section
          className="mac-card mac-card--pad"
          style={{ cursor: 'pointer' }}
          onClick={() => navigate('/rewards')}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              navigate('/rewards');
            }
          }}
        >
          <div style={{ display: 'flex', alignItems: 'flex-end', gap: 8 }}>
            <span style={{ fontSize: 12, color: '#8a8f92' }}>待提现（元）</span>
            <span style={{ fontSize: 12, color: '#8a8f92', marginLeft: 'auto' }}>
              {pendingReward?.count ?? 0} 笔可提
            </span>
          </div>
          <div style={{ fontSize: 28, fontWeight: 700, color: '#227197', lineHeight: 1.3 }}>
            ¥{fenToYuan(pendingReward?.amount ?? 0)}
          </div>
          <div
            style={{
              marginTop: 8,
              paddingTop: 8,
              borderTop: '1px dashed var(--border)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              fontSize: 12,
              color: '#8a8f92',
            }}
          >
            <span>累计已到账</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: '#2ba471' }}>
                ¥{fenToYuan(pendingReward?.withdrawn ?? 0)}
              </span>
              <MacChevronRight size={13} />
            </span>
          </div>
        </section>
        </>)}

        <SectionTitle title="知识贡献榜"><Link className="mac-section-title__more" style={{ textDecoration: 'none' }} to="/admin/knowledge">详细榜单 <MacChevronRight size={14} aria-hidden /></Link></SectionTitle>
        <KnowledgeContributionCard key={username} />
        <SectionTitle title="高价值问题榜单"><Link className="mac-section-title__more" style={{ textDecoration: 'none' }} to="/admin/knowledge/challenges">所有问题 <MacChevronRight size={14} aria-hidden /></Link></SectionTitle>
        <HighValueQuestionCard key={`challenges:${username}`} />

        {/* ============ 上：工单数据看板 ============ */}
        {/* 状态环图 + 图例（点图例下钻工单明细）+ 四指标卡；
            「其他数据统计」进工单数据看板页（类型分布 / 响应时间等） */}
        <SectionTitle title="工单数据看板" moreText="其他数据统计" onMore={() => navigate('/admin/ticket-dashboard')} />
        <section className="mac-card mac-card--pad">
          <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
            <MacDonut
              segments={TICKET_STATUS_LIST.map((s) => ({
                value: getTicketStatusCount(ticketSummary?.by_status, s),
                tone: s.tone,
              }))}
              centerValue={ticketSummary?.total ?? 0}
              centerLabel="工单总数"
            />
            <MacLegend
              items={TICKET_STATUS_LIST.map((s) => {
                const value = getTicketStatusCount(ticketSummary?.by_status, s);
                const total = ticketSummary?.total ?? 0;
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
          <div className="mac-stat-row">
            <MacStat value={ticketSummary?.total ?? 0} label="总工单数" tone="blue-1" onClick={() => navigate('/admin/dashboard/tickets/all')} />
            <MacStat value={ticketSummary?.pending_count ?? 0} label="待处理" tone="blue-2" onClick={() => navigate('/admin/dashboard/tickets/pending')} />
            <MacStat value={ticketSummary?.overdue_count ?? 0} label="超时工单" tone="blue-3" onClick={() => navigate('/admin/dashboard/tickets/overdue')} />
            <MacStat value={formatPercent(ticketSummary?.resolved_rate)} label="解决率" tone="blue-4" />
          </div>
        </section>

        {/* ============ 中：跨项目看板 ============ */}
        {/* 结构性重设计（对照 macaron admin 跨项目看板）：按月柱状图替换原阶段饼图，
            接口从 /projects/summary（按阶段）更换为 /projects/monthly（按月） */}
        <SectionTitle title="跨项目看板" onMore={() => navigate('/admin/project-progress')} />
        <section className="mac-card mac-card--pad">
          <div style={{ display: 'flex', alignItems: 'center' }}>
            <h3 style={{ margin: 0, fontSize: 13, fontWeight: 600, color: 'var(--mac-muted-fg)' }}>调度项目看板</h3>
            <button
              type="button"
              className="mac-sync-btn"
              onClick={handleSync}
              disabled={syncing}
            >
              <MacRefreshCw size={14} />
              {syncing ? '同步中...' : '同步最新数据'}
            </button>
          </div>

          <ProjectMonthBars
            data={monthlySummary?.monthly ?? []}
            years={monthlyYears}
            style={{ marginTop: 12 }}
            onSelect={(key) => navigate(`/admin/project-progress?filter=month&period=${key}`)}
          />

          <div className="mac-stat-row">
            <MacStat value={projects.length} label="项目总数" tone="blue-1" onClick={() => navigate('/admin/project-progress')} />
            <MacStat value={projects.filter((p) => normalizeSettlementPeriod(p.settlement_period) === currentYearMonth()).length} label="本月新增" tone="blue-2" onClick={() => navigate('/admin/project-progress?filter=new')} />
            <MacStat value={projects.filter((p) => p.risks > 0).length} label="风险项目" tone="blue-3" onClick={() => navigate('/admin/project-progress?filter=risk')} />
            <MacStat value={projects.filter((p) => !p.contact_person).length} label="对接人缺省" tone="blue-4" onClick={() => navigate('/admin/project-progress?filter=no_contact')} />
          </div>

          <h3 style={{ margin: '20px 0 0', fontSize: 13, fontWeight: 600, color: 'var(--mac-muted-fg)' }}>项目紧急度看板</h3>
          <div className="mac-urgency-grid">
            {URGENCY_LIST.map((u) => (
              <div
                key={u.key}
                className="mac-urgency-card"
                data-tone={u.tone}
                onClick={() => navigate(`/admin/dashboard/projects/urgency/${u.key}`)}
              >
                <div className="mac-urgency-card__value">{urgencySummary?.by_urgency[u.key] ?? 0}</div>
                <div className="mac-urgency-card__label">{u.label}</div>
              </div>
            ))}
          </div>
        </section>

        {/* ============ 下：更多功能 ============ */}
        <SectionTitle title="更多功能" />
        {/* 四个入口小砖块直接排在页面上（参考 macaron admin：surface-card + 淡色图标圆角块） */}
        <div className="dashboard-more-grid">
          {MORE_FUNCTION_ENTRIES
            .filter((e) => e.path !== '/admin/entries' || canAccessAdminEntries)
            .map((e) => (
            <div
              key={e.path}
              className="dashboard-more-card"
              data-tone={e.tone}
              onClick={() => {
                if (e.group === 'data-resource') { setDataResourceSheetVisible(true); return; }
                // 智库等独立应用：同源子路径，新标签页打开（不走前端路由）
                if (e.external) { window.open(e.external, '_blank', 'noopener,noreferrer'); return; }
                navigate(e.path);
              }}
            >
              <span className="dashboard-more-card__icon"><MoreEntryIcon kind={e.kind} /></span>
              <span className="dashboard-more-card__label">{e.label}</span>
            </div>
          ))}
        </div>

        {/* 数据资源：二级选择（资源管理 / 数据导入） */}
        <Popup visible={dataResourceSheetVisible} placement="bottom" onVisibleChange={setDataResourceSheetVisible}>
          <div style={{ padding: '8px 16px 20px', background: '#fff', borderRadius: '12px 12px 0 0' }}>
            <div style={{ textAlign: 'center', fontSize: 13, color: '#999', padding: '8px 0 12px' }}>数据资源</div>
            {canReadResource && (
              <div
                onClick={() => { setDataResourceSheetVisible(false); navigate('/admin/file-explorer'); }}
                style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '14px 8px', borderBottom: '1px solid #f0f0f0', cursor: 'pointer' }}
              >
                <span style={{ fontSize: 18 }}>🗂️</span>
                <span style={{ fontSize: 15 }}>资源管理</span>
              </div>
            )}
            <div
              onClick={() => { setDataResourceSheetVisible(false); navigate('/admin/data-import'); }}
              style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '14px 8px', borderBottom: '1px solid #f0f0f0', cursor: 'pointer' }}
            >
              <span style={{ fontSize: 18 }}>📥</span>
              <span style={{ fontSize: 15 }}>数据导入</span>
            </div>
            {/* 知识库浏览（ORS-716）：服务器 kb 目录的目录树 + md 预览；仅智能规划研究院可见 */}
            {canViewKb && (
              <div
                onClick={() => { setDataResourceSheetVisible(false); navigate('/admin/kb'); }}
                style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '14px 8px', borderBottom: '1px solid #f0f0f0', cursor: 'pointer' }}
              >
                <span style={{ fontSize: 18 }}>📚</span>
                <span style={{ fontSize: 15 }}>知识库</span>
              </div>
            )}
            <div
              onClick={() => setDataResourceSheetVisible(false)}
              style={{ textAlign: 'center', padding: '14px 0', color: '#999', fontSize: 15, cursor: 'pointer' }}
            >
              取消
            </div>
          </div>
        </Popup>
      </div>
    </div>
  );
}

function SectionTitle({ title, onMore, moreText, children }: { title: string; onMore?: () => void; moreText?: string; children?: React.ReactNode }) {
  return (
    <div className="mac-section-title">
      <span className="mac-section-title__bar" />
      <h2 className="mac-section-title__text">{title}</h2>
      <div className="mac-section-title__actions">
        {children}
        {onMore && (
          <span className="mac-section-title__more" onClick={onMore}>
            {moreText ?? '查看明细'} <MacChevronRight size={14} />
          </span>
        )}
      </div>
    </div>
  );
}

function formatPercent(v: number | undefined): string {
  if (v === undefined || v === null) return '0%';
  return `${Math.round(v * 100)}%`;
}
