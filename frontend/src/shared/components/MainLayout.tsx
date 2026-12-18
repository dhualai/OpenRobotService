// 工作台主布局：底部三 Tab（我要摇人 / 系统任务 / 后台管理）= 三视角
// 底部导航与路由同步，切换时同步 workbench store 的 activeTab，
// 使跨视图联动（goToTab）能正确驱动导航高亮。
// 导航样式参考 macaron-minimal-ui 的 BottomNav：玻璃条 + 选中淡蓝圆角块 + 描边图标。
import { Suspense, useEffect, useRef, useState, useCallback } from 'react';
import { Outlet, useNavigate, useLocation } from 'react-router-dom';
import { Loading } from 'tdesign-mobile-react';
import { useWorkbenchStore, type WorkbenchTab } from '@/stores/workbench';
import { useAuthStore } from '@/stores/auth';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { POLL_INTERVAL_MS } from '@/config/poll';
import { buildRelevanceFilters } from '@/shared/utils/ticketFilters';
import { getMyFollowupsCount } from '@/api/ticket';
import { getLearningQuestionCount } from '@/api/learner';
import { TaskCountsContext } from './TaskCountsContext';
import AdminDataAssistant from '@/shared/components/AdminDataAssistant';
import {
  clearTasksListScroll,
  tasksScrollAction,
} from '@/shared/utils/tasksListScroll';

const TAB_PATHS: Record<WorkbenchTab, string> = {
  call: '/call',
  tasks: '/tasks',
  admin: '/admin',
};

/** 由当前路径反推激活的 Tab */
function pathToTab(pathname: string): WorkbenchTab {
  if (pathname.startsWith('/tasks')) return 'tasks';
  if (pathname.startsWith('/admin')) return 'admin';
  return 'call';
}

/** 底部三 Tab 图标：与 macaron BottomNav 的 lucide 图标同款线条（radio / layout-grid / gauge） */
function NavIcon({ type }: { type: WorkbenchTab }) {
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
  if (type === 'call') {
    // lucide radio：广播波纹
    return (
      <svg {...common}>
        <path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9" />
        <path d="M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5" />
        <circle cx="12" cy="12" r="2" />
        <path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5" />
        <path d="M19.1 4.9C23 8.8 23 15.2 19.1 19.1" />
      </svg>
    );
  }
  if (type === 'tasks') {
    // lucide layout-grid：四宫格
    return (
      <svg {...common}>
        <rect width="7" height="7" x="3" y="3" rx="1" />
        <rect width="7" height="7" x="14" y="3" rx="1" />
        <rect width="7" height="7" x="14" y="14" rx="1" />
        <rect width="7" height="7" x="3" y="14" rx="1" />
      </svg>
    );
  }
  // lucide gauge：仪表盘
  return (
    <svg {...common}>
      <path d="m12 14 4-4" />
      <path d="M3.34 19a10 10 0 1 1 17.32 0" />
    </svg>
  );
}

const NAV_ITEMS: { tab: WorkbenchTab; label: string }[] = [
  { tab: 'call', label: '我要摇人' },
  { tab: 'tasks', label: '系统任务' },
  { tab: 'admin', label: '后台管理' },
];

export default function MainLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const activeTab = useWorkbenchStore((s) => s.activeTab);
  const setActiveTab = useWorkbenchStore((s) => s.setActiveTab);
  const { username, userId, projectIds } = useAuthStore();

  // 「待我处理」工单数角标：与系统任务页共用同一相关性过滤口径（size=1 只取 total），
  // 轮询间隔与系统任务页统一（VITE_POLL_INTERVAL_MS，默认 10s，见 @/config/poll）；
  // 无用户名时无法计算「待我处理」，不展示角标。
  const [mineTicketCount, setMineTicketCount] = useState<number | null>(null);
  const [learningQuestionCount, setLearningQuestionCount] = useState<number | null>(null);
  const learningCountRequestRef = useRef(0);
  const [countRefreshKey, setCountRefreshKey] = useState(0);
  const refreshTaskCounts = useCallback(() => setCountRefreshKey((current) => current + 1), []);
  const countOwner = userId || username;
  const countOwnerRef = useRef(countOwner);
  countOwnerRef.current = countOwner;

  useEffect(() => {
    setMineTicketCount(null); setLearningQuestionCount(null); setFollowupCount(0);
  }, [countOwner]);

  // 代他人提单：「待我跟进」数（我是被代理人且关系仍为 pending）。
  // 与「待我处理」并列展示——一个是待办量，一个是待确认的代提关系，语义不同不合并。
  const [followupCount, setFollowupCount] = useState<number>(0);

  const fetchFollowupCount = useCallback(async () => {
    if (!username && !userId) return;
    try {
      const { count } = await getMyFollowupsCount();
      if (countOwnerRef.current === (userId || username)) setFollowupCount(count || 0);
    } catch {
      // 计数失败保留旧角标，不打扰页面
    }
  }, [username, userId]);

  const fetchMineTicketCount = useCallback(async () => {
    if (!username && !userId) return;
    try {
      const request = createRequest(API_CONFIG.TASKS.BASE_URL, 'Tasks');
      const data = await request<{ total: number }>('/filter', {
        method: 'POST',
        body: JSON.stringify({
          filters: buildRelevanceFilters('mine', userId || username, projectIds),
          sorts: [],
          page: 1,
          size: 1,
        }),
        skipCache: true,
      });
      if (countOwnerRef.current === (userId || username)) setMineTicketCount(data.total);
    } catch {
      // 计数失败保留旧角标，不打扰页面
    }
  }, [username, userId, projectIds]);

  const fetchLearningQuestionCount = useCallback(async () => {
    const requestId = ++learningCountRequestRef.current;
    if (!username && !userId) return;
    try {
      const { count } = await getLearningQuestionCount();
      if (requestId === learningCountRequestRef.current && countOwnerRef.current === (userId || username)) {
        setLearningQuestionCount(count);
      }
    } catch { return; }
  }, [username, userId]);

  useEffect(() => {
    fetchMineTicketCount();
    fetchFollowupCount();
    fetchLearningQuestionCount();
    const timer = window.setInterval(() => {
      fetchMineTicketCount();
      fetchFollowupCount();
      fetchLearningQuestionCount();
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [fetchMineTicketCount, fetchFollowupCount, fetchLearningQuestionCount, countRefreshKey, location.pathname]);

  // 外层滚动容器（.tabbar-shell__content）：Dashboard(/admin) 直接渲染在这里，
  // 而 AdminLayout 子页(/admin/*) 又嵌套在此容器内。从 Dashboard 滚到底部再点进
  // 子页时，外层容器的 scrollTop 被保留，导致整个 AdminLayout 被推到视口外，
  // 子页自身重置 scrollTop 也救不回来。路由切换时一并重置外层。
  // 例外：系统任务列表 ↔ 详情往返要恢复列表滚动（见 tasksListScroll）。
  const contentRef = useRef<HTMLDivElement>(null);
  const prevPathRef = useRef(location.pathname);

  // 路由变化 → 同步 store（直接访问 URL / 浏览器后退时保持高亮正确）
  useEffect(() => {
    setActiveTab(pathToTab(location.pathname));
  }, [location.pathname, setActiveTab]);

  useEffect(() => {
    const el = contentRef.current;
    const from = prevPathRef.current;
    const to = location.pathname;
    prevPathRef.current = to;
    if (!el) return;

    const action = tasksScrollAction(from, to);
    if (action === 'keep') {
      // 首屏 from===to、或详情↔operations：保留 sessionStorage，勿清
      return;
    }
    if (action === 'save') {
      // 列表滚动在 .tasks-list-section，已由 TasksView 点进时 capture；这里只清外层
      el.scrollTop = 0;
      return;
    }
    if (action === 'restore') {
      // 真正恢复交给 TasksView（等 .tasks-list-section 挂载且列表数据到位）
      return;
    }
    clearTasksListScroll();
    el.scrollTop = 0;
  }, [location.pathname]);

  const handleChange = (tab: WorkbenchTab) => {
    setActiveTab(tab);
    navigate(TAB_PATHS[tab]);
  };

  const totalTaskCount = (mineTicketCount || 0) + (learningQuestionCount || 0);
  return (
    <TaskCountsContext.Provider value={{ ticketCount: mineTicketCount, learningCount: learningQuestionCount, refresh: refreshTaskCounts }}>
    <div className="tabbar-shell">
      <div ref={contentRef} className="tabbar-shell__content">
        <Suspense fallback={<Loading text="加载中..." />}>
          <Outlet />
        </Suspense>
      </div>
      {/* 底部三 Tab：马卡龙极简风（参考 macaron BottomNav） */}
      <nav className="app-bottom-nav" data-testid="app-bottom-nav">
        <div className="app-bottom-nav__items">
          {NAV_ITEMS.map(({ tab, label }) => (
            <button
              key={tab}
              type="button"
              data-testid={`nav-item-${tab}`}
              className={`app-bottom-nav__item ${activeTab === tab ? 'is-active' : ''}`}
              aria-current={activeTab === tab ? 'page' : undefined}
              onClick={() => handleChange(tab)}
            >
              <span className="app-bottom-nav__icon">
                <NavIcon type={tab} />
                {tab === 'tasks' && totalTaskCount > 0 && (
                  <span className="app-bottom-nav__badge" data-testid="nav-badge-tasks">
                    {totalTaskCount > 999 ? '999+' : totalTaskCount}
                  </span>
                )}
                {/* 代他人提单：「待我跟进」纯圆点角标（无数字，避免与「待我处理」数字混淆） */}
                {tab === 'tasks' && followupCount > 0 && (
                  <span
                    className="app-bottom-nav__dot"
                    data-testid="nav-dot-followups"
                    title={`${followupCount} 个他人代你提交的工单待确认跟进`}
                  />
                )}
              </span>
              <span className="app-bottom-nav__label">{label}</span>
            </button>
          ))}
        </div>
      </nav>
      {/* 后台管理：AI 数据助手入口（UI 原型，仅 /admin 下渲染，组件内部自判路由） */}
      <AdminDataAssistant />
    </div>
    </TaskCountsContext.Provider>
  );
}
