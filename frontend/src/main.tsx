// 必须在所有依赖（React / pdf.js / DOMPurify 等）加载前注入运行时兼容垫片，
// 补齐旧版微信 WebView / Chromium 内核缺失的现代 JS API
// （Promise.withResolvers、Array/String/TypedArray.prototype.at 等），
// 否则 PDF 预览会在 getDocument 时抛 "undefined is not a function"。
import '@/shared/polyfills';
// 真机调试面板：frontend/.env 里 VITE_DEBUG_CONSOLE=1 时启用（微信里看 console/network，
// 排查转发图等问题用；默认关闭不进 bundle）
if (import.meta.env.VITE_DEBUG_CONSOLE === '1') {
  import('vconsole').then(({ default: VConsole }) => new VConsole());
}
import React from 'react';
import ReactDOM from 'react-dom/client';
// React 19 已移除 findDOMNode，antd v5 浮层（DatePicker 日历面板等）依赖它挂载，
// 需引入官方兼容补丁，否则浮层不弹出（与 tdesign 编辑弹窗的遮挡问题无关，是独立的前提）
import '@ant-design/v5-patch-for-react-19';
import { RouterProvider, createBrowserRouter, Navigate, Outlet, useRouteError, useLocation } from 'react-router-dom';
import { AuthGuard } from '@/shared/utils/authGuard';
import { UspAccessGuard } from '@/router/UspAccessGuard';
import { RAW_BASE } from '@/config/api';
import 'tdesign-mobile-react/es/style/index.css';
import '@/shared/styles/global.css';

// 初始化认证状态
import { useAuthStore } from '@/stores/auth';
import { checkUrlTokens } from '@/shared/utils/url';
// 必须在 RouterProvider 渲染前从 URL 提取 token：访问 /p/app/call?token=... 这类
// 只有单层 /app 的链接时，会命中旧路由 <Navigate> 重定向到 /app/call，query 会被丢弃，
// 导致 AuthGuard 里的 checkUrlTokens 再也取不到 token。提前在这里取出存入 localStorage，
// 再恢复登录态，带 token 的直链即可直接登录。
checkUrlTokens();
// checkLoginStatus 内部会用 token/username 异步回填姓名/头像/角色/权限
useAuthStore.getState().checkLoginStatus();

// 懒加载兜底：部署后旧 chunk hash 失效，import() 会 reject。
//   - lazyImport：失败时自动刷新页面（取最新 index.html，含新 chunk 引用），
//                 sessionStorage 限 10s 内只刷一次，防死循环。
//   - GlobalError：渲染层兜底，给用户「刷新重试」按钮，避免白屏。
const CHUNK_FAIL_RELOAD_KEY = 'chunk-fail-reload-at';
function isChunkLoadError(msg: unknown): boolean {
  return (
    typeof msg === 'string' &&
    (msg.includes('Failed to fetch dynamically imported module') ||
      msg.includes('Importing a module script failed'))
  );
}
function lazyImport<T extends React.ComponentType<any>>(loader: () => Promise<{ default: T }>) {
  return React.lazy(async () => {
    try {
      return await loader();
    } catch (err) {
      if (isChunkLoadError(err instanceof Error ? err.message : String(err))) {
        const last = Number(sessionStorage.getItem(CHUNK_FAIL_RELOAD_KEY) || 0);
        if (Date.now() - last > 10000) {
          sessionStorage.setItem(CHUNK_FAIL_RELOAD_KEY, String(Date.now()));
          window.location.reload();
          // 等待 reload；返回永不 resolve 的 Promise 让类型自洽、不再抛错
          return await new Promise<{ default: T }>(() => {});
        }
      }
      throw err;
    }
  });
}

function GlobalError() {
  const error = useRouteError();
  const isChunkFail = isChunkLoadError(error instanceof Error ? error.message : String(error));
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        height: '100vh',
        padding: 24,
        textAlign: 'center',
        color: '#333',
      }}
    >
      <div style={{ fontSize: 40, marginBottom: 8 }}>{isChunkFail ? '🔄' : '⚠️'}</div>
      <p style={{ fontSize: 16, fontWeight: 600 }}>{isChunkFail ? '页面版本已更新' : '页面出错了'}</p>
      <p style={{ fontSize: 13, color: '#999', maxWidth: 320, marginTop: 4 }}>
        {isChunkFail ? '系统已更新，刷新即可加载最新版本。' : '加载遇到问题，请尝试刷新页面。'}
      </p>
      <button
        onClick={() => window.location.reload()}
        style={{
          marginTop: 16,
          padding: '8px 24px',
          borderRadius: 6,
          border: 'none',
          background: '#0052d9',
          color: '#fff',
          fontSize: 15,
          cursor: 'pointer',
        }}
      >
        刷新重试
      </button>
    </div>
  );
}

// 懒加载页面
const Login = lazyImport(() => import('@/pages/Login'));
const NoPermission = lazyImport(() => import('@/pages/NoPermission'));
const MainLayout = lazyImport(() => import('@/shared/components/MainLayout'));
const CallView = lazyImport(() => import('@/pages/call/CallView'));
const HistoryTicketsPage = lazyImport(() => import('@/pages/call/HistoryTicketsPage'));
const UspReleaseNotes = lazyImport(() => import('@/pages/call/UspReleaseNotes'));
const TicketDetailPage = lazyImport(() => import('@/pages/call/TicketDetailPage'));
const TasksView = lazyImport(() => import('@/pages/tasks/TasksView'));
const TaskDetailPage = lazyImport(() => import('@/pages/tasks/TaskDetailPage'));
const OperationLogsPage = lazyImport(() => import('@/pages/tasks/OperationLogsPage'));
const LearnerHome = lazyImport(() => import('@/pages/learning/LearnerHome'));
const LearningReviewDetail = lazyImport(() => import('@/pages/learning/LearningReviewDetail'));
const LearnerStudy = lazyImport(() => import('@/pages/learning/LearnerStudy'));
const LearnerWrongbook = lazyImport(() => import('@/pages/learning/LearnerWrongbook'));
const LearnerLeaderboard = lazyImport(() => import('@/pages/learning/LearnerLeaderboard'));
const AgvPvzGame = lazyImport(() => import('@/pages/learning/AgvPvzGame'));
// 我的历史奖励（微信商家转账 · 提现入口）：直挂根路由，保留底部 Tab 可点
const MyRewards = lazyImport(() => import('@/pages/rewards/MyRewards'));
const KnowledgeContribute = lazyImport(() => import('@/pages/knowledge/KnowledgeContribute'));
const KnowledgeMySubmissions = lazyImport(() => import('@/pages/knowledge/KnowledgeMySubmissions'));
// 奖励管理（微信商家转账 · 管理端）：后台管理 → 其他 → 奖励管理
const WxpayRewardManage = lazyImport(() => import('@/pages/admin/WxpayRewardManage'));

const Dashboard = lazyImport(() => import('@/pages/admin/Dashboard'));
const UspProduct = lazyImport(() => import('@/pages/admin/UspProduct'));
const VersionManagement = lazyImport(() => import('@/pages/admin/VersionManagement'));
const OrsProduct = lazyImport(() => import('@/pages/admin/OrsProduct'));
// 工单数据看板：工单监测/类型分布/接单人响应时间三张看板（首页「工单数据看板」小节的「其他数据统计」进入）
const TicketDashboard = lazyImport(() => import('@/pages/admin/TicketDashboard'));
const KnowledgeCenter = lazyImport(() => import('@/pages/admin/KnowledgeCenter'));
const KnowledgeChallenges = lazyImport(() => import('@/pages/admin/KnowledgeChallenges'));
const KnowledgeChallengeDetail = lazyImport(() => import('@/pages/admin/KnowledgeChallengeDetail'));
const KnowledgeQuestionDetail = lazyImport(() => import('@/pages/admin/KnowledgeQuestionDetail'));
const KnowledgeContributorPage = lazyImport(() => import('@/pages/admin/KnowledgeContributorPage'));
const KnowledgeReviewPage = lazyImport(() => import('@/pages/admin/KnowledgeReviewPage'));
const AdminEntries = lazyImport(() => import('@/pages/admin/AdminEntries'));
// USP 插件中心（后台管理 → 其他 → USP插件中心；全屏页，自带底部三 Tab）
const PluginCenterPage = lazyImport(() => import('@/pages/plugins/PluginCenterPage'));
const QuestionGeneration = lazyImport(() => import('@/pages/admin/learning/QuestionGeneration'));
const AgvQuizManage = lazyImport(() => import('@/pages/admin/AgvQuizManage'));
const DispatchDev = lazyImport(() => import('@/pages/admin/DispatchDev'));
const TaskPolicyPage = lazyImport(() => import('@/pages/admin/TaskPolicyPage'));
const QrcodeManage = lazyImport(() => import('@/pages/admin/QrcodeManage'));
const WecomSheetManage = lazyImport(() => import('@/pages/admin/WecomSheetManage'));
// 公告管理：活动中心（首页公告条 + 优质问题榜）的数据源，运营自助发布
const AnnouncementManage = lazyImport(() => import('@/pages/admin/AnnouncementManage'));
const WorkCalendarManage = lazyImport(() => import('@/pages/admin/WorkCalendarManage'));
const AiReviewLedgerPage = lazyImport(() => import('@/pages/admin/AiReviewLedgerPage'));
const AdminLayout = lazyImport(() => import('@/shared/components/AdminLayout'));

// 仪表盘下钻明细
const TicketStatusDetail = lazyImport(() => import('@/pages/admin/TicketStatusDetail'));
const ProjectCategoryDetail = lazyImport(() => import('@/pages/admin/ProjectCategoryDetail'));
const ProjectDetail = lazyImport(() => import('@/pages/admin/ProjectDetail'));
const TransportEfficiency = lazyImport(() => import('@/pages/admin/TransportEfficiency'));
// 项目信息管理（项目详细信息）编辑页：项目详情卡右上角「编辑」进入
const ProjectInfoEdit = lazyImport(() => import('@/pages/admin/ProjectInfoEdit'));
// 项目详情模板（仅管理员）：编辑模板 → 保存并同步到所有项目的节点；入口在编辑页头部
const ProjectInfoTemplate = lazyImport(() => import('@/pages/admin/ProjectInfoTemplate'));

// 三大核心功能（明细列表页）
const TicketMonitor = lazyImport(() => import('@/pages/admin/TicketMonitor'));
const ProjectProgress = lazyImport(() => import('@/pages/admin/ProjectProgress'));

// 次级功能
const ProjectMetrics = lazyImport(() => import('@/pages/admin/ProjectMetrics'));
const DataImport = lazyImport(() => import('@/pages/admin/DataImport'));
const OperationLogs = lazyImport(() => import('@/pages/admin/OperationLogs'));
// const ProgressBoard = lazyImport(() => import('@/pages/admin/ProgressBoard'));   // 已并入 ProjectProgress
// const PersonnelBoard = lazyImport(() => import('@/pages/admin/PersonnelBoard')); // 已从导航移除
const ProjectEdit = lazyImport(() => import('@/pages/admin/ProjectEdit'));
// 录入信息（项目信息登记）：新建项目下「录入信息」按钮进入，一条信息落成 wechat_qrcodes 一行
const InfoEntry = lazyImport(() => import('@/pages/admin/InfoEntry'));
// const ProjectHR = lazyImport(() => import('@/pages/admin/ProjectHR'));           // 已从导航移除
// 项目管理二级页面：上（项目导入 ProjectImport）+ 下（项目授权 ProjectAuth）并列，
// 两个子页面由 ProjectManage.tsx 内部静态引入，不再各自单独挂路由。
const ProjectManage = lazyImport(() => import('@/pages/admin/ProjectManage'));
const RiskList = lazyImport(() => import('@/pages/admin/RiskList'));
const RiskEdit = lazyImport(() => import('@/pages/admin/RiskEdit'));
const ReportsAnalytics = lazyImport(() => import('@/pages/admin/ReportsAnalytics'));
const UserManage = lazyImport(() => import('@/pages/admin/UserManage'));
const ModuleTreeManage = lazyImport(() => import('@/pages/admin/ModuleTreeManage'));
const OrgChart = lazyImport(() => import('@/pages/admin/OrgChart'));
const RoleManage = lazyImport(() => import('@/pages/admin/RoleManage'));
const AssignRole = lazyImport(() => import('@/pages/admin/AssignRole'));
const UserSetup = lazyImport(() => import('@/pages/admin/UserSetup'));
const PermissionManage = lazyImport(() => import('@/pages/admin/PermissionManage'));
const ResourceManage = lazyImport(() => import('@/pages/admin/ResourceManage'));
const FileExplorer = lazyImport(() => import('@/pages/admin/FileExplorer'));
const KnowledgeBase = lazyImport(() => import('@/pages/admin/KnowledgeBase'));
const KnowledgeSupplement = lazyImport(() => import('@/pages/admin/KnowledgeSupplement'));
const KnowledgeSupplementDetail = lazyImport(() => import('@/pages/admin/KnowledgeSupplementDetail'));
const AnswerFeedback = lazyImport(() => import('@/pages/admin/AnswerFeedback'));
const DailyReportManage = lazyImport(() => import('@/pages/admin/DailyReportManage'));
const DailySummaryAgent = lazyImport(() => import('@/pages/admin/DailySummaryAgent'));
const WechatManage = lazyImport(() => import('@/pages/admin/WechatManage'));
const WechatArticlePublish = lazyImport(() => import('@/pages/admin/WechatArticlePublish'));
const UserProfile = lazyImport(() => import('@/pages/admin/UserProfile'));

// /admin/* 兜底：未匹配到的 admin 子路由会命中这里，
// 打日志便于排查"新增 admin 子路由没生效"类问题（通常是路由没加到 main.tsx）。
function AdminFallback() {
  const loc = useLocation();
  console.warn('[Router] /admin/* catch-all fired for pathname=', loc.pathname, '→ redirect /admin');
  return <Navigate to="/admin" replace />;
}

function VersionManagementRedirect() {
  const { search, hash } = useLocation();
  return <Navigate to={{ pathname: '/version-management', search, hash }} replace />;
}

const router = createBrowserRouter([
  {
    // 根级错误边界：捕获任意子路由渲染错误（含懒加载 chunk 失效），
    // 兜底展示「刷新重试」，避免 React Router 默认 ErrorBoundary 的白屏。
    errorElement: <GlobalError />,
    children: [
      { path: '/login', element: <Login /> },
      { path: '/no-permission', element: <NoPermission /> },
      // USP 插件中心：全屏页（自带底部三 Tab：在线插件开发 / 插件中心 / 我的插件），入口在后台管理 → 其他
      { path: '/plugins', element: <AuthGuard><PluginCenterPage /></AuthGuard> },
      {
        path: '/version-management',
        element: <AuthGuard><React.Suspense fallback={<div role="status">加载中…</div>}><VersionManagement /></React.Suspense></AuthGuard>,
      },
      // 旧「USP Release / USP 功能表」页签已并入版本全景，旧地址重定向
      { path: '/version-management/release', element: <VersionManagementRedirect /> },
      { path: '/version-management/features', element: <VersionManagementRedirect /> },

      // 工作台主入口：底部三 Tab（我要摇人 / 系统任务 / 后台管理）
      {
        path: '/',
        element: <AuthGuard><MainLayout /></AuthGuard>,
        children: [
          { index: true, element: <Navigate to="/call" replace /> },
          { path: 'call', element: <CallView /> },
          { path: 'call/history', element: <HistoryTicketsPage /> },
          { path: 'call/usp-releases', element: <UspReleaseNotes /> },
          { path: 'call/ticket/:id', element: <TicketDetailPage /> },
          { path: 'tasks', element: <TasksView /> },
          { path: 'tasks/reviews/:taskId', element: <LearningReviewDetail /> },
          // 学习中心（做题人端）—— 放 tasks/:id 之前避免被 :id 贪婪匹配
          { path: 'tasks/learning', element: <LearnerHome /> },
          { path: 'tasks/learning/reviews/:taskId', element: <LearningReviewDetail /> },
          { path: 'tasks/learning/wrongbook', element: <LearnerWrongbook /> },
          { path: 'tasks/learning/leaderboard', element: <LearnerLeaderboard /> },
          // AGV 阳光保卫战（植物大战僵尸玩法，在 :articleId 之前注册，避免被贪婪匹配）
          // 仅管理员可玩：非管理员直链访问跳 /no-permission
          { path: 'tasks/learning/agv-game', element: <AuthGuard requireAdmin><AgvPvzGame /></AuthGuard> },
          { path: 'tasks/learning/:articleId', element: <LearnerStudy /> },
          { path: 'tasks/:id', element: <TaskDetailPage /> },
          { path: 'tasks/:id/operations', element: <OperationLogsPage /> },
          // 我的历史奖励（微信商家转账 · 立即提现）
          { path: 'rewards', element: <MyRewards /> },
          // 用户自助知识补充（ORS-1332）
          { path: 'knowledge/contribute', element: <KnowledgeContribute /> },
          { path: 'knowledge/mine', element: <KnowledgeMySubmissions /> },
          // 责任双树（临时）：从系统任务入口进入，绕开依赖微信后台壳
          { path: 'module-tree', element: <ModuleTreeManage /> },
          {
            path: 'admin',
            element: <Outlet />,
            children: [
              // 默认首页：上中下三段式仪表盘（工单数据看板 / 跨项目看板 / 更多功能）
              { index: true, element: <Dashboard /> },
              { path: 'usp', element: <UspAccessGuard><UspProduct /></UspAccessGuard> },
              { path: 'usp-release', element: <VersionManagementRedirect /> },
              { path: 'usp-features', element: <VersionManagementRedirect /> },
              { path: 'ors', element: <UspAccessGuard><OrsProduct /></UspAccessGuard> },
              { path: 'knowledge', element: <KnowledgeCenter /> },
              { path: 'knowledge/challenges', element: <KnowledgeChallenges /> },
              { path: 'knowledge/challenges/:challengeId', element: <KnowledgeChallengeDetail /> },
              { path: 'knowledge/questions/:taskId', element: <KnowledgeQuestionDetail /> },
              { path: 'knowledge/contributors/:userId', element: <KnowledgeContributorPage /> },
              { path: 'knowledge/reviews/:reportId', element: <KnowledgeReviewPage /> },
              // 工单数据看板：工单监测/类型分布/接单人响应时间三张看板（首页「工单数据看板」小节右侧「其他数据统计」进入）
              { path: 'ticket-dashboard', element: <TicketDashboard /> },
              // 仪表盘下钻明细：点击状态/分类标签后展示对应列表
              { path: 'dashboard/tickets/:status', element: <TicketStatusDetail /> },
              { path: 'dashboard/projects/:dimension/:key', element: <ProjectCategoryDetail /> },
              // 项目详情：点击项目管理列表条目后展示（原样复用项目详情设计稿，见 pages/admin/ProjectDetail.tsx）
              { path: 'project-detail/:id', element: <ProjectDetail /> },
              // 项目工单卡三格（总工单数 / 正在处理 / 超期工单数）的下钻：只列这一个项目的该类工单。
              // 复用仪表盘的明细页，页面见到路径上的 :id 就把 project_ids 收窄成这一个项目
              // （/admin/project-detail/:id/tickets/all|pending|overdue）
              { path: 'project-detail/:id/tickets/:status', element: <TicketStatusDetail /> },
              { path: 'project-detail/:id/transport-efficiency', element: <TransportEfficiency /> },
              // 编辑项目信息（信息树编辑页）：与详情页同为直挂路由（无 AdminLayout 导航壳）
              { path: 'project-detail/:id/edit', element: <ProjectInfoEdit /> },
              // 详情模板（仅管理员可编辑）：保存后同步到所有项目的节点
              { path: 'project-info-template', element: <ProjectInfoTemplate /> },
              // 次级入口：三大功能传统列表页 + 管理员工具
              { path: 'entries', element: <AdminEntries /> },
              { path: 'entries/:category', element: <AdminEntries /> },
              { path: 'question-generation', element: <QuestionGeneration /> },
{ path: 'agv-quiz-manage', element: <AgvQuizManage /> },
              {
                element: <AdminLayout />,
                children: [
                  // === 三大核心功能 ===
                  { path: 'ticket-monitor', element: <TicketMonitor /> },
                  { path: 'project-progress', element: <ProjectProgress /> },
                  { path: 'daily-reports', element: <DailyReportManage /> },
                  { path: 'daily-summary', element: <DailySummaryAgent /> },

                  // === 次级功能 ===
                  { path: 'dashboard', element: <ProjectMetrics /> },
                  { path: 'data-import', element: <DataImport /> },
                  { path: 'operation-logs', element: <OperationLogs /> },
                  { path: 'dispatch-dev', element: <DispatchDev /> },
                  { path: 'task-policy', element: <TaskPolicyPage /> },
                  { path: 'qrcode-manage', element: <QrcodeManage /> },
                  // 企业微信表格数据源：新增表格 / 测试连接 / 立即同步 / 查看镜像
                  { path: 'wecom-sheets', element: <WecomSheetManage /> },
                  // 公告管理：活动中心数据源（增删改查 + 上下线）
                  { path: 'announcements', element: <AnnouncementManage /> },
                  // 公司工作日历：工作时间 + 法定节假日/调休（工单提醒按接收人工作时间推送）
                  { path: 'work-calendar', element: <WorkCalendarManage /> },
                  // AI 检视台账：周维度 PR 检视覆盖 / 红档意见 / 判定回写
                  { path: 'ai-review-ledger', element: <AiReviewLedgerPage /> },
                  // { path: 'progress', element: <ProgressBoard /> },       // 已并入 ProjectProgress
                  // { path: 'personnel', element: <PersonnelBoard /> },     // 已从导航移除
                  { path: 'project-edit/:id?', element: <ProjectEdit /> },
                  // 录入信息：项目管理「新建项目 → 录入信息」的登记页（新建 /admin/info-entry，
                  // 编辑 /admin/info-entry/:id），六个字段落成 wechat_qrcodes 一行
                  { path: 'info-entry/:id?', element: <InfoEntry /> },
                  // { path: 'project-hr', element: <ProjectHR /> },         // 已从导航移除
                  // 项目管理二级页面：内部并列展示项目导入 + 项目授权，见 ProjectManage.tsx
                  { path: 'project-manage', element: <ProjectManage /> },
                  { path: 'risks', element: <RiskList /> },
                  { path: 'risk-edit/:id?', element: <RiskEdit /> },
                  { path: 'reports', element: <ReportsAnalytics /> },
                  { path: 'users', element: <UserManage /> },
                  { path: 'module-tree', element: <ModuleTreeManage /> },
                  // 责任双树已并入管理页的标签；保留旧地址做重定向
                  { path: 'dual-tree', element: <Navigate to="/admin/module-tree?tab=dual" replace /> },
                  { path: 'org-chart', element: <OrgChart /> },
                  { path: 'roles', element: <RoleManage /> },
                  { path: 'assign-role', element: <AssignRole /> },
                  { path: 'user-setup', element: <UserSetup /> },
                  { path: 'permissions', element: <PermissionManage /> },
                  { path: 'resources', element: <ResourceManage /> },
                  { path: 'file-explorer', element: <FileExplorer /> },
                  { path: 'kb', element: <KnowledgeBase /> },
                  { path: 'kb/supplement', element: <KnowledgeSupplement /> },
                  { path: 'kb/supplement/:id', element: <KnowledgeSupplementDetail /> },
                  { path: 'kb/feedback', element: <AnswerFeedback /> },
                  { path: 'wechat', element: <WechatManage /> },
                  { path: 'wechat-article', element: <WechatArticlePublish /> },
                  { path: 'profile', element: <UserProfile /> },
                  // 奖励管理：转账测试 + 转账单/奖励记录运维（与「其他」入口页同一个 AdminLayout 壳）
                  { path: 'wxpay-rewards', element: <WxpayRewardManage /> },
                ],
              },
            ],
          },
        ],
      },

      // 兼容旧路由 → 统一收敛到工作台
      { path: '/call', element: <Navigate to="/call" replace /> },
      { path: '/call/ai-chat', element: <Navigate to="/call" replace /> },
      { path: '/call/new-ticket', element: <Navigate to="/call" replace /> },
      { path: '/tasks', element: <Navigate to="/tasks" replace /> },
      { path: '/admin', element: <Navigate to="/admin" replace /> },
      { path: '/admin/*', element: <AdminFallback /> },
      { path: '/home', element: <Navigate to="/call" replace /> },
      { path: '*', element: <Navigate to="/call" replace /> },
    ],
  },
], {
  basename: RAW_BASE,
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>
);
