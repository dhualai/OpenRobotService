// ⚠️ 本文件未被应用引用（全仓库没有 import '@/router'）——应用真正使用的路由表是
// src/main.tsx 里内联的那个 createBrowserRouter（带 errorElement / basename / 懒加载兜底）。
// 在此处加路由不会生效：请求会落到 main.tsx 的 /admin/* 兜底（AdminFallback → 跳回 /admin），
// 表现为「点了按钮跳错页」。改路由请改 src/main.tsx；本文件仅作历史留存，
// 由 __tests__/router.test.tsx 中的真实路由表用例守着别再走错地方。
import { lazy } from 'react';
import { createBrowserRouter, Navigate, Outlet } from 'react-router-dom';
import { AuthGuard } from '@/shared/utils/authGuard';
import { UspAccessGuard } from '@/router/UspAccessGuard';

// 懒加载页面
const Login = lazy(() => import('@/pages/Login'));
const NoPermission = lazy(() => import('@/pages/NoPermission'));
const MainLayout = lazy(() => import('@/shared/components/MainLayout'));
const CallView = lazy(() => import('@/pages/call/CallView'));
const HistoryTicketsPage = lazy(() => import('@/pages/call/HistoryTicketsPage'));
const UspReleaseNotes = lazy(() => import('@/pages/call/UspReleaseNotes'));
const TicketDetailPage = lazy(() => import('@/pages/call/TicketDetailPage'));
const TasksView = lazy(() => import('@/pages/tasks/TasksView'));
const TaskDetailPage = lazy(() => import('@/pages/tasks/TaskDetailPage'));
const OperationLogsPage = lazy(() => import('@/pages/tasks/OperationLogsPage'));
const DownloadRedirect = lazy(() => import('@/pages/DownloadRedirect'));

// Admin
const Dashboard = lazy(() => import('@/pages/admin/Dashboard'));
const UspProduct = lazy(() => import('@/pages/admin/UspProduct'));
const OrsProduct = lazy(() => import('@/pages/admin/OrsProduct'));
const AdminEntries = lazy(() => import('@/pages/admin/AdminEntries'));
const DispatchDev = lazy(() => import('@/pages/admin/DispatchDev'));
const AdminLayout = lazy(() => import('@/shared/components/AdminLayout'));

// 仪表盘下钻明细
const TicketStatusDetail = lazy(() => import('@/pages/admin/TicketStatusDetail'));
const ProjectCategoryDetail = lazy(() => import('@/pages/admin/ProjectCategoryDetail'));
const ProjectDetail = lazy(() => import('@/pages/admin/ProjectDetail'));
const TransportEfficiency = lazy(() => import('@/pages/admin/TransportEfficiency'));
// 项目信息管理（项目详细信息）编辑页：项目详情卡右上角「编辑」进入
const ProjectInfoEdit = lazy(() => import('@/pages/admin/ProjectInfoEdit'));

// 三大核心功能（明细列表页）
const TicketMonitor = lazy(() => import('@/pages/admin/TicketMonitor'));
const ProjectProgress = lazy(() => import('@/pages/admin/ProjectProgress'));

// 次级功能
const ProjectMetrics = lazy(() => import('@/pages/admin/ProjectMetrics'));
const DataImport = lazy(() => import('@/pages/admin/DataImport'));
const OperationLogs = lazy(() => import('@/pages/admin/OperationLogs'));
// const ProgressBoard = lazy(() => import('@/pages/admin/ProgressBoard'));   // 已并入 ProjectProgress
// const PersonnelBoard = lazy(() => import('@/pages/admin/PersonnelBoard')); // 已从导航移除
const ProjectEdit = lazy(() => import('@/pages/admin/ProjectEdit'));
// const ProjectHR = lazy(() => import('@/pages/admin/ProjectHR'));           // 已从导航移除
// 项目管理二级页面：上（项目导入 ProjectImport）+ 下（项目授权 ProjectAuth）并列，
// 两个子页面由 ProjectManage.tsx 内部静态引入，不再各自单独挂路由。
const ProjectManage = lazy(() => import('@/pages/admin/ProjectManage'));
const RiskList = lazy(() => import('@/pages/admin/RiskList'));
const RiskEdit = lazy(() => import('@/pages/admin/RiskEdit'));
const ReportsAnalytics = lazy(() => import('@/pages/admin/ReportsAnalytics'));
const UserManage = lazy(() => import('@/pages/admin/UserManage'));
const ModuleTreeManage = lazy(() => import('@/pages/admin/ModuleTreeManage'));
const RoleManage = lazy(() => import('@/pages/admin/RoleManage'));
const AssignRole = lazy(() => import('@/pages/admin/AssignRole'));
const UserSetup = lazy(() => import('@/pages/admin/UserSetup'));
const PermissionManage = lazy(() => import('@/pages/admin/PermissionManage'));
const ResourceManage = lazy(() => import('@/pages/admin/ResourceManage'));
const FileExplorer = lazy(() => import('@/pages/admin/FileExplorer'));
const DailyReportManage = lazy(() => import('@/pages/admin/DailyReportManage'));
const WechatManage = lazy(() => import('@/pages/admin/WechatManage'));
const WechatArticlePublish = lazy(() => import('@/pages/admin/WechatArticlePublish'));

export const router = createBrowserRouter([
  { path: '/login', element: <Login /> },
  { path: '/no-permission', element: <NoPermission /> },
  // 下载中转页：微信内「在浏览器中打开」时，WebView 地址栏需是本页 URL 而非下载链接，
  // 否则微信拦截下载回退到工单页，用户打开的是工单页 URL 而非下载。
  { path: '/download', element: <DownloadRedirect /> },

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
      { path: 'tasks/:id', element: <TaskDetailPage /> },
      { path: 'tasks/:id/operations', element: <OperationLogsPage /> },
      // 责任双树（临时）：从系统任务入口进入，绕开依赖微信后台壳
      { path: 'module-tree', element: <ModuleTreeManage /> },
      {
        path: 'admin',
        element: <Outlet />,
        children: [
          // 默认首页：上中下三段式仪表盘（工单状态 / 跨项目看板 / 待补）
          { index: true, element: <Dashboard /> },
          { path: 'usp', element: <UspAccessGuard><UspProduct /></UspAccessGuard> },
          { path: 'ors', element: <UspAccessGuard><OrsProduct /></UspAccessGuard> },
          // 仪表盘下钻明细：点击状态/分类标签后展示对应列表
          { path: 'dashboard/tickets/:status', element: <TicketStatusDetail /> },
          { path: 'dashboard/projects/:dimension/:key', element: <ProjectCategoryDetail /> },
          // 项目详情：点击项目管理列表条目后展示（原样复用项目详情设计稿，见 pages/admin/ProjectDetail.tsx）
          { path: 'project-detail/:id', element: <ProjectDetail /> },
          // 项目工单卡三格汇总的下钻：只列这一个项目的该类工单（复用仪表盘的明细页，
          // 页面见到路径上的 :id 就把 project_ids 收窄成这一个项目）
          { path: 'project-detail/:id/tickets/:status', element: <TicketStatusDetail /> },
          { path: 'project-detail/:id/transport-efficiency', element: <TransportEfficiency /> },
          // 编辑项目信息（信息树编辑页）：与详情页同为直挂路由（无 AdminLayout 导航壳）
          { path: 'project-detail/:id/edit', element: <ProjectInfoEdit /> },
          // 次级入口：三大功能传统列表页 + 管理员工具
          { path: 'entries', element: <AdminEntries /> },
          {
            element: <AdminLayout />,
            children: [
              // === 三大核心功能 ===
              { path: 'ticket-monitor', element: <TicketMonitor /> },
              { path: 'project-progress', element: <ProjectProgress /> },
              { path: 'daily-reports', element: <DailyReportManage /> },

              // === 次级功能 ===
              { path: 'dashboard', element: <ProjectMetrics /> },
              { path: 'data-import', element: <DataImport /> },
              { path: 'operation-logs', element: <OperationLogs /> },
              { path: 'dispatch-dev', element: <DispatchDev /> },
              // { path: 'progress', element: <ProgressBoard /> },       // 已并入 ProjectProgress
              // { path: 'personnel', element: <PersonnelBoard /> },     // 已从导航移除
              { path: 'project-edit/:id?', element: <ProjectEdit /> },
              // { path: 'project-hr', element: <ProjectHR /> },         // 已从导航移除
              // 项目管理二级页面：内部并列展示项目导入 + 项目授权，见 ProjectManage.tsx
              { path: 'project-manage', element: <ProjectManage /> },
              { path: 'risks', element: <RiskList /> },
              { path: 'risk-edit/:id?', element: <RiskEdit /> },
              { path: 'reports', element: <ReportsAnalytics /> },
              { path: 'users', element: <UserManage /> },
              { path: 'module-tree', element: <ModuleTreeManage /> },
              { path: 'roles', element: <RoleManage /> },
              { path: 'assign-role', element: <AssignRole /> },
              { path: 'user-setup', element: <UserSetup /> },
              { path: 'permissions', element: <PermissionManage /> },
              { path: 'resources', element: <ResourceManage /> },
              { path: 'file-explorer', element: <FileExplorer /> },
              { path: 'wechat', element: <WechatManage /> },
          { path: 'wechat-article', element: <WechatArticlePublish /> },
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
  { path: '/admin/*', element: <Navigate to="/admin" replace /> },
  { path: '/home', element: <Navigate to="/call" replace /> },
  { path: '*', element: <Navigate to="/call" replace /> },
]);
