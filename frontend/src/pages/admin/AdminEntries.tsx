import { lazy, Suspense } from 'react';
import type { ReactNode } from 'react';
import { Navigate, useNavigate, useParams } from 'react-router-dom';
import { Loading, Navbar } from 'tdesign-mobile-react';
import {
  MacUsers, MacTags, MacKeyRound, MacUserCog, MacShuffle, MacScrollText, MacClipboardList,
  MacTable2, MacWallet, MacFileText, MacCalendarDays, MacBuilding2, MacScrollText as MacPublishIcon, MacPuzzle,
} from '@/shared/components/macaronIcons';
import { useAuthStore } from '@/stores/auth';
import { PERM_DISPATCH_DEV } from '@/shared/constants/dispatchDev';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';
import { PERM_PLUGIN_CENTER, PLUGIN_CENTER_ROUTE, canAccessPluginCenter } from '@/shared/constants/pluginCenter';
import { PERM_TASK_POLICY } from '@/pages/admin/TaskPolicyPage';
import { PERM_WECOM_SHEETS } from '@/api/wecomSheets';
import { PERM_WXPAY_ADMIN } from '@/api/wxpay';
import { PERM_ANNOUNCEMENT } from '@/api/announcement';
import { PERM_WORK_CALENDAR } from '@/api/workCalendar';
import { PERM_AI_REVIEW_LEDGER } from '@/api/aiReviewLedger';
import { PERM_LEARNING } from '@/api/learning';

const AdminUserStatistics = lazy(() => import('./AdminUserStatistics'));

interface Entry {
  path: string;
  label: string;
  desc: string;
  icon: ReactNode;
  tone: string;
  /** 外部独立应用地址：走新标签页打开，不走前端路由 */
  external?: string;
}

interface EntryGroup {
  id: string;
  label: string;
  desc?: string;
  icon: ReactNode;
  tone: string;
  /** 一级菜单本身就是外部独立应用时，点击直接新标签页打开（不进二级列表） */
  external?: string;
  /** 一级菜单直接跳前端路由（不走 /admin/entries/:id 二级列表），用于整页独立入口 */
  directPath?: string;
  entries: Entry[];
}

const entryGroups: EntryGroup[] = [
  {
    id: 'users',
    label: '用户与权限',
    icon: <MacUsers />,
    tone: 'blue-1',
    entries: [
      { path: '/admin/users', label: '用户管理', desc: '用户账号CRUD、派单画像', icon: <MacUsers />, tone: 'blue-1' },
      { path: '/admin/roles', label: '角色管理', desc: '角色定义、权限绑定', icon: <MacTags />, tone: 'blue-2' },
      { path: '/admin/permissions', label: '权限管理', desc: '权限项定义、分配', icon: <MacKeyRound />, tone: 'blue-3' },
      { path: '/admin/assign-role', label: '分配角色', desc: '为用户在项目中分配角色', icon: <MacUserCog />, tone: 'blue-2' },
      { path: '/admin/user-setup', label: '设置用户', desc: '迁移用户数据、合并账号', icon: <MacShuffle />, tone: 'blue-3' },
    ],
  },
  {
    id: 'dispatch',
    label: '工单与派单',
    icon: <MacClipboardList />,
    tone: 'blue-2',
    entries: [
      { path: '/admin/module-tree', label: '责任双树', desc: '责任双树（技能/组织）· 部门职责，同一页切换', icon: <MacTags />, tone: 'blue-2' },
      { path: '/admin/task-policy', label: '工单关联规则', desc: '阻塞开关、重复工单状态同步', icon: <MacKeyRound />, tone: 'blue-3' },
    ],
  },
  {
    id: 'operations',
    label: '运营与数据',
    icon: <MacTable2 />,
    tone: 'blue-3',
    entries: [
      { path: '/admin/question-generation', label: '题目生成', desc: 'AI提炼知识点、生成题目与日常题库维护', icon: <MacFileText />, tone: 'blue-2' },
      { path: '/admin/agv-quiz-manage', label: 'AGV 阳光保卫战题库', desc: 'AGV 阳光保卫战题库维护、Excel 批量导入与启停', icon: <MacClipboardList />, tone: 'blue-2' },
      { path: '/admin/qrcode-manage', label: '二维码管理', desc: '带参数二维码批量创建、发布、状态流转', icon: <MacScrollText />, tone: 'blue-3' },
      { path: '/admin/wecom-sheets', label: '企微表格', desc: '企微智能表格接入、测试连接、定时同步', icon: <MacTable2 />, tone: 'blue-2' },
      { path: '/admin/work-calendar', label: '工作日历', desc: '公司工作时间、法定节假日与调休（工单提醒按此推送）', icon: <MacCalendarDays />, tone: 'blue-3' },
      { path: '/admin/announcements', label: '公告管理', desc: '活动中心公告发布、上下线、置顶', icon: <MacFileText />, tone: 'blue-2' },
      { path: '/admin/wxpay-rewards', label: '奖励管理', desc: '转账测试、转账单查单与撤销、奖励记录', icon: <MacWallet />, tone: 'blue-1' },
      { path: '/admin/knowledge/challenges?view=manage', label: '高价值问题管理', desc: '发布问题与悬赏、处理状态及最佳解答', icon: <MacFileText />, tone: 'blue-2' },
      { path: '/admin/wechat-article', label: '微信文章', desc: '服务号图文草稿创建、提交发布、状态查询', icon: <MacPublishIcon />, tone: 'blue-3' },
    ],
  },
  {
    id: 'system',
    label: '系统工具',
    icon: <MacKeyRound />,
    tone: 'blue-4',
    entries: [
      { path: '/admin/operation-logs', label: '操作记录', desc: '操作日志审计与追溯', icon: <MacScrollText />, tone: 'blue-4' },
      { path: '/admin/dispatch-dev', label: '开发者模式', desc: '派单调试、界面图鉴、可达环境、长期记忆', icon: <MacClipboardList />, tone: 'blue-4' },
      { path: '/admin/ai-review-ledger', label: 'AI 检视台账', desc: '每周 PR 检视覆盖、红档意见、采纳率与判定回写', icon: <MacScrollText />, tone: 'blue-4' },
    ],
  },
  {
    // USP 插件中心：独立全屏页（自带底部三 Tab：在线插件开发 / 插件中心 / 我的插件）。
    // 短期仅对部门内部开放：按内部权限显示（admin 通配直通），不向普通用户展示。
    id: 'plugin',
    label: 'USP插件中心',
    desc: 'AI 在线插件开发 · 插件市场 · 我的插件',
    icon: <MacPuzzle />,
    tone: 'blue-3',
    directPath: PLUGIN_CENTER_ROUTE,
    entries: [
      {
        path: PLUGIN_CENTER_ROUTE,
        label: 'USP插件中心',
        desc: 'AI 在线插件开发 · 插件市场 · 我的插件',
        icon: <MacPuzzle />,
        tone: 'blue-3',
      },
    ],
  },
  {
    // 智库（doc-service）：独立微服务，与摇人吧同源挂在 <base>/kb/ 下。
    // 作为「其他」下的一级菜单，点击直接新标签页打开，不再进二级列表。
    id: 'topology',
    label: '功能拓扑',
    desc: '功能拓扑图与模块文档',
    icon: <MacBuilding2 />,
    tone: 'blue-4',
    external: KB_PORTAL_URL,
    entries: [
      {
        path: '/admin/entries/topology',
        label: '功能拓扑',
        desc: '功能拓扑图与模块文档（智库独立服务，与摇人吧同源）',
        icon: <MacBuilding2 />,
        tone: 'blue-4',
        external: KB_PORTAL_URL,
      },
    ],
  },
];

export default function AdminEntries() {
  const navigate = useNavigate();
  const { category } = useParams<{ category: string }>();
  const isAdmin = useAuthStore((state) => state.isAdmin);
  const username = useAuthStore((state) => state.username);
  const name = useAuthStore((state) => state.name);
  const hasPluginPerm = useAuthStore((state) => state.hasPermission(PERM_PLUGIN_CENTER));
  const canShowPluginCenter = canAccessPluginCenter({ isAdmin, hasPermission: hasPluginPerm, name, username });
  const canShowDispatchDev = useAuthStore((state) => state.hasPermission(PERM_DISPATCH_DEV));
  const canShowTaskPolicy = useAuthStore((state) => state.hasPermission(PERM_TASK_POLICY));
  const canShowWecomSheets = useAuthStore((state) => state.hasPermission(PERM_WECOM_SHEETS));
  const canShowWxpayRewards = useAuthStore((state) => state.hasPermission(PERM_WXPAY_ADMIN));
  const canShowAnnouncement = useAuthStore((state) => state.hasPermission(PERM_ANNOUNCEMENT));
  const canShowWorkCalendar = useAuthStore((state) => state.hasPermission(PERM_WORK_CALENDAR));
  const canShowAiReviewLedger = useAuthStore((state) => state.hasPermission(PERM_AI_REVIEW_LEDGER));
  const canManageLearning = useAuthStore((state) => state.hasPermission(PERM_LEARNING));
  const canManageChallenges = useAuthStore((state) => state.canManageKnowledgeChallenges);
  const visibleGroups = entryGroups.map((group) => ({
    ...group,
    entries: group.entries.filter((entry) =>
      (entry.path !== PLUGIN_CENTER_ROUTE || canShowPluginCenter) &&
      (entry.path !== '/admin/dispatch-dev' || canShowDispatchDev) &&
      (entry.path !== '/admin/task-policy' || canShowTaskPolicy) &&
      (entry.path !== '/admin/wecom-sheets' || canShowWecomSheets) &&
      (entry.path !== '/admin/wxpay-rewards' || canShowWxpayRewards) &&
      (entry.path !== '/admin/knowledge/challenges?view=manage' || canManageChallenges) &&
      (entry.path !== '/admin/work-calendar' || canShowWorkCalendar) &&
      (entry.path !== '/admin/ai-review-ledger' || canShowAiReviewLedger) &&
      (entry.path !== '/admin/question-generation' || canManageLearning) &&
      (entry.path !== '/admin/agv-quiz-manage' || canManageLearning) &&
      (entry.path !== '/admin/announcements' || canShowAnnouncement),
    ),
  })).filter((group) => group.entries.length > 0 || group.external);
  const selectedGroup = visibleGroups.find((group) => group.id === category);

  if (category && !selectedGroup) return <Navigate to="/admin/entries" replace />;

  const visibleEntries: Entry[] = selectedGroup?.entries ?? visibleGroups.map((group) => ({
    path: group.directPath ?? `/admin/entries/${group.id}`,
    label: group.label,
    desc: group.desc ?? group.entries.map((entry) => entry.label).join(' · '),
    icon: group.icon,
    tone: group.tone,
    external: group.external,
  }));

  return (
    <div className="admin-view" key={category || 'entries'}>
      <Navbar
        title={selectedGroup?.label ?? '其他'}
        leftArrow
        onLeftClick={() => navigate(selectedGroup ? '/admin/entries' : '/admin')}
        fixed
      />
      <div className="admin-entries-grid">
        {visibleEntries.map((entry) => (
          <button
            key={entry.path}
            type="button"
            className="admin-entries-card"
            data-tone={entry.tone}
            onClick={() => {
              // 外部独立应用（如智库）：新标签页打开，不进前端路由
              if (entry.external) { window.open(entry.external, '_blank', 'noopener,noreferrer'); return; }
              navigate(entry.path);
            }}
          >
            <span className="admin-entries-card__icon">{entry.icon}</span>
            <span className="admin-entries-card__body">
              <span className="admin-entries-card__label">{entry.label}</span>
              <span className="admin-entries-card__desc">{entry.desc}</span>
            </span>
          </button>
        ))}
      </div>
      {selectedGroup?.id === 'users' && (
        <Suspense fallback={<div className="admin-entries-stats"><Loading text="加载用户统计..." /></div>}>
          <AdminUserStatistics />
        </Suspense>
      )}
    </div>
  );
}
