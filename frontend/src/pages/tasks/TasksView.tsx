// 系统任务（供给视角）—— 上：AI 任务助手 / 下：工单卡片列表
// 马卡龙极简风格（参考 macaron-minimal-ui 设计）：胶囊筛选 + 灰阶卡片信息层级；
// 「待我处理」为按天时间轴。跨视图流转：消费 ticketDraft 自动建单。
import { useState, useEffect, useCallback, useMemo, useRef, memo } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate, useLocation, useSearchParams } from 'react-router-dom';
import { navigateInWechat, setupWechatShare } from '@/shared/utils/wechatJsSdk';
import { setShareMeta, shareImageUrl } from '@/shared/utils/shareMeta';
import {
  captureTasksListScrollFromDom,
  clearTasksListScroll,
  restoreTasksListScrollFromDom,
} from '@/shared/utils/tasksListScroll';
import {
  buildTasksListCacheKeyFromState,
  readTasksListCache,
  writeTasksListCache,
} from '@/pages/tasks/tasksListCache';
import { Navbar, Toast, Loading, Popup, Button, Textarea, Form, FormItem, Switch } from 'tdesign-mobile-react';
import ClearableInput from '@/shared/components/ClearableInput';
import TitleEllipsis from '@/shared/components/TitleEllipsis';
import AvatarImg from '@/shared/components/AvatarImg';
import ParticipantStack, { type ParticipantItem } from '@/shared/components/ParticipantStack';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { POLL_INTERVAL_MS } from '@/config/poll';
import Pagination from '@/shared/components/Pagination';
import UserAvatarMenu from '@/shared/components/UserAvatarMenu';
import { useWorkbenchStore } from '@/stores/workbench';
import { useAuthStore } from '@/stores/auth';
import { normalizeStatus, STATUS_DISPLAY_MAP, PRIORITY_DISPLAY_MAP, TICKET_TYPE_DISPLAY_MAP, TICKET_TYPE_VALUE_MAP } from '@/shared/constants/ticket';
import { formatDateTime } from '@/shared/utils/url';
// 相关性分类过滤条件：列表查询与分类角标计数共用（底部导航「待我处理」角标复用同一口径）
import { buildRelevanceFilters, buildStatusFilterConditions, DEFAULT_STATUS_BY_GROUP, statusGroup, type TicketFilterCondition } from '@/shared/utils/ticketFilters';
import { Search, Calendar, SlidersHorizontal, ChevronDown, ChevronLeft, Star, Check, CheckCheck, Plus, Minus, ArrowDown } from 'lucide-react';
import type { DepRef, RelationRow } from './task-graph';
import { buildFlatRefs, buildRelationRows, parentIds } from './task-graph';
import { getProductTicketTone } from './taskCardTone';
import PersonArrow from '@/shared/components/PersonArrow';
import { isSameUser } from '@/shared/utils/userIdentity';
import { avatarUrl } from '@/api/profile';
import SubscriptionReminder from '@/shared/components/SubscriptionReminder';
import { getMyProjects, type ProjectItem } from '@/api/projects';
import { uploadCommentAttachment, dismissRelatedTicket } from '@/api/ticket';
import type { OnBehalfCandidate } from '@/api/ticket';
import OnBehalfSelect from '@/shared/components/OnBehalfSelect';
import ProjectSelect from '@/shared/components/ProjectSelect';
import UserSelect from '@/shared/components/UserSelect';
import { toggleTaskFollow } from '@/api/taskFollow';
import TaskCategoryTabs from '@/shared/components/TaskCategoryTabs';

/** 远程方式选项：默认空（无需填），可选 ToDesk / 向日葵 / 其他 */
const REMOTE_TYPE_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '无需远程（默认）' },
  { value: 'todesk', label: 'ToDesk' },
  { value: 'sunflower', label: '向日葵' },
  { value: 'other', label: '其他' },
];

interface Ticket {
  id: string; title: string; description: string; status: string; priority: string;
  ticket_type: string; project_name?: string; assignee_name?: string; reporter_name?: string;
  contact?: string; created_at: string; updated_at: string;
  /** 最晚解决时间（naive UTC 串，见后端 TicketListItemResponse.deadline_at） */
  deadline_at?: string | null;
  /** 扩展元数据：知识补充工单带 ticket_kind=kb_supplement / kb_no（卡片标签用） */
  metadata_info?: Record<string, unknown>;
  created_by?: string; created_by_name?: string;
  assigned_to?: string; assigned_to_name?: string;
  /** 评论区参与讨论人员（头像堆叠；后端已按评论数→评论时间降序排好，见 participant_service） */
  participants?: ParticipantItem[];
  // 阶段性协商（用于「轮到我且未达成一致」标识）
  curr_step_id?: number | null;
  curr_step_name?: string | null;
  curr_step_agreed?: boolean;
  review_pending_mine?: boolean;
  step_last_updated_by?: 'assigned' | 'creator' | null;
  // 当前登录用户是否已关注（卡片星标）
  is_followed?: boolean;
  // ── 代他人提单（代理提单）：列表卡片关系胶囊 +「待你跟进」角标 ──
  proxy_relation_status?: 'pending' | 'acknowledged' | 'declined' | null;
  proxy_agent_name?: string | null;
  proxy_principal_name?: string | null;
  is_proxy_agent?: boolean;
  is_principal?: boolean;
  /** 我是本单接单人：可见「谁代谁提单」胶囊（后端下发，前端不自行判定） */
  is_proxy_assignee?: boolean;
  // ── 关系列表字段（后端 TaskListItemResponse 下发，暂为可选） ──
  parent_id?: number;
  predecessor_ids?: number[];
  child_count?: number;
  child_done?: number;
}

/** username / user_id → avatar_resource_id 的查找表；缺失时回退为首字母头像 */
type AvatarMap = Map<string, number>;

const pageSize = 20;

// 默认选中的任务状态：草稿 / 待处理 / 进行中 / 暂停请求中 / 已挂起 / 已解决（排除 已取消 / 已关闭）
// 「与我相关」额外保留已关闭的知识补充单，见 buildStatusFilterConditions。
const ALL_STATUS_VALUES: string[] = Object.keys(STATUS_DISPLAY_MAP);
// 优先级默认全选（low / medium / high / urgent）
const ALL_PRIORITY_VALUES: string[] = Object.keys(PRIORITY_DISPLAY_MAP);
// 工单类型默认全选（bug / feature / support / problem / other）
// 取 TICKET_TYPE_VALUE_MAP 的值集（与后端 TaskType 枚举一致），排除仅做展示用的 question 别名
const ALL_TYPE_VALUES: string[] = Object.values(TICKET_TYPE_VALUE_MAP);

// 「工作分类」产品工单 = 需求单 / 缺陷（BUG）单 / 版本单，其余工单类型归项目工单
const PRODUCT_WORK_TYPES: string[] = ['requirement', 'bug', 'release'];
// 「已到期」口径：截止时间已过且状态仍在办（不含 resolved/closed/cancelled/archived 等终态），
// 与后端 get_user_ticket_stats / 「已到期优先」排序的 overdueFirst 口径一致
const OVERDUE_STATUSES: string[] = ['new', 'in_progress', 'pending_requested', 'pending'];

// 业务周期选项：默认「本周」（按本周过滤）；下拉可切换 不限 / 本周 / 本月 / 本年；value 为空 = 不限
const BIZ_CYCLE_OPTIONS: Array<{ value: '' | 'week' | 'month' | 'year'; label: string }> = [
  { value: '', label: '不限' },
  { value: 'week', label: '本周' },
  { value: 'month', label: '本月' },
  { value: 'year', label: '本年' },
];

// 「我参与过」细分选项（图 1 红框样式：切到「我参与过」后展示，默认「我项目的」）；
// 过滤口径见 ticketFilters.buildRelevanceFilters 的 participated 分支
const PARTICIPATED_SUB_OPTIONS: Array<{ value: 'created' | 'assigned' | 'commented' | 'followed' | 'project'; label: string }> = [
  { value: 'created', label: '我创建的' },
  { value: 'assigned', label: '我处理过的' },
  { value: 'commented', label: '我评论的' },
  { value: 'followed', label: '我关注的' },
  { value: 'project', label: '我项目的' },
];
// 入口按钮文案：与当前周期一致；默认（week）显示「本周」，选「不限」显示「不限」
const bizCycleLabel = (cycle: string): string =>
  BIZ_CYCLE_OPTIONS.find((o) => o.value === cycle)?.label || '本周';

// 本地时间补零格式化（YYYY-MM-DDTHH:mm，供 toBoundaryISO 转 naive UTC）
const fmtLocalDatetime = (d: Date): string => {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

// 业务周期起止（本地时区边界 → naive UTC 串，与后端 DATETIME 列直接可比）：
// 周 = 本周一 00:00 → 下周一 00:00；月 = 本月 1 日 → 下月 1 日；年 = 1 月 1 日 → 次年 1 月 1 日
const bizCycleRange = (cycle: 'week' | 'month' | 'year'): { start: string; end: string } => {
  const now = new Date();
  const start = new Date(now);
  const end = new Date(now);
  if (cycle === 'week') {
    const dayFromMonday = (start.getDay() + 6) % 7;
    start.setDate(start.getDate() - dayFromMonday);
    start.setHours(0, 0, 0, 0);
    end.setTime(start.getTime());
    end.setDate(end.getDate() + 7);
  } else if (cycle === 'month') {
    start.setDate(1);
    start.setHours(0, 0, 0, 0);
    end.setTime(start.getTime());
    end.setMonth(end.getMonth() + 1);
  } else {
    start.setMonth(0, 1);
    start.setHours(0, 0, 0, 0);
    end.setTime(start.getTime());
    end.setFullYear(end.getFullYear() + 1);
  }
  return {
    start: toBoundaryISO(fmtLocalDatetime(start), false),
    end: toBoundaryISO(fmtLocalDatetime(end), false),
  };
};

// 从 URL 查询参数解析筛选状态的工具函数
const parseFilterFromUrl = (params: URLSearchParams) => {
  const rawRelevance = params.get('relevance') || 'mine';
  const defaults = DEFAULT_STATUS_BY_GROUP[statusGroup(rawRelevance)];
  const rawStatus = params.get('status');
  // 约定：URL 中缺失 status 时使用默认值；status=all 表示全部选中（无状态过滤）；否则按逗号分隔解析
  let statusFilter: string[];
  if (rawStatus === null) {
    statusFilter = defaults;
  } else if (rawStatus === 'all') {
    statusFilter = [...ALL_STATUS_VALUES];
  } else {
    const parsed = rawStatus.split(',').map((s) => s.trim()).filter(Boolean);
    statusFilter = parsed.length > 0 ? parsed : defaults;
  }
  // 优先级多选：缺失或 'all' 视为全选，否则按逗号分隔解析
  const rawPriority = params.get('priority');
  let priorityFilter: string[];
  if (rawPriority === null || rawPriority === 'all') {
    priorityFilter = [...ALL_PRIORITY_VALUES];
  } else {
    const parsed = rawPriority.split(',').map((s) => s.trim()).filter(Boolean);
    priorityFilter = parsed.length > 0 ? parsed : [...ALL_PRIORITY_VALUES];
  }
  // 工单类型多选：缺失或 'all' 视为全选，否则按逗号分隔解析
  const rawType = params.get('type');
  let typeFilter: string[];
  if (rawType === null || rawType === 'all') {
    typeFilter = [...ALL_TYPE_VALUES];
  } else {
    const parsed = rawType.split(',').map((s) => s.trim()).filter(Boolean);
    typeFilter = parsed.length > 0 ? parsed : [...ALL_TYPE_VALUES];
  }
  // 相关性分类已简化为两个 tab（待我处理 / 我参与过）；URL 中的旧分类值（related/followed 等）
  // 统一回退为「待我处理」，避免旧链接进入无选项可点的死状态。
  const rawRelevanceParam = params.get('relevance') || 'mine';
  const normalizedRelevance = rawRelevanceParam === 'participated' ? 'participated' : 'mine';
  // 业务周期：默认「本周」（按本周过滤）；week/month/year 之一；cycle=all 表示不限
  const rawBizCycleParam = params.get('cycle');
  const bizCycle = rawBizCycleParam === 'all'
    ? ''
    : (['week', 'month', 'year'] as const).includes(rawBizCycleParam as 'week')
      ? rawBizCycleParam as string
      : 'week';
  // 工作分类：记录被取消的分类（product = 排除产品工单只显项目；project = 排除项目工单只显产品）；空 = 全部
  const rawBizCategory = params.get('category') || '';
  const bizCategory = rawBizCategory === 'product' || rawBizCategory === 'project' ? rawBizCategory : '';
  // 「我参与过」细分：created/assigned/commented/followed/project；默认 project（我项目的）
  const rawSubParam = params.get('sub');
  const subFilter = (['created', 'assigned', 'commented', 'followed', 'project'] as const).includes(rawSubParam as 'created')
    ? rawSubParam as string
    : 'project';
  return {
    search: params.get('q') || '',
    statusFilter,
    priorityFilter,
    typeFilter,
    relevanceFilter: normalizedRelevance,
    bizCycle,
    bizCategory,
    subFilter,
    // 项目过滤：空数组表示「全部」（不过滤）；URL 为逗号分隔项目 id（兼容旧的单 id）
    projectFilter: (params.get('project') || '').split(',').map((s) => s.trim()).filter(Boolean),
    // 处理人过滤：空字符串表示「全部」（不过滤）；值为处理人 username
    assigneeFilter: params.get('assignee') || '',
    // 创建人过滤：空字符串表示「全部」（不过滤）；值为创建人 username
    creatorFilter: params.get('creator') || '',
    // 时间过滤：空字符串表示不限制；值为 YYYY-MM-DDTHH:mm（精确到分钟）
    createdStart: params.get('createdStart') || '',
    createdEnd: params.get('createdEnd') || '',
    resolvedStart: params.get('resolvedStart') || '',
    resolvedEnd: params.get('resolvedEnd') || '',
    closedStart: params.get('closedStart') || '',
    closedEnd: params.get('closedEnd') || '',
    page: parseInt(params.get('page') || '1', 10),
    sortBy: params.get('sort') || 'priority',
    sortOrder: params.get('order') || 'desc',
    // 视图：URL > localStorage > 默认关系列表（用户选过平铺后应记住，不要每次回默认）
    view: parseTasksViewParam(params.get('view')) ?? readStoredTasksView(),
  };
};

const TASKS_VIEW_PREF_KEY = 'ors:tasks-list-view';

function parseTasksViewParam(raw: string | null): 'flat' | 'relation' | null {
  return raw === 'flat' || raw === 'relation' ? raw : null;
}

function readStoredTasksView(): 'flat' | 'relation' {
  try {
    const v = localStorage.getItem(TASKS_VIEW_PREF_KEY);
    if (v === 'flat' || v === 'relation') return v;
  } catch { /* 隐私模式等 */ }
  return 'relation';
}

function writeStoredTasksView(view: 'flat' | 'relation'): void {
  try {
    localStorage.setItem(TASKS_VIEW_PREF_KEY, view);
  } catch { /* ignore */ }
}

// 数组对比：判断两个无序数组是否包含相同元素
const sameSet = (a: string[], b: string[]) =>
  a.length === b.length && a.every((v) => b.includes(v));

// 工单列表数据级比较：id/更新时间/状态/协商字段一致即视为未变化。
// 轮询回包去重用——数据没变时复用旧数组引用，配合 TicketCard memo 跳过整列表重渲染。
const sameTicketItems = (a: Ticket[], b: Ticket[]) =>
  a.length === b.length &&
  a.every((t, i) => {
    const o = b[i];
    return t.id === o.id && t.updated_at === o.updated_at && t.status === o.status
      && t.curr_step_id === o.curr_step_id && t.curr_step_agreed === o.curr_step_agreed
      && t.review_pending_mine === o.review_pending_mine && t.step_last_updated_by === o.step_last_updated_by
      && !!t.is_followed === !!o.is_followed;
  });

// 角标计数浅比较：键集与值完全一致即视为未变化
const sameCounts = (a: Record<string, number>, b: Record<string, number>) => {
  const ka = Object.keys(a);
  const kb = Object.keys(b);
  return ka.length === kb.length && ka.every((k) => a[k] === b[k]);
};

// 创建时间起止统一使用原生 datetime-local：PC 为浏览器日期面板，移动端自动唤起系统原生滚轮选择器
//（tdesign DateTimePicker 拖动时存在跳变问题，已弃用）

// 创建/解决/关单时间边界值归一化为后端可比的 **naive UTC datetime 串**：
//
// 背景：
//   前端 datetime-local 输入是浏览器本地时间（无时区），比如北京用户选 10:00 实际是 UTC 02:00；
//   后端 DB DATETIME 列存的是 naive UTC（会话 SET time_zone='+00:00'）；
//   之前直接把本地时间拼串传给后端 → 跟 UTC 列比较 → 差 8 小时，有工单被错误过滤。
//
// 修复：按本地时间补完秒级边界 → 用 getUTC*() 提取 UTC 年月日时分秒 → 拼为 naive UTC 串。
// 输出格式 "YYYY-MM-DDTHH:mm:ss"，与 DB DATETIME 列存储格式完全一致，后端现有字符串比较逻辑无需改动。
//
// 例（北京时区 +8）：
//   用户选 2026-12-18T10:00（起始）→ 输出 "2026-12-18T02:00:00"
//   用户选 2026-12-18（仅日期）（结束）→ 输出 "2026-12-18T15:59:59"
const toBoundaryISO = (v: string, end: boolean): string => {
  if (!v) return '';
  // 补完秒级边界：仅日期 → 本地 00:00:00 / 23:59:59；含时分 → 本地补 :00 / :59
  const local = v.length === 10
    ? `${v}T${end ? '23:59:59' : '00:00:00'}`
    : `${v}${end ? ':59' : ':00'}`;
  // 无时区字符串 → 浏览器按本地时间解析（正是我们要的）
  const d = new Date(local);
  if (isNaN(d.getTime())) return '';
  // 提取 UTC 各分量，拼为 naive datetime 串（与 DB DATETIME 列格式完全一致）
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`
    + `T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
};
// 安全调用原生 datetime-local 的 showPicker（点击整框即弹起选择器，浏览器不支持时静默回退到点击默认行为）
const openNativePicker = (el: HTMLInputElement | null) => {
  if (!el) return;
  const input = el as HTMLInputElement & { showPicker?: () => void };
  // 优先 showPicker（PC 浏览器面板 / Android 滚轮），不支持或被拒时退回 focus（iOS Safari 唤起原生滚轮）
  try {
    if (typeof input.showPicker === 'function') input.showPicker();
    else input.focus();
  } catch {
    try { input.focus(); } catch { /* 忽略 */ }
  }
};

// 日期区间字段（创建/解决/关单时间共用）：原生 datetime-local + 「起始/终止时间」占位覆盖层。
// startRef/endRef 由调用方持有，用于点击整框即唤起原生选择器（openNativePicker）。
type DateRangeFieldProps = {
  startValue: string;
  endValue: string;
  onStartChange: (v: string) => void;
  onEndChange: (v: string) => void;
  startRef: { current: HTMLInputElement | null };
  endRef: { current: HTMLInputElement | null };
};
function DateRangeField({ startValue, endValue, onStartChange, onEndChange, startRef, endRef }: DateRangeFieldProps) {
  return (
    <div className="filter-menu__date-range">
      <div className="filter-menu__date-field">
        <input
          ref={startRef}
          type="datetime-local"
          className={`filter-menu__date-input${startValue ? '' : ' filter-menu__date-input--empty'}`}
          step={60}
          value={startValue}
          max={endValue || undefined}
          onChange={(e) => onStartChange(e.target.value)}
          onClick={() => openNativePicker(startRef.current)}
        />
        {!startValue && <span className="filter-menu__date-placeholder">起始时间</span>}
      </div>
      <span className="filter-menu__date-sep">至</span>
      <div className="filter-menu__date-field">
        <input
          ref={endRef}
          type="datetime-local"
          className={`filter-menu__date-input${endValue ? '' : ' filter-menu__date-input--empty'}`}
          step={60}
          value={endValue}
          min={startValue || undefined}
          onChange={(e) => onEndChange(e.target.value)}
          onClick={() => openNativePicker(endRef.current)}
        />
        {!endValue && <span className="filter-menu__date-placeholder">终止时间</span>}
      </div>
    </div>
  );
}

// 将筛选状态同步到 URL 查询参数的工具函数
const buildFilterParams = (filter: {
  search: string; statusFilter: string[]; priorityFilter: string[]; typeFilter: string[];
  relevanceFilter: string; projectFilter: string[]; assigneeFilter: string; creatorFilter: string;
  bizCycle: string; bizCategory: string;
  subFilter: string;
  createdStart: string; createdEnd: string; resolvedStart: string; resolvedEnd: string; closedStart: string; closedEnd: string;
  page: number; sortBy: string; sortOrder: string; view: 'flat' | 'relation';
}) => {
  const params = new URLSearchParams();
  if (filter.search) params.set('q', filter.search);
  // 与默认值一致时省略 status 参数，保持 URL 简洁
  if (!sameSet(filter.statusFilter, DEFAULT_STATUS_BY_GROUP[statusGroup(filter.relevanceFilter)])) {
    if (sameSet(filter.statusFilter, ALL_STATUS_VALUES)) {
      params.set('status', 'all');
    } else if (filter.statusFilter.length > 0) {
      params.set('status', filter.statusFilter.join(','));
    }
    // statusFilter 为空时不设置参数（等同于默认值，避免空 status=）
  }
  // 优先级：全选时省略；否则按逗号分隔输出（空数组不设置参数，等同于默认全选）
  if (filter.priorityFilter.length > 0 && !sameSet(filter.priorityFilter, ALL_PRIORITY_VALUES)) {
    params.set('priority', filter.priorityFilter.join(','));
  }
  // 工单类型：全选时省略；否则按逗号分隔输出（空数组不设置参数，等同于默认全选）
  if (filter.typeFilter.length > 0 && !sameSet(filter.typeFilter, ALL_TYPE_VALUES)) {
    params.set('type', filter.typeFilter.join(','));
  }
  if (filter.relevanceFilter !== 'mine') params.set('relevance', filter.relevanceFilter);
  // 业务周期：默认「本周」不写 URL；「不限」写 cycle=all（区分于缺失=默认本周）
  if (filter.bizCycle === '') params.set('cycle', 'all');
  else if (filter.bizCycle !== 'week') params.set('cycle', filter.bizCycle);
  if (filter.bizCategory) params.set('category', filter.bizCategory);
  // 「我参与过」细分：默认「我项目的」不写 URL，其余细分写入
  if (filter.subFilter && filter.subFilter !== 'project') params.set('sub', filter.subFilter);
  // 项目过滤：非空时才输出（空 = 全部）；多个 id 用逗号拼接
  if (filter.projectFilter.length > 0) params.set('project', filter.projectFilter.join(','));
  // 处理人过滤：非空时才输出（空 = 全部）
  if (filter.assigneeFilter) params.set('assignee', filter.assigneeFilter);
  if (filter.creatorFilter) params.set('creator', filter.creatorFilter);
  // 创建时间过滤：非空时才输出（空 = 不限制）
  if (filter.createdStart) params.set('createdStart', filter.createdStart);
  if (filter.createdEnd) params.set('createdEnd', filter.createdEnd);
  if (filter.resolvedStart) params.set('resolvedStart', filter.resolvedStart);
  if (filter.resolvedEnd) params.set('resolvedEnd', filter.resolvedEnd);
  if (filter.closedStart) params.set('closedStart', filter.closedStart);
  if (filter.closedEnd) params.set('closedEnd', filter.closedEnd);
  if (filter.page > 1) params.set('page', String(filter.page));
  if (filter.sortBy !== 'priority') {
    params.set('sort', filter.sortBy);
    params.set('order', filter.sortOrder);
  }
  // 默认关系列表不写 URL；平铺写出，返回/刷新才能保持
  if (filter.view === 'flat') params.set('view', 'flat');
  return params.toString();
};

// 解析 deadline_at（naive UTC 串）为毫秒时间戳：无时区后缀时补 Z 按 UTC 解析，
// 避免被浏览器当本地时间误判（提前 8 小时判为已到期）。
const parseDeadlineMs = (v: string): number => {
  const normalized = /(Z|[+-]\d{2}:\d{2})$/.test(v) ? v : `${v}Z`;
  return Date.parse(normalized);
};

// 马卡龙极简工单卡片：状态为唯一带色文字（蓝阶），优先级蓝阶色块，
// 头像统一灰底白字（无头像时）/ 圆形头像图片（有 avatar_resource_id 时），
// 信息层级靠字号与字重区分（参考 macaron-minimal-ui 设计）。
// memo 包装：轮询回包数据不变时（sameTicketItems 复用旧引用）跳过卡片重渲染。
const TicketCard = memo(function TicketCard({ t, onOpen, avatarMap, currentUserId, currentUsername, onToggleFollow, onLocateParticipant, dep, toggle, childSummary, dismissible, onDismissRelated, overdueHighlight }: { t: Ticket; onOpen: (id: string) => void; avatarMap?: AvatarMap; currentUserId?: string; currentUsername?: string; onToggleFollow?: (id: string, follow: boolean) => void; onLocateParticipant?: (id: string, p: ParticipantItem) => void; dep?: DepRef<Ticket> | null; toggle?: { expanded: boolean; onToggle: () => void }; childSummary?: { done: number; total: number }; dismissible?: boolean; onDismissRelated?: (id: string) => void; overdueHighlight?: boolean }) {
  const creator = t.created_by_name || t.created_by || '-';
  const assignee = t.assigned_to_name || t.assigned_to || '-';
  // 「已到期」：截止时间已过且状态仍在办（口径与后端 overdueFirst 排序一致）。
  const isOverdue = !!t.deadline_at
    && OVERDUE_STATUSES.includes(t.status)
    && parseDeadlineMs(t.deadline_at) < Date.now();
  // 右上角类型标签文案（图 1 样式：收藏星标左侧）：知识补充单显示「知识补充 · #kb号」，其余显示工单类型名
  const isKbSupplement = t.metadata_info?.ticket_kind === 'kb_supplement';
  const kbNo = t.metadata_info?.kb_no;
  const typeTagLabel = isKbSupplement
    ? `知识补充${typeof kbNo === 'number' ? ` · #${kbNo}` : ''}`
    : TICKET_TYPE_DISPLAY_MAP[t.ticket_type] || t.ticket_type || '其他';
  // 收集需要从参与人堆叠中排除的身份 key：处理人 + 发起人（他们有独立展示区，
  // 如果也发过评论会被后端纳入 participants，重复显示头像）。
  // 同时覆盖 username / user_id / 显示名三种口径，防止数据库混用导致漏排除。
  const _excludedKeys = new Set<string>();
  if (t.assigned_to) _excludedKeys.add(t.assigned_to);
  if (t.assigned_to_name) _excludedKeys.add(t.assigned_to_name);
  if (t.created_by) _excludedKeys.add(t.created_by);
  if (t.created_by_name) _excludedKeys.add(t.created_by_name);
  const participants = (t.participants || [])
    .filter(Boolean)
    .filter((p) => !_excludedKeys.has(p.username) && !_excludedKeys.has(p.name || ''));
  const creatorAvatarId = t.created_by ? avatarMap?.get(t.created_by) : undefined;
  const assigneeAvatarId = t.assigned_to ? avatarMap?.get(t.assigned_to) : undefined;

  // 「轮到我且未达成一致」：当前用户是提单人/处理人、工单进入阶段性协商、
  // 最近一次 step 操作来自对方（或尚无操作且我是处理人）、且尚未协商一致。
  // 身份比对与详情页同口径：created_by/assigned_to 可能存 user_id 或 username，需双重匹配。
  const isCreator = isSameUser(t.created_by, currentUserId, currentUsername);
  const isAssignee = isSameUser(t.assigned_to, currentUserId, currentUsername);
  // 代他人提单：被代理人（已确认跟进）与代理人同侧，代表问题方（决策 7）。
  // 视角标记优先后端下发字段（与详情页同口径），避免前端自拼判定在重名/id 混用时判错。
  const isPrincipal = Boolean(t.is_principal) && t.proxy_relation_status === 'acknowledged';
  const creatorSide = isCreator || isPrincipal;
  const lastStepBy = t.step_last_updated_by;
  const myTurn = (!lastStepBy && isAssignee)
    || (lastStepBy === 'assigned' && creatorSide)
    || (lastStepBy === 'creator' && isAssignee);
  const stepPendingMyResponse = !!t.curr_step_id
    && !t.curr_step_agreed
    && (t.status === 'new' || t.status === 'in_progress')
    && myTurn;
  const stepPendingOpponentResponse = !!t.curr_step_id
    && !t.curr_step_agreed
    && (t.status === 'new' || t.status === 'in_progress')
    && !myTurn;

  return (
    <div
      data-testid={`task-card-${t.id}`}
      className={`task-card2${overdueHighlight && isOverdue ? ' task-card2--overdue-flash' : ''}`}
      data-ticket-type={t.ticket_type}
      data-product-tone={getProductTicketTone(t)}
      onClick={() => onOpen(t.id)}
    >
      {/* 「已到期」角标（图 2 样式）：贴在卡片左上角边框上（半悬在边框外），配合红色闪烁边框提醒优先处理 */}
      {overdueHighlight && isOverdue && (
        <span className="task-card2__overdue-tag" title="已超过最晚解决时间">已到期</span>
      )}
      <div className="task-card2__head" style={dep ? { position: 'relative' } : undefined}>
        {/* 依赖引用行：水平居中在 status 标签与 type/star 之间 */}
        {dep && (
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              position: 'absolute', left: '50%', transform: 'translateX(-50%)',
              display: 'flex', alignItems: 'center', gap: 3,
              minWidth: 0, overflow: 'hidden', whiteSpace: 'nowrap',
              fontSize: 11, color: 'var(--text-muted)',
              pointerEvents: 'auto',
              maxWidth: '40%',
            }}
            aria-label="依赖关系"
          >
            {dep.prevMore && <span style={{ opacity: 0.6 }}>…</span>}
            {dep.prev && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); onOpen(dep.prev!.id); }}
                style={{
                  padding: '0 3px', border: 'none', background: 'transparent',
                  color: 'var(--brand)', fontWeight: 600, cursor: 'pointer',
                  fontFamily: 'inherit', fontSize: 'inherit',
                }}
              >
                #{String(dep.prev.id).slice(0, 8)}
              </button>
            )}
            {(dep.prev || dep.prevMore) && <span style={{ opacity: 0.6 }}>→</span>}
            <span style={{ fontWeight: 700, color: 'var(--brand)' }}>#{String(t.id).slice(0, 8)}</span>
            {(dep.next || dep.nextMore) && <span style={{ opacity: 0.6 }}>→</span>}
            {dep.next && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); onOpen(dep.next!.id); }}
                style={{
                  padding: '0 3px', border: 'none', background: 'transparent',
                  color: 'var(--brand)', fontWeight: 600, cursor: 'pointer',
                  fontFamily: 'inherit', fontSize: 'inherit',
                }}
              >
                #{String(dep.next.id).slice(0, 8)}
              </button>
            )}
            {dep.nextMore && <span style={{ opacity: 0.6 }}>…</span>}
          </div>
        )}
        <div className="task-card2__head-tags" style={dep ? { flex: '0 0 auto', width: '45%', minWidth: 0 } : undefined}>
          {/* 展开/折叠子工单按钮（仅关系视图 + 有子工单时出现） */}
          {toggle && (
            <button
              type="button"
              aria-expanded={toggle.expanded}
              aria-label={toggle.expanded ? `收起 ${t.id} 的子工单` : `展开 ${t.id} 的子工单`}
              onClick={(e) => { e.stopPropagation(); toggle.onToggle(); }}
              style={{
                display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                width: 22, height: 22, flexShrink: 0,
                marginRight: 4, borderRadius: 4,
                border: '1px solid var(--border)',
                background: 'var(--bg-card)',
                color: 'var(--text-muted)',
                cursor: 'pointer',
              }}
            >
              {toggle.expanded ? <Minus size={14} strokeWidth={2.4} /> : <Plus size={14} strokeWidth={2.4} />}
            </button>
          )}
          {/* 需求单：step 是最核心的进度标识，放在状态标签左侧 */}
          {t.ticket_type === 'requirement' && t.curr_step_name && (
            <span
              title={`需求单当前阶段：${t.curr_step_name}`}
              style={{
                fontSize: 11.5, padding: '4px 10px', borderRadius: 999,
                background: 'var(--product-ticket-soft, var(--requirement-soft))', color: 'var(--product-ticket-text, var(--requirement-text))',
                fontWeight: 700, whiteSpace: 'nowrap',
              }}
            >
              {t.curr_step_name}
            </span>
          )}
          {/* 版本单：step 同样高亮突出 */}
          {t.ticket_type === 'release' && t.curr_step_name && (
            <span
              title={`版本单当前阶段：${t.curr_step_name}`}
              style={{
                fontSize: 11.5, padding: '4px 10px', borderRadius: 999,
                background: 'var(--product-ticket-soft, var(--release-soft))', color: 'var(--product-ticket-text, var(--release-text))',
                fontWeight: 700, whiteSpace: 'nowrap',
              }}
            >
              {t.curr_step_name}
            </span>
          )}
          {/* 基线缺陷（FIX）：step 高亮突出 */}
          {t.ticket_type === 'fix' && t.curr_step_name && (
            <span
              title={`基线缺陷当前阶段：${t.curr_step_name}`}
              style={{
                fontSize: 11.5, padding: '4px 10px', borderRadius: 999,
                background: 'var(--product-ticket-soft, var(--fix-soft))', color: 'var(--product-ticket-text, var(--fix-text))',
                fontWeight: 700, whiteSpace: 'nowrap',
              }}
            >
              {t.curr_step_name}
            </span>
          )}
          <span className="task-card2__status-tag" data-status={(t.status || '').toLowerCase()}>
            {normalizeStatus(t.status)}
          </span>
          <span className="task-card2__priority" data-priority={(t.priority || '').toLowerCase()}>
            {PRIORITY_DISPLAY_MAP[t.priority] || t.priority || '中'}
          </span>

          {/* 代他人提单：待我跟进（品牌色圆点角标，与底部导航角标同配色） */}
          {t.is_principal && t.proxy_relation_status === 'pending' && (
            <span
              className="proxy-card-pill proxy-card-pill--pending"
              title="他人代你提交的工单，待你确认跟进"
            >
              <span className="proxy-card-pill__dot" />
              待你跟进
            </span>
          )}
          {stepPendingMyResponse && t.ticket_type !== 'requirement' && t.ticket_type !== 'release' && t.ticket_type !== 'fix' && (
            <span
              title="阶段性协商轮到你操作，且双方尚未达成一致"
              style={{
                display: 'inline-flex', alignItems: 'center', gap: 4,
                padding: '2px 8px', borderRadius: 999, fontSize: 12, fontWeight: 600,
                color: 'var(--blue-2)', background: 'var(--blue-soft)',
                border: '1px solid var(--border)',
              }}
            >
              <span
                style={{
                  width: 6, height: 6, borderRadius: '50%', background: 'var(--blue-2)',
                  animation: 'task-card2-pulse 1.2s ease-in-out infinite',
                }}
              />
              时间节点 · 待确认
              {/* 待你确认{t.curr_step_name ? ` · ${t.curr_step_name}` : ''} */}
            </span>
          )}
          {stepPendingOpponentResponse && t.ticket_type !== 'requirement' && t.ticket_type !== 'release' && t.ticket_type !== 'fix' && (
            <span
              title="阶段性协商轮到对方操作，等待对方确认"
              style={{
                display: 'inline-flex', alignItems: 'center', gap: 4,
                padding: '2px 8px', borderRadius: 999, fontSize: 12, fontWeight: 600,
                color: 'var(--mint)', background: 'var(--secondary)',
                border: '1px solid var(--border)',
              }}
            >
              <span
                style={{
                  width: 6, height: 6, borderRadius: '50%', background: 'var(--mint)',
                  animation: 'task-card2-pulse 1.2s ease-in-out infinite',
                }}
              />
              时间节点 · 对方待确认
            </span>
          )}
          {/* 需求评审待办：需求单处于「评审」阶段，需要我参与打分 */}
          {t.review_pending_mine && (
            <span
              title="需求单评审阶段，需要你参与打分"
              style={{
                display: 'inline-flex', alignItems: 'center', gap: 4,
                padding: '2px 8px', borderRadius: 999, fontSize: 12, fontWeight: 600,
                color: 'var(--requirement-text, #7c3aed)', background: 'var(--requirement-accent, #ede9fe)',
                border: '1px solid var(--border)',
              }}
            >
              <span
                style={{
                  width: 6, height: 6, borderRadius: '50%', background: 'var(--requirement-text, #7c3aed)',
                  animation: 'task-card2-pulse 1.2s ease-in-out infinite',
                }}
              />
              需求评审 · 待完成
            </span>
          )}
        </div>
        <div style={dep ? { width: '45%', display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 6, flexShrink: 0, minWidth: 0 } : { display: 'flex', alignItems: 'center', gap: 6 }}>
          {/* 工单类型：所有工单统一显示在右上角（收藏星标左侧，图 1 样式） */}
          <span
            className={`task-card2__type${isKbSupplement ? ' task-card2__type--kb' : ''}`}
            title={isKbSupplement ? '知识补充工单' : `工单类型：${typeTagLabel}`}
          >
            {typeTagLabel}
          </span>
          {/* 仅「与我相关」视图：双勾图标标记已读后从我的列表移除（只影响当前用户） */}
          {dismissible && onDismissRelated && (
            <button
              type="button"
              className="task-card2__dismiss"
              aria-label="标记已读，从与我相关移除"
              title="标记已读，从「与我相关」移除"
              onClick={(e) => { e.stopPropagation(); onDismissRelated(String(t.id)); }}
            >
              <CheckCheck size={17} strokeWidth={2} />
            </button>
          )}
          {/* 关注星标：stopPropagation 阻止冒泡到卡片 onClick（避免误开详情）；乐观更新由父层处理 */}
          {onToggleFollow && (
            <button
              type="button"
              className={`task-card2__star${t.is_followed ? ' is-followed' : ''}`}
              aria-label={t.is_followed ? '取消关注' : '添加关注'}
              title={t.is_followed ? '取消关注' : '添加关注'}
              aria-pressed={!!t.is_followed}
              onClick={(e) => { e.stopPropagation(); onToggleFollow(t.id, !t.is_followed); }}
            >
              <Star size={17} strokeWidth={2} fill={t.is_followed ? 'currentColor' : 'none'} />
            </button>
          )}
        </div>
      </div>

      <div className="task-card2__title">
        <TitleEllipsis text={t.title} lines={2} titleClassName="task-card2__title-inner" as="span" fontSize={18} lineHeight={1.35} />
      </div>

      {/* 人员流转：需求单/版本单/基线缺陷 → 处理人（有 ring + "主"徽章突出）→ 参与人 */}
      {t.ticket_type === 'requirement' || t.ticket_type === 'release' || t.ticket_type === 'fix' ? (
        <div className="task-card2__people task-card2__people--revamped">
          <div className="task-card2__people-left">
            <div className="task-card2__avatar--assignee-wrap">
              <AvatarImg
                className="task-card2__avatar task-card2__avatar--img task-card2__avatar--assignee"
                src={assigneeAvatarId ? avatarUrl(assigneeAvatarId) : null}
                alt={assignee}
                fallback={<span className="task-card2__avatar task-card2__avatar--assignee">{assignee.slice(0, 1).toUpperCase()}</span>}
              />
              <span className="task-card2__badge--assignee" aria-hidden />
            </div>
            <span className="task-card2__person-name task-card2__person-name--assignee">{assignee}</span>
          </div>
          <ChevronLeft size={14} strokeWidth={2} className="task-card2__people-sep" />
          {participants.length > 0 && (
            <div className="task-card2__people-right">
              <ParticipantStack
                participants={participants}
                avatarMap={avatarMap}
                onLocate={onLocateParticipant ? (p) => onLocateParticipant(t.id, p) : undefined}
              />
            </div>
          )}
        </div>
      ) : (
        /* 其他工单：原布局 发起人 → 流线 → 处理人 */
        <div className="task-card2__people">
          <div className="task-card2__person" title={`发起人：${creator}`} aria-label={`发起人：${creator}`}>
            <AvatarImg
              className="task-card2__avatar task-card2__avatar--img"
              src={creatorAvatarId ? avatarUrl(creatorAvatarId) : null}
              alt={creator}
              fallback={<span className="task-card2__avatar">{creator.slice(0, 1).toUpperCase()}</span>}
            />
            <span className="task-card2__person-name">{creator}</span>
            {(t.is_proxy_agent || t.is_principal || t.is_proxy_assignee) && t.proxy_relation_status && (
              <span
                className="proxy-card-pill proxy-card-pill--mini"
                title={`代 ${t.proxy_principal_name || '未知用户'}`}
              >
                {t.proxy_principal_name ? `代 ${t.proxy_principal_name}` : '代未知用户'}
              </span>
            )}
          </div>
          <div className={participants.length > 0 ? 'task-card2__flow task-card2__flow--stacked' : 'task-card2__flow'}>
            {participants.length > 0 ? (
              /* 包一层 flow-inner：宽度由堆叠内容决定，让箭头 width:100% 跟随堆叠而非外层 flex 容器 */
              <div className="task-card2__flow-inner">
                <PersonArrow />
                <ParticipantStack
                  participants={participants}
                  avatarMap={avatarMap}
                  onLocate={onLocateParticipant ? (p) => onLocateParticipant(t.id, p) : undefined}
                />
              </div>
            ) : (
              <PersonArrow />
            )}
          </div>
          <div className="task-card2__person task-card2__person--assignee" title={`处理人：${assignee}`} aria-label={`处理人：${assignee}`}>
            <span className="task-card2__person-name">{assignee}</span>
            <AvatarImg
              className="task-card2__avatar task-card2__avatar--img task-card2__avatar--assignee"
              src={assigneeAvatarId ? avatarUrl(assigneeAvatarId) : null}
              alt={assignee}
              fallback={<span className="task-card2__avatar task-card2__avatar--assignee">{assignee.slice(0, 1).toUpperCase()}</span>}
            />
          </div>
        </div>
      )}

      {/* 编号 · 项目 · 日期（类型标签已统一移到右上角，见 task-card2__type） */}
      <div className="task-card2__meta">
        <span className="task-card2__meta-id">#{String(t.id).slice(0, 8)}</span>
        {t.project_name && <span className="task-card2__meta-project">{t.project_name}</span>}
        {childSummary && (
          <span style={{ color: 'var(--text-muted)', fontSize: 11 }}>
            子工单 {childSummary.done}/{childSummary.total} 已完成
          </span>
        )}
        <span className="task-card2__meta-date">
          <Calendar size={12} strokeWidth={2} />
          {formatDateTime(t.created_at).slice(0, 10)}
        </span>
      </div>
    </div>
  );
});

/** 关系列表渲染：按 buildRelationRows 缩进 + 相邻依赖箭头 + 子工单展开/折叠 */
function RelationList({
  rows,
  collapsed,
  onToggle,
  onOpen,
  avatarMap,
  currentUserId,
  currentUsername,
  onToggleFollow,
  onLocateParticipant,
  dismissible,
  onDismissRelated,
  overdueHighlight,
}: {
  rows: RelationRow<Ticket>[];
  collapsed: Set<string>;
  onToggle: (id: string) => void;
  onOpen: (id: string) => void;
  avatarMap?: AvatarMap;
  currentUserId?: string;
  currentUsername?: string;
  onToggleFollow?: (id: string, follow: boolean) => void;
  onLocateParticipant?: (id: string, p: ParticipantItem) => void;
  dismissible?: boolean;
  onDismissRelated?: (id: string) => void;
  overdueHighlight?: boolean;
}) {
  return (
    <div style={{ marginTop: 4 }}>
      {rows.map((r) => {
        const depth = Math.min(r.depth, 4);
        return (
          <div
            key={r.ticket.id}
            style={{ marginLeft: depth * 24 }}
          >
            {r.arrowFromPrev ? (
              <div
                style={{
                  display: 'flex', height: 20, alignItems: 'center', justifyContent: 'center',
                  color: 'var(--text-muted)',
                }}
                aria-label="前置工单 → 后置工单"
              >
                <ArrowDown size={14} strokeWidth={2} />
              </div>
            ) : (
              <div style={{ height: 12 }} />
            )}
            <TicketCard
              t={r.ticket}
              onOpen={onOpen}
              avatarMap={avatarMap}
              currentUserId={currentUserId}
              currentUsername={currentUsername}
              onToggleFollow={onToggleFollow}
              onLocateParticipant={onLocateParticipant}
              dep={r.ref}
              toggle={
                r.childCount
                  ? { expanded: !collapsed.has(String(r.ticket.id)), onToggle: () => onToggle(String(r.ticket.id)) }
                  : undefined
              }
              childSummary={r.childCount ? { done: r.childDone, total: r.childCount } : undefined}
              dismissible={dismissible}
              onDismissRelated={onDismissRelated}
              overdueHighlight={overdueHighlight}
            />
          </div>
        );
      })}
    </div>
  );
}

// 「待我处理」原先按日期分组的时间轴已移除：所有分类统一走扁平卡片列表，
// 排序完全由 fetchTickets 中的 sortBy/sortOrder 决定，快捷排序对所有分类生效。

// 内联下拉选择器：点击触发 chip 后在 chip 下方展开固定定位的下拉面板，
// 支持搜索过滤；选项首项约定为「全部」（value=''）。
// 默认单选（处理人 / 创建人）；multiple 时用于项目多选，点选项不关面板，点「全部」清空并关闭。
// 面板通过 portal 渲染到 body 以绕开 chip 容器的 overflow 裁剪。
function ChipDropdown({
  label, active, options, selectedValue, searchPlaceholder, emptyText, onSelect, multiple = false, searchable = true,
}: {
  label: string;
  active: boolean;
  options: Array<{ value: string; label: string }>;
  selectedValue: string | string[];
  searchPlaceholder: string;
  emptyText: string;
  onSelect: (value: string) => void;
  multiple?: boolean;
  /** 是否展示搜索框（选项少的下拉可关闭，避免软键盘弹出打断选择） */
  searchable?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [keyword, setKeyword] = useState('');
  const [coords, setCoords] = useState<{ top: number; left: number; minWidth: number; maxHeight: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  // 面板打开时间戳：用于忽略打开瞬间移动端软键盘弹起引发的首批 scroll/resize
  const openedAtRef = useRef(0);

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return kw ? options.filter((o) => o.label.toLowerCase().includes(kw)) : options;
  }, [options, keyword]);

  const selectedIds = Array.isArray(selectedValue) ? selectedValue : (selectedValue ? [selectedValue] : []);
  const isItemSelected = (value: string) => {
    if (multiple) return value === '' ? selectedIds.length === 0 : selectedIds.includes(value);
    return selectedValue === value;
  };

  const openPanel = useCallback(() => {
    const el = triggerRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const gap = 4;
    const maxH = 320;
    const minWidth = Math.max(r.width, 200);
    const left = Math.min(r.left, window.innerWidth - minWidth - 8);
    const spaceBelow = window.innerHeight - r.bottom - gap;
    const spaceAbove = r.top - gap;
    // 触发 chip 下方空间不足且上方更宽裕时向上展开，避免低部选项超出视口不可达
    let top: number;
    let maxHeight: number;
    if (spaceBelow >= maxH || spaceBelow >= spaceAbove) {
      top = r.bottom + gap;
      maxHeight = Math.min(maxH, spaceBelow);
    } else {
      top = Math.max(gap, r.top - gap - maxH);
      maxHeight = Math.min(maxH, spaceAbove);
    }
    setCoords({ top, left, minWidth, maxHeight });
    setKeyword('');
    setOpen(true);
    openedAtRef.current = Date.now();
  }, []);

  // 面板展开时聚焦搜索框（延迟一帧，避免与打开面板的 click 冲突）；
  // searchable=false 时无搜索框，不聚焦（否则移动端软键盘会直接弹起）。
  useEffect(() => {
    if (!open || !searchable) return;
    const id = setTimeout(() => searchInputRef.current?.focus(), 0);
    return () => clearTimeout(id);
  }, [open, searchable]);

  // 点击外部 / Esc / 滚动 / 窗口尺寸变化 关闭面板
  useEffect(() => {
    if (!open) return;
    // 移动端面板打开即自动聚焦搜索框 → 软键盘弹起，浏览器会把输入框滚入视口并触发 resize；
    // 宽限期内的首批 scroll/resize 属于键盘动画，不关闭面板（否则下拉与系统键盘会「一闪即关」）。
    const OPEN_GRACE_MS = 500;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (triggerRef.current?.contains(t)) return;
      if (panelRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    // 焦点仍在面板内（用户正在搜索框输入）时，软键盘弹起/收起引发的视口变化不关闭面板
    const isKeyboardInduced = () =>
      Date.now() - openedAtRef.current < OPEN_GRACE_MS
      || !!panelRef.current?.contains(document.activeElement);
    // 页面滚动才关闭；面板内部（选项列表）滚动不关闭
    const onScroll = (e: Event) => {
      const t = e.target;
      if (t instanceof Node && panelRef.current?.contains(t)) return;
      if (isKeyboardInduced()) return;
      setOpen(false);
    };
    const onResize = () => { if (!isKeyboardInduced()) setOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    window.addEventListener('scroll', onScroll, true);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onResize);
    };
  }, [open]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`tasks-view__filter-chip tasks-view__filter-chip--dropdown ${(active || open) ? 'is-active' : ''}`}
        onClick={() => { if (open) setOpen(false); else openPanel(); }}
      >
        <span className="tasks-view__filter-chip-value">{label}</span>
        <ChevronDown size={12} strokeWidth={2} />
      </button>
      {open && coords && createPortal(
        <div ref={panelRef} className="chip-dropdown" style={{ top: coords.top, left: coords.left, minWidth: coords.minWidth, maxHeight: coords.maxHeight }}>
          {searchable && (
            <div className="chip-dropdown__search">
              <Search size={14} strokeWidth={2} />
              <input
                ref={searchInputRef}
                className="chip-dropdown__search-input"
                placeholder={searchPlaceholder}
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
            </div>
          )}
          <div className="chip-dropdown__list">
            {filtered.length === 0 ? (
              <div className="chip-dropdown__empty">{emptyText}</div>
            ) : (
              filtered.map((o) => (
                <div
                  key={o.value || '__all__'}
                  className={`chip-dropdown__item ${isItemSelected(o.value) ? 'is-selected' : ''}`}
                  onClick={() => {
                    onSelect(o.value);
                    if (!multiple || o.value === '') setOpen(false);
                  }}
                >
                  {multiple && (
                    <Check
                      size={14}
                      strokeWidth={2.4}
                      className={`chip-dropdown__check ${isItemSelected(o.value) ? '' : 'is-hidden'}`}
                    />
                  )}
                  <span className="chip-dropdown__item-label">{o.label}</span>
                </div>
              ))
            )}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}

// 筛选弹窗内的内联下拉：点击触发行就地展开「搜索框 + 选项列表」（首项「全部」）。
// 不使用 portal / fixed，跟随筛选弹窗正常流，避免与底部弹层 z-index 冲突。
// 默认单选（处理人 / 创建人）；multiple 时用于项目多选，点选项不关面板。
function FilterMenuDropdown({
  label, options, selectedValue, searchPlaceholder, emptyText, onSelect, multiple = false,
}: {
  label: string;
  options: Array<{ value: string; label: string }>;
  selectedValue: string | string[];
  searchPlaceholder: string;
  emptyText: string;
  onSelect: (value: string) => void;
  multiple?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [keyword, setKeyword] = useState('');

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return kw ? options.filter((o) => o.label.toLowerCase().includes(kw)) : options;
  }, [options, keyword]);

  const selectedIds = Array.isArray(selectedValue) ? selectedValue : (selectedValue ? [selectedValue] : []);
  const isItemSelected = (value: string) => {
    if (multiple) return value === '' ? selectedIds.length === 0 : selectedIds.includes(value);
    return selectedValue === value;
  };
  const hasSelection = selectedIds.length > 0;

  return (
    <div className="filter-menu__inline-dropdown">
      <button
        type="button"
        className="filter-menu__dropdown-trigger"
        onClick={() => { setKeyword(''); setOpen((v) => !v); }}
      >
        <span className={hasSelection ? 'filter-menu__dropdown-value' : 'filter-menu__dropdown-placeholder'}>
          {label}
        </span>
        <ChevronDown size={14} strokeWidth={2} />
      </button>
      {open && (
        <div className="filter-menu__inline-panel">
          <div className="filter-menu__inline-search">
            <Search size={14} strokeWidth={2} />
            <input
              className="filter-menu__search-input"
              placeholder={searchPlaceholder}
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
          </div>
          <div className="filter-menu__inline-list">
            {filtered.length === 0 ? (
              <div className="filter-menu__inline-empty">{emptyText}</div>
            ) : (
              filtered.map((o) => (
                <button
                  key={o.value || '__all__'}
                  type="button"
                  className={`filter-menu__inline-item ${isItemSelected(o.value) ? 'is-selected' : ''}`}
                  onClick={() => {
                    onSelect(o.value);
                    if (!multiple || o.value === '') setOpen(false);
                  }}
                >
                  {multiple && (
                    <Check
                      size={14}
                      strokeWidth={2.4}
                      className={`chip-dropdown__check ${isItemSelected(o.value) ? '' : 'is-hidden'}`}
                    />
                  )}
                  <span>{o.label}</span>
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function toggleStatus(statuses: typeof DEFAULT_STATUS_BY_GROUP, relevance: string, value: string) {
  const group = statusGroup(relevance);
  const current = statuses[group];
  const defaults = DEFAULT_STATUS_BY_GROUP[group];
  const next = value === 'all'
    ? (sameSet(current, ALL_STATUS_VALUES) ? defaults : ALL_STATUS_VALUES)
    : current.includes(value) ? current.filter((v) => v !== value) : [...current, value];
  return { ...statuses, [group]: next.length ? next : defaults };
}

function TaskCountBadge({ count }: { count?: number }) {
  if (count == null || count <= 0) return null;
  return <span className="tasks-count-badge">{count > 999 ? '999+' : count}</span>;
}

export default function TasksView() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
  const adminRequest = useMemo(() => createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin'), []);

  // 转发卡片（ORS-1086）：系统任务列表页预置标题与描述（企微读 head、微信走 JS-SDK）。
  useEffect(() => {
    const title = '系统任务 · 摇人吧';
    const desc = '摇人吧系统任务：待处理工单与协作进展，进来就能接着干。';
    setShareMeta({ title, description: desc });
    void setupWechatShare({ title, desc, link: window.location.href, imgUrl: shareImageUrl() });
  }, []);

  const {
    tasksRefreshKey, ticketDraft, consumeTicketDraft, refreshTasks,
  } = useWorkbenchStore();

  const { username, userId, hasPermission, projectIds } = useAuthStore();
  const canManageTasks = hasPermission('frontend:develop');

  // 状态/优先级等快捷筛选 chip 行已移除（图 1 排版）：所有筛选能力统一收敛到「全量筛选」弹窗
  const canViewAllTasks = hasPermission('frontend:task:all');
  const filterChipsRef = useRef<HTMLDivElement>(null);

  // 从 URL 初始化筛选状态
  const initialFilter = useRef(parseFilterFromUrl(searchParams));
  // 进详情再返回会卸掉本页；用内存缓存先画出上一屏，避免整页「加载中」
  const bootListCacheKey = useRef(buildTasksListCacheKeyFromState({
    ...initialFilter.current,
    view: initialFilter.current.view,
    user: userId || username || '',
    projects: projectIds || [],
    canViewAll: canViewAllTasks,
  })).current;
  const bootListCache = readTasksListCache(bootListCacheKey);

  const [tickets, setTickets] = useState<Ticket[]>(() => (bootListCache?.tickets as Ticket[]) || []);
  const [relatedTickets, setRelatedTickets] = useState<Ticket[]>(
    () => (bootListCache?.relatedTickets as Ticket[]) || [],
  );
  const [loading, setLoading] = useState(() => !bootListCache);
  const silentFirstFetchRef = useRef(!!bootListCache);
  // 详情返回恢复滚动：有缓存视为已有首屏数据
  const hasFetchedTicketsOnceRef = useRef(!!bootListCache);
  const didRestoreListScrollRef = useRef(false);
  // 搜索双 state：searchInput 即时反映输入（URL 同步），search 防抖 400ms 后提交（触发列表请求）
  const [searchInput, setSearchInput] = useState(() => initialFilter.current.search);
  const [search, setSearch] = useState(() => initialFilter.current.search);
  // 已提交搜索值：挂载时与 searchInput 相等 → 跳过首次 commit（避免 URL 恢复的 page 被重置为 1）
  const committedSearchRef = useRef(initialFilter.current.search);
  useEffect(() => {
    const t = setTimeout(() => {
      if (searchInput !== committedSearchRef.current) {
        committedSearchRef.current = searchInput;
        setSearch(searchInput);
        setPage(1);
      }
    }, 400);
    return () => clearTimeout(t);
  }, [searchInput]);
  const [statuses, setStatuses] = useState(() => ({
    ...DEFAULT_STATUS_BY_GROUP,
    [statusGroup(initialFilter.current.relevanceFilter)]: initialFilter.current.statusFilter,
  }));
  const [priorityFilter, setPriorityFilter] = useState<string[]>(() => initialFilter.current.priorityFilter);
  // 工单类型多选过滤（全部选中时表示不过滤）
  const [typeFilter, setTypeFilter] = useState<string[]>(() => initialFilter.current.typeFilter);
  const [relevanceFilter, setRelevanceFilter] = useState(() => initialFilter.current.relevanceFilter);
  // 业务周期：'' = 不限（入口显示「本周」占位），week/month/year 为实际过滤
  const [bizCycle, setBizCycle] = useState<string>(() => initialFilter.current.bizCycle);
  // 工作分类：'' = 不限；product = 产品工单（需求/缺陷/版本）；project = 项目工单（其余）
  const [bizCategory, setBizCategory] = useState<string>(() => initialFilter.current.bizCategory);
  // 「我参与过」细分：created/assigned/commented/followed/project；默认 project（我项目的）
  const [subFilter, setSubFilter] = useState<string>(() => initialFilter.current.subFilter);
  const statusFilter = statuses[statusGroup(relevanceFilter)];
  // 项目过滤：空数组 = 「全部」；否则为选中项目的 id 列表
  const [projectFilter, setProjectFilter] = useState<string[]>(() => initialFilter.current.projectFilter);
  // 当前用户关联的项目列表（用于项目过滤下拉）
  const [myProjects, setMyProjects] = useState<ProjectItem[]>([]);
  // 处理人过滤：空字符串 = 「全部」；否则为选中处理人的 username
  const [assigneeFilter, setAssigneeFilter] = useState(() => initialFilter.current.assigneeFilter);
  // 创建人过滤：空字符串 = 「全部」；否则为选中创建人的 username
  const [creatorFilter, setCreatorFilter] = useState(() => initialFilter.current.creatorFilter);
  // 处理人候选列表（含 username 与 name，用于处理人过滤下拉）
  const [assignees, setAssignees] = useState<Array<{ username: string; name?: string }>>([]);
  // 时间过滤：空字符串 = 不限制；值为 YYYY-MM-DDTHH:mm（精确到分钟）
  const [createdStart, setCreatedStart] = useState(() => initialFilter.current.createdStart);
  const [createdEnd, setCreatedEnd] = useState(() => initialFilter.current.createdEnd);
  const [resolvedStart, setResolvedStart] = useState(() => initialFilter.current.resolvedStart);
  const [resolvedEnd, setResolvedEnd] = useState(() => initialFilter.current.resolvedEnd);
  const [closedStart, setClosedStart] = useState(() => initialFilter.current.closedStart);
  const [closedEnd, setClosedEnd] = useState(() => initialFilter.current.closedEnd);
  // datetime-local 输入框引用（用于点击整框即唤起原生选择器）
  const startDtInputRef = useRef<HTMLInputElement | null>(null);
  const endDtInputRef = useRef<HTMLInputElement | null>(null);
  const resolvedStartDtInputRef = useRef<HTMLInputElement | null>(null);
  const resolvedEndDtInputRef = useRef<HTMLInputElement | null>(null);
  const closedStartDtInputRef = useRef<HTMLInputElement | null>(null);
  const closedEndDtInputRef = useRef<HTMLInputElement | null>(null);
  const [showFilterMenu, setShowFilterMenu] = useState(false);
  // 筛选弹窗草稿：弹窗内选择先写入草稿，点「确定」才提交生效；关闭（遮罩/返回）则丢弃。
  const [draft, setDraft] = useState<{
    relevance: string; statuses: typeof DEFAULT_STATUS_BY_GROUP; project: string[]; assignee: string; creator: string; priority: string[]; type: string[];
    createdStart: string; createdEnd: string;
    resolvedStart: string; resolvedEnd: string;
    closedStart: string; closedEnd: string;
  } | null>(null);
  const [page, setPage] = useState(() => initialFilter.current.page);
  const [total, setTotal] = useState(() => bootListCache?.total ?? 0);
  const [sortBy, setSortBy] = useState(() => initialFilter.current.sortBy);
  const [sortOrder, setSortOrder] = useState(() => initialFilter.current.sortOrder);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [creatingTask, setCreatingTask] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // ── 版本单创建弹窗（独立于通用工单创建弹窗） ──
  const [showReleaseModal, setShowReleaseModal] = useState(false);
  const [creatingRelease, setCreatingRelease] = useState(false);
  const [releaseForm, setReleaseForm] = useState({
    title: '',
    release_version: '',
    release_branch: '',
    target_env: 'prod' as 'prod' | 'staging' | 'test' | 'dev',
    planned_release_at: '',
    priority: 'medium' as 'low' | 'medium' | 'high' | 'urgent',
    change_summary: '',
  });
  // 版本单处理人（可选）和所属项目（可选）——结构与需求单一致
  const [releaseAssignee, setReleaseAssignee] = useState<string | null>(null);
  const [releaseProject, setReleaseProject] = useState<{ id: string; project_code: string; name: string } | null>(null);
  const clearReleasePerson = useCallback(() => {
    setReleaseAssignee(null);
    setReleaseProject(null);
  }, []);

  // ── 基线缺陷（FIX）创建弹窗（独立于通用工单，字段为 bug 专属） ──
  const [showFixModal, setShowFixModal] = useState(false);
  const [creatingFix, setCreatingFix] = useState(false);
  const [fixForm, setFixForm] = useState({
    title: '',
    description: '',
    steps_to_reproduce: '',
    expected_result: '',
    actual_result: '',
    severity: '一般',
    frequency: '必现',
    priority: 'medium' as 'low' | 'medium' | 'high' | 'urgent',
    version: '',
  });
  const [fixAssignee, setFixAssignee] = useState<string | null>(null);
  const [fixProject, setFixProject] = useState<{ id: string; project_code: string; name: string } | null>(null);
  const resetFixForm = useCallback(() => {
    setFixForm({
      title: '', description: '',
      steps_to_reproduce: '', expected_result: '', actual_result: '',
      severity: '一般', frequency: '必现', priority: 'medium', version: '',
    });
  }, []);
  const clearFixPerson = useCallback(() => {
    setFixAssignee(null);
    setFixProject(null);
  }, []);

  // ── 需求单创建弹窗（独立于通用工单创建弹窗） ──
  // 默认截止时间：创建日 + 15 天（格式 YYYY-MM-DD）
  // 用 useState lazy initializer 保证每次组件首次挂载时都重新计算
  const [requirementForm, setRequirementForm] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() + 15);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    const defaultDate = `${y}-${m}-${day}`;
    return {
      title: '',
      description: '',
      business_value: '',
      target_user: '',
      priority: 'medium' as 'low' | 'medium' | 'high' | 'urgent',
      expected_date: defaultDate,
    };
  });
  const resetRequirementForm = useCallback(() => {
    const d = new Date();
    d.setDate(d.getDate() + 15);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    setRequirementForm({
      title: '',
      description: '',
      business_value: '',
      target_user: '',
      priority: 'medium',
      expected_date: `${y}-${m}-${day}`,
    });
  }, []);
  const [showRequirementModal, setShowRequirementModal] = useState(false);
  const [creatingRequirement, setCreatingRequirement] = useState(false);
  // 需求单处理人（可选）和所属项目（可选）
  // state 里只存 id 字符串，彻底消除 UserSelect value 类型混乱的可能性
  const [requirementAssignee, setRequirementAssignee] = useState<string | null>(null);
  const [requirementProject, setRequirementProject] = useState<{ id: string; project_code: string; name: string } | null>(null);
  const clearRequirementPerson = useCallback(() => {
    setRequirementAssignee(null);
    setRequirementProject(null);
  }, []);

  // ── 列表视图：关系 / 平铺（记住用户选择，进详情返回或刷新不丢）──
  const [view, setViewState] = useState<'flat' | 'relation'>(() => initialFilter.current.view);
  const setView = useCallback((next: 'flat' | 'relation') => {
    writeStoredTasksView(next);
    setViewState(next);
  }, []);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  // 关系视图时把后端补查的关联工单也纳入，让父子缩进/子工单行跨页可见
  const allTickets = useMemo(() => {
    if (view !== 'relation') return tickets;
    const seen = new Set(tickets.map((t) => String(t.id)));
    const merged = [...tickets];
    for (const rt of relatedTickets) if (!seen.has(String(rt.id))) merged.push(rt);
    return merged;
  }, [tickets, relatedTickets, view]);

  // 关联记录只提供上下文；待办主列表和分页均以服务端实际命中项为准。
  const visibleTickets = relevanceFilter === 'mine' ? tickets : allTickets;
  const contextTickets = allTickets.slice(visibleTickets.length);
  const allParents = useMemo(() => {
    const parents = parentIds(visibleTickets);
    return new Set(visibleTickets.map((t) => String(t.id)).filter((id) => parents.has(id)));
  }, [visibleTickets]);
  const toggleIn = (set: Set<string>, id: string) => {
    const n = new Set(set);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  };
  const handleToggleCollapse = useCallback((id: string) => {
    setCollapsed((prev) => toggleIn(prev, id));
  }, []);
  const handleExpandAll = useCallback(() => setCollapsed(new Set()), []);
  const handleCollapseAll = useCallback(() => setCollapsed(new Set(allParents)), [allParents]);

  // 关系图构建（graph 内已做 number→string id 归一、DONE 终态判断）
  // 保留完整关系用于依赖提示，只有 visibleTickets 生成主列表行。
  const flatRefs = useMemo(() => buildFlatRefs(tickets, tickets), [tickets]);
  const rows = useMemo(
    () => buildRelationRows(allTickets, visibleTickets, collapsed),
    [allTickets, visibleTickets, collapsed],
  );

  // username / user_id → avatar_resource_id 查找表：用于工单卡片创建人/处理人头像渲染。
  // 缺失权限（backend:user:base:read）或网络失败时静默回退为首字母头像。
  // 同一次请求复用于「处理人过滤」下拉候选（仅需 username + name 字段）。
  const [avatarMap, setAvatarMap] = useState<AvatarMap>(new Map());
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // 精简接口：仅 id/username/name/avatar_resource_id 四字段，避免全字段大 payload
        const data = await adminRequest<Array<{
          username?: string; id?: string; name?: string | null; avatar_resource_id?: number | null;
        }>>('/users/lite');
        if (cancelled) return;
        const m: AvatarMap = new Map();
        const list: Array<{ username: string; name?: string }> = [];
        for (const u of data || []) {
          if (u.username) {
            list.push({ username: u.username, name: u.name || undefined });
          }
          if (!u.avatar_resource_id) continue;
          if (u.username) m.set(u.username, u.avatar_resource_id);
          if (u.id) m.set(u.id, u.avatar_resource_id);
        }
        setAvatarMap(m);
        setAssignees(list);
      } catch {
        // 无权限或失败：保持首字母回退、处理人下拉仅展示「全部」
      }
    })();
    return () => { cancelled = true; };
  }, [adminRequest]);

  // 拉取当前用户关联的项目列表（GET /api/admin/projects/me），用于项目过滤下拉。
  // 失败时静默回退为空列表（项目筛选仅展示「全部」）。
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await getMyProjects();
        if (cancelled) return;
        setMyProjects(list);
      } catch {
        // 无权限或失败：项目下拉仅保留「全部」
      }
    })();
    return () => { cancelled = true; };
  }, []);
  const [createForm, setCreateForm] = useState({
    title: '',
    description: '',
    priority: 'medium',
    ticket_type: 'problem',
    remote_type: '',           // 远程方式：''（默认无需填）/ todesk / sunflower / other
  });
  // 代他人提单（代理提单）：开关 + 被代理人 + 项目
  // 项目用于把「同项目人员」排在选人列表前面（见 OnBehalfSelect / on-behalf-candidates 接口）
  const [onBehalfEnabled, setOnBehalfEnabled] = useState(false);
  const [onBehalfUser, setOnBehalfUser] = useState<OnBehalfCandidate | null>(null);
  const [onBehalfProjectId, setOnBehalfProjectId] = useState('');
  // 远程方式截图（object_path 数组，上传后随建单一并落库）
  const [remoteShots, setRemoteShots] = useState<{ objectPath: string; fileName: string }[]>([]);
  const [uploadingShot, setUploadingShot] = useState(false);
  const remoteShotInputRef = useRef<HTMLInputElement | null>(null);

  const isFetchingRef = useRef(false);
  const fetchTicketsRef = useRef<typeof fetchTickets>(async () => {});

  // 各分类（待我处理 / 我参与过）的工单条数，用于分类 tab 右上角角标
  const [relevanceCounts, setRelevanceCounts] = useState<Record<string, number>>({});
  const countsFetchingRef = useRef(false);
  const fetchCountsRef = useRef<() => Promise<void>>(async () => {});

  // 「我参与过」细分（我创建的/我处理过的/我评论的/我关注的/我项目的）的工单条数角标；
  // 仅「我参与过」tab 展示，口径与列表一致（细分维度 + 状态/周期/分类等叠加筛选）
  const [subCounts, setSubCounts] = useState<Record<string, number>>({});
  const subCountsFetchingRef = useRef(false);
  const fetchSubCountsRef = useRef<() => Promise<void>>(async () => {});

  // 新建工单悬浮按钮：液态玻璃质感 + 可拖动（拖动超过阈值视为拖拽，不触发点击）
  const [fabPos, setFabPos] = useState<{ x: number; y: number } | null>(null);
  const [fabDragging, setFabDragging] = useState(false);
  const fabDragRef = useRef({ x: 0, y: 0, moved: false });
  const FAB_SIZE = 52;
  const FAB_MARGIN = 12;

  useEffect(() => {
    const clamp = (x: number, y: number) => ({
      x: Math.min(Math.max(x, FAB_MARGIN), Math.max(FAB_MARGIN, window.innerWidth - FAB_SIZE - FAB_MARGIN)),
      y: Math.min(Math.max(y, FAB_MARGIN), Math.max(FAB_MARGIN, window.innerHeight - FAB_SIZE - FAB_MARGIN)),
    });
    setFabPos(clamp(window.innerWidth - FAB_SIZE - 16, window.innerHeight - FAB_SIZE - 150));
    const onResize = () => setFabPos((p) => (p ? clamp(p.x, p.y) : p));
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const handleFabPointerDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (!fabPos) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    fabDragRef.current = { x: e.clientX - fabPos.x, y: e.clientY - fabPos.y, moved: false };
    setFabDragging(true);
  };

  const handleFabPointerMove = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (!fabPos || !fabDragRef.current) return;
    const d = fabDragRef.current;
    const next = {
      x: Math.min(Math.max(e.clientX - d.x, FAB_MARGIN), Math.max(FAB_MARGIN, window.innerWidth - FAB_SIZE - FAB_MARGIN)),
      y: Math.min(Math.max(e.clientY - d.y, FAB_MARGIN), Math.max(FAB_MARGIN, window.innerHeight - FAB_SIZE - FAB_MARGIN)),
    };
    if (Math.abs(next.x - fabPos.x) > 2 || Math.abs(next.y - fabPos.y) > 2) d.moved = true;
    setFabPos(next);
  };

  const handleFabPointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    setFabDragging(false);
  };

  // 当前列表过滤条件中「非相关性」的部分（搜索/状态/优先级/类型/项目/处理人/创建人/时间范围）。
  // 抽成 memo 供 fetchTickets 与 fetchRelevanceCounts 共用，保证角标口径与列表完全一致。
  const listExtraFilters = useMemo<TicketFilterCondition[]>(() => {
    const filters: TicketFilterCondition[] = [];
    if (search) {
      // 用户可能输入 #123 来表示工单编号，需先去掉 # 前缀再做匹配
      const keyword = search.trim();
      const normalizedKeyword = keyword.replace(/^#/, '');
      const searchConditions: TicketFilterCondition[] = [
        { field: 'title', op: 'contains', value: keyword },
      ];
      // 纯数字关键词（含去掉 # 后的）按工单编号精确查找（卡片展示的 #编号），非数字仍走标题模糊搜索
      if (/^\d+$/.test(normalizedKeyword)) {
        searchConditions.push({ field: 'id', op: 'eq', value: Number(normalizedKeyword) });
      }
      filters.push({ or: searchConditions });
    }
    // 任务状态过滤不在这里拼：分类角标要按各自分类套用不同状态口径
    // （归档分类独立选择状态、「与我相关」放宽已关闭补充单），统一走 buildStatusFilterConditions。
    // 优先级多选过滤：未全选时按 in 操作过滤，全选则不施加优先级条件
    if (priorityFilter.length > 0 && !sameSet(priorityFilter, ALL_PRIORITY_VALUES)) {
      filters.push({ field: 'priority', op: 'in', value: priorityFilter });
    }
    // 工单类型多选过滤：未全选时按 in 操作过滤（后端 /filter 的 ticketType 为 enum 字段）
    if (typeFilter.length > 0 && !sameSet(typeFilter, ALL_TYPE_VALUES)) {
      filters.push({ field: 'ticketType', op: 'in', value: typeFilter });
    }
    // 项目过滤：选中具体项目时按 projectId 过滤（空 = 全部，不施加条件）
    if (projectFilter.length === 1) {
      filters.push({ field: 'projectId', op: 'eq', value: projectFilter[0] });
    } else if (projectFilter.length > 1) {
      filters.push({ or: projectFilter.map((pid) => ({ field: 'projectId', op: 'eq', value: pid })) });
    }
    // 处理人过滤：选中具体处理人时按 assignedTo 精确过滤（空 = 全部，不施加条件）
    // 后端对 assignedTo 双键解析（username / users.id 都认）
    if (assigneeFilter) {
      filters.push({ field: 'assignedTo', op: 'eq', value: assigneeFilter });
    }
    if (creatorFilter) {
      filters.push({ field: 'createdBy', op: 'eq', value: creatorFilter });
    }
    // 业务周期（本周/本月/本年）：统一按后端 bizPeriodAt 过滤——
    // 需求单/版本单用「要上的时间」（期望交付日 / 计划发布时间），其余工单用创建时间。
    if (bizCycle) {
      const { start, end } = bizCycleRange(bizCycle as 'week' | 'month' | 'year');
      filters.push({ field: 'bizPeriodAt', op: 'ge', value: start });
      filters.push({ field: 'bizPeriodAt', op: 'lt', value: end });
    }
    // 工作分类：默认「全部」（两分类都高亮不过滤）；点击某分类 = 取消它（只显示另一分类），再点恢复。
    // bizCategory 记录被取消的分类：'' = 全部；'product' = 排除产品（只显示项目工单）；'project' = 排除项目（只显示产品工单）
    if (bizCategory === 'product') {
      filters.push({ field: 'ticketType', op: 'not_in', value: [...PRODUCT_WORK_TYPES] });
    } else if (bizCategory === 'project') {
      filters.push({ field: 'ticketType', op: 'in', value: [...PRODUCT_WORK_TYPES] });
    }
    // 创建时间过滤：精确到分钟。起始补 :00（含所选分钟）、结束补 :59（含所选分钟）。
    // 空值不施加条件；值格式 YYYY-MM-DDTHH:mm（兼容旧 YYYY-MM-DD）。
    if (createdStart) {
      filters.push({ field: 'createdAt', op: 'ge', value: toBoundaryISO(createdStart, false) });
    }
    if (createdEnd) {
      filters.push({ field: 'createdAt', op: 'le', value: toBoundaryISO(createdEnd, true) });
    }
    // 解决时间过滤（resolved_at）
    if (resolvedStart) {
      filters.push({ field: 'resolvedAt', op: 'ge', value: toBoundaryISO(resolvedStart, false) });
    }
    if (resolvedEnd) {
      filters.push({ field: 'resolvedAt', op: 'le', value: toBoundaryISO(resolvedEnd, true) });
    }
    // 关单时间过滤（closed_at）
    if (closedStart) {
      filters.push({ field: 'closedAt', op: 'ge', value: toBoundaryISO(closedStart, false) });
    }
    if (closedEnd) {
      filters.push({ field: 'closedAt', op: 'le', value: toBoundaryISO(closedEnd, true) });
    }
    return filters;
  }, [search, priorityFilter, typeFilter, projectFilter, assigneeFilter, creatorFilter, bizCycle, bizCategory, createdStart, createdEnd, resolvedStart, resolvedEnd, closedStart, closedEnd]);

  const fetchTickets = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    if (isFetchingRef.current) return;
    isFetchingRef.current = true;
    try {
      // 相关性基础过滤（全部/项目相关/待我处理/与我相关）；
      // 「全部」无权限时按项目相关口径处理，与可见的分类选项一致；
      // 「我参与过」额外传入细分维度（subFilter，默认「我项目的」）
      const relevanceKey = relevanceFilter === 'global' && !canViewAllTasks ? 'all' : relevanceFilter;
      const filters: TicketFilterCondition[] = [
        ...buildRelevanceFilters(
          relevanceKey,
          userId || username,
          projectIds,
          relevanceKey === 'participated' ? subFilter : undefined,
        ),
        ...buildStatusFilterConditions(statusFilter, relevanceKey, ALL_STATUS_VALUES),
        ...listExtraFilters,
      ];

      // 排序全部下沉后端（priority 由后端 CASE 加权保证权重序，避免页内排序错位）
      const sortFieldMap: Record<string, string> = {
        priority: 'priority',
        created_at: 'createdAt',
        updated_at: 'updatedAt',
        deadline_at: 'deadlineAt',
      };
      const sorts = [{ field: sortFieldMap[sortBy] || 'updatedAt', direction: sortOrder }];
      // 「待我处理」分类：已到期（截止已过且仍在办）的工单置顶，
      // 后端 overdueFirst 排序键保证跨页稳定（第一排序键，其余排序不变）
      if (relevanceKey === 'mine') {
        sorts.unshift({ field: 'overdueFirst', direction: 'asc' });
      }

      const data = await request<{ items: Ticket[]; total: number; related_tickets?: Ticket[] }>('/filter', {
        method: 'POST',
        body: JSON.stringify({
          filters,
          sorts,
          page,
          size: pageSize,
          with_relations: view === 'relation',
        }),
        skipCache: true,
      });

      if (fetchTicketsRef.current !== fetchTickets) return;
      // 回包与当前数据一致时复用旧引用，避免轮询触发整列表无效重渲染
      const items = data.items || [];
      const related = data.related_tickets ?? [];
      setTickets((prev) => (sameTicketItems(prev, items) ? prev : items));
      setTotal(data.total || 0);
      setRelatedTickets(related);
      writeTasksListCache({
        key: buildTasksListCacheKeyFromState({
          search, statusFilter, priorityFilter, typeFilter, relevanceFilter, subFilter,
          projectFilter, assigneeFilter, creatorFilter, bizCycle, bizCategory,
          createdStart, createdEnd, resolvedStart, resolvedEnd, closedStart, closedEnd,
          page, sortBy, sortOrder, view,
          user: userId || username || '',
          projects: projectIds || [],
          canViewAll: canViewAllTasks,
        }),
        tickets: items,
        total: data.total || 0,
        relatedTickets: related,
      });
    } catch (err) {
      if (!silent && fetchTicketsRef.current === fetchTickets) {
        setTickets([]);
        setRelatedTickets([]);
        setTotal(0);
        Toast({ message: `加载失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
      }
    } finally {
      isFetchingRef.current = false;
      hasFetchedTicketsOnceRef.current = true;
      if (fetchTicketsRef.current !== fetchTickets) {
        void fetchTicketsRef.current();
      } else setLoading(false);
    }
  }, [page, listExtraFilters, relevanceFilter, subFilter, username, userId, projectIds, sortBy, sortOrder, canViewAllTasks, view,
    search, statusFilter, priorityFilter, typeFilter, projectFilter, assigneeFilter, creatorFilter,
    createdStart, createdEnd, resolvedStart, resolvedEnd, closedStart, closedEnd]);

  fetchTicketsRef.current = fetchTickets;

  // 星标关注切换：乐观更新星标，失败回滚 + 提示；关注变化会影响「我关注的」角标数。
  const handleToggleFollow = useCallback(async (id: string, follow: boolean) => {
    setTickets((prev) => prev.map((t) => (t.id === id ? { ...t, is_followed: follow } : t)));
    const ok = await toggleTaskFollow(id, follow);
    if (!ok) {
      setTickets((prev) => prev.map((t) => (t.id === id ? { ...t, is_followed: !follow } : t)));
      Toast({ message: follow ? '关注失败，请重试' : '取消关注失败，请重试', theme: 'error' });
      return;
    }
    // 刷新分类角标（不整表重拉，避免打断滚动位置）；「我参与过」细分角标随关注变化
    fetchCountsRef.current();
    fetchSubCountsRef.current();
    // 正在「我关注的」视图取消关注：该卡片应从列表消失，静默重拉一次
    if (relevanceFilter === 'followed' && !follow) {
      fetchTicketsRef.current(true);
    }
    // 「我参与过」的「我关注的」细分视图同理
    if (relevanceFilter === 'participated' && subFilter === 'followed' && !follow) {
      fetchTicketsRef.current(true);
    }
    // 「与我相关」里收藏 = 转移到「我关注的」：立即从当前「与我相关」列表移出（不再占用）
    if (relevanceFilter === 'related' && follow) {
      setTickets((prev) => prev.filter((t) => String(t.id) !== String(id)));
      setRelatedTickets((prev) => prev.filter((t) => String(t.id) !== String(id)));
      setTotal((prev) => Math.max(0, prev - 1));
      setRelevanceCounts((prev) => ({ ...prev, related: Math.max(0, (prev.related ?? 0) - 1) }));
      fetchTicketsRef.current(true);
    }
  }, [relevanceFilter, subFilter]);

  // 「与我相关」已读/移除：仅当前列表移除，失败回滚重拉
  const handleDismissRelated = useCallback(async (id: string) => {
    const key = String(id);
    setTickets((prev) => prev.filter((t) => String(t.id) !== key));
    setRelatedTickets((prev) => prev.filter((t) => String(t.id) !== key));
    setTotal((prev) => Math.max(0, prev - 1));
    setRelevanceCounts((prev) => ({ ...prev, related: Math.max(0, (prev.related ?? 0) - 1) }));
    try {
      await dismissRelatedTicket(key);
      Toast({ message: '已标记已读，从「与我相关」移除', theme: 'success' });
      fetchCountsRef.current();
    } catch (e) {
      Toast({ message: `操作失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
      fetchTicketsRef.current(true);
      fetchCountsRef.current();
    }
  }, []);

  // 筛选状态变化时同步到 URL（搜索用即时值 searchInput，列表请求用防抖后的 search）
  useEffect(() => {
    const newParams = buildFilterParams({
      search: searchInput, statusFilter, priorityFilter, typeFilter,
      relevanceFilter, subFilter, projectFilter, assigneeFilter, creatorFilter, bizCycle, bizCategory, createdStart, createdEnd, resolvedStart, resolvedEnd, closedStart, closedEnd, page, sortBy, sortOrder, view,
    });
    if (newParams !== searchParams.toString()) {
      setSearchParams(newParams, { replace: true });
    }
  }, [searchInput, statusFilter, priorityFilter, typeFilter, relevanceFilter, subFilter, projectFilter, assigneeFilter, creatorFilter, bizCycle, bizCategory, createdStart, createdEnd, resolvedStart, resolvedEnd, closedStart, closedEnd, page, sortBy, sortOrder, view]);

  useEffect(() => {
    const silent = silentFirstFetchRef.current;
    silentFirstFetchRef.current = false;
    fetchTickets(silent);
  }, [fetchTickets]);
  useEffect(() => { if (tasksRefreshKey > 0) fetchTickets(); }, [tasksRefreshKey]);

  // 从详情返回：等首轮列表请求完成后再恢复 .tasks-list-section 滚动
  useEffect(() => {
    if (loading || !hasFetchedTicketsOnceRef.current || didRestoreListScrollRef.current) return;
    if (tickets.length === 0) {
      clearTasksListScroll();
      didRestoreListScrollRef.current = true;
      return;
    }
    let tries = 0;
    let timer = 0;
    const attempt = () => {
      tries += 1;
      if (restoreTasksListScrollFromDom()) {
        didRestoreListScrollRef.current = true;
        return;
      }
      // 短列表撑不起旧 scrollTop 时别把脏值留到下次进页
      if (tries >= 8) {
        clearTasksListScroll();
        didRestoreListScrollRef.current = true;
        return;
      }
      timer = window.setTimeout(attempt, 50);
    };
    timer = window.setTimeout(attempt, 0);
    return () => window.clearTimeout(timer);
  }, [loading, tickets]);

  // 轮询刷新：按 VITE_POLL_INTERVAL_MS（默认 10s，见 @/config/poll）静默拉取列表与角标；
  // 页面不可见时暂停（省电省请求），恢复可见时立即同步一次再恢复轮询。
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (timer) return;
      timer = setInterval(() => {
        fetchTicketsRef.current(true);
        fetchCountsRef.current();
        fetchSubCountsRef.current();
      }, POLL_INTERVAL_MS);
    };
    const stop = () => {
      if (timer) { clearInterval(timer); timer = null; }
    };
    const onVisibility = () => {
      if (document.hidden) { stop(); return; }
      fetchTicketsRef.current(true);
      fetchCountsRef.current();
      fetchSubCountsRef.current();
      start();
    };
    if (!document.hidden) start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibility); };
  }, []);

  useEffect(() => {
    const draft = consumeTicketDraft();
    if (!draft) return;
    (async () => {
      try {
        await request<Ticket>('/', { method: 'POST', body: JSON.stringify(draft) });
        Toast({ message: '工单已创建', theme: 'success' });
        refreshTasks();
        setPage(1);
      } catch (err) {
        Toast({ message: `建单失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticketDraft]);

  const openDetail = useCallback((id: string) => {
    // PC 微信是整页跳转，MainLayout 的 pathname effect 来不及存滚动；点进前先抓一层。
    captureTasksListScrollFromDom();
    const preview = tickets.find((t) => String(t.id) === String(id));
    navigateInWechat(navigate, `/tasks/${id}`, preview ? { state: { listPreview: preview } } : undefined);
  }, [navigate, tickets]);

  // 点列表卡片上的参与人头像 → 进详情页并定位到讨论区。
  // 与详情页 DiscussionPanel.locateComment 同口径：URL 带 focus=discussion 落到讨论区，
  // 带 commentId 时再做锚点定位 + is-flash 高亮（目标页读取并消费该参数）。
  const openParticipantDiscussion = useCallback((id: string, p: ParticipantItem) => {
    captureTasksListScrollFromDom();
    const qs = new URLSearchParams({ focus: 'discussion' });
    if (p?.username) qs.set('author', p.username);
    const preview = tickets.find((t) => String(t.id) === String(id));
    navigateInWechat(
      navigate,
      `/tasks/${id}?${qs.toString()}`,
      preview ? { state: { listPreview: preview } } : undefined,
    );
  }, [navigate, tickets]);

  // PC 微信下点工单是整页跳转（详情页/操作记录页均为懒加载 chunk），列表挂载即预取，
  // 缩短首次点击后的下载等待；普通浏览器 / SPA 路径不受影响。
  useEffect(() => {
    import('@/pages/tasks/TaskDetailPage');
    import('@/pages/tasks/OperationLogsPage');
  }, []);

  

  // 分类简化为两个 tab（待我处理 / 我参与过，图 1 样式）；其余分类（全部/项目相关/与我相关/
  // 我关注的/我沉淀的/待我审核/待我跟进）不再在系统任务页暴露入口。
  const relevanceOptions = useMemo(() => [
    { value: 'mine', label: '待我处理' },
    { value: 'participated', label: '我参与过' },
  ], []);

  // 拉取各分类角标条数：与列表共用同一套过滤口径（含搜索/状态/优先级/类型/项目/人员/时间范围），
  // 仅相关性维度按各分类切换——这样角标数 = 「切到该分类后列表会显示的总数」，与列表动态对齐。
  // 批量接口一次网络往返取全部分类 total（替代原先 3~4 个并发 POST /filter）。
  const fetchRelevanceCounts = useCallback(async () => {
    if (countsFetchingRef.current) return;
    countsFetchingRef.current = true;
    try {
      const queries = relevanceOptions.map((option) => {
        // 「全部」无权限时按项目维度计数，与列表回退口径一致
        const key = option.value === 'global' && !canViewAllTasks ? 'all' : option.value;

        return {
          filters: [
            ...buildRelevanceFilters(key, userId || username, projectIds),
            // 状态口径按分类分别构建：归档分类独立选择状态；「与我相关」放宽已关闭补充单。
            ...buildStatusFilterConditions(statuses[statusGroup(key)], key, ALL_STATUS_VALUES),
            ...listExtraFilters,
          ],
          sorts: [],
          page: 1,
          size: 1,
        };
      });
      const totals = await request<number[]>('/filter/counts', {
        method: 'POST',
        body: JSON.stringify({ queries }),
        skipCache: true,
      });
      if (fetchCountsRef.current !== fetchRelevanceCounts) return;
      const next: Record<string, number> = {};
      relevanceOptions.forEach((option, i) => {
        const v = totals?.[i];
        if (typeof v === 'number') next[option.value] = v;
      });
      // 计数没变化时复用旧引用，避免轮询触发无效重渲染；整批失败保持旧角标
      setRelevanceCounts((prev) => (sameCounts(prev, next) ? prev : next));
    } catch {
      // 计数失败保持旧角标，不打扰页面
    } finally {
      countsFetchingRef.current = false;
      if (fetchCountsRef.current !== fetchRelevanceCounts) void fetchCountsRef.current();
    }
  }, [relevanceOptions, listExtraFilters, statuses, username, userId, projectIds, canViewAllTasks]);
  fetchCountsRef.current = fetchRelevanceCounts;

  // 批量角标与列表可能在不同时间返回，当前待办使用列表的分页总数。
  const categoryCount = (key: string) =>
    key === 'mine' && relevanceFilter === 'mine' && !loading ? total : relevanceCounts[key];

  useEffect(() => { fetchRelevanceCounts(); }, [fetchRelevanceCounts]);
  useEffect(() => { if (tasksRefreshKey > 0) fetchRelevanceCounts(); }, [tasksRefreshKey]);

  // 「我参与过」细分角标计数：与列表同一过滤口径（细分维度 + 状态/周期/分类等叠加），
  // 批量接口一次网络往返取 5 个细分 total；仅在「我参与过」tab 下使用。
  const fetchSubCounts = useCallback(async () => {
    // 仅「我参与过」tab 使用细分角标；其他 tab 跳过，避免无谓请求
    if (relevanceFilter !== 'participated') return;
    if (subCountsFetchingRef.current) return;
    subCountsFetchingRef.current = true;
    try {
      const queries = PARTICIPATED_SUB_OPTIONS.map((option) => ({
        filters: [
          ...buildRelevanceFilters('participated', userId || username, projectIds, option.value),
          ...buildStatusFilterConditions(statusFilter, 'participated', ALL_STATUS_VALUES),
          ...listExtraFilters,
        ],
        sorts: [],
        page: 1,
        size: 1,
      }));
      const totals = await request<number[]>('/filter/counts', {
        method: 'POST',
        body: JSON.stringify({ queries }),
        skipCache: true,
      });
      const next: Record<string, number> = {};
      PARTICIPATED_SUB_OPTIONS.forEach((option, i) => {
        const v = totals?.[i];
        if (typeof v === 'number') next[option.value] = v;
      });
      // 计数没变化时复用旧引用，避免轮询触发无效重渲染；整批失败保持旧角标
      setSubCounts((prev) => (sameCounts(prev, next) ? prev : next));
    } catch {
      // 计数失败保持旧角标，不打扰页面
    } finally {
      subCountsFetchingRef.current = false;
    }
  }, [relevanceFilter, listExtraFilters, statusFilter, username, userId, projectIds]);
  fetchSubCountsRef.current = fetchSubCounts;

  // tab 切换 / 筛选变化 / 任务刷新时重算细分角标
  useEffect(() => { fetchSubCounts(); }, [fetchSubCounts]);
  useEffect(() => { if (tasksRefreshKey > 0) fetchSubCounts(); }, [tasksRefreshKey, fetchSubCounts]);

  const statusOptions = Object.entries(STATUS_DISPLAY_MAP).map(([value, label]) => ({ value, label }));

  const priorityOptions = Object.entries(PRIORITY_DISPLAY_MAP).map(([value, label]) => ({ value, label }));

  // 工单类型选项：与后端 TaskType 枚举一致的五个值（bug/feature/support/problem/other）
  const typeOptions = ALL_TYPE_VALUES.map((value) => ({ value, label: TICKET_TYPE_DISPLAY_MAP[value] || value }));

  const sortOptions = [
    { value: 'created_at', label: '创建时间' },
    { value: 'updated_at', label: '更新时间' },
    { value: 'deadline_at', label: '截止时间' },
  ];

  // 相关性分类已简化为「待我处理 / 我参与过」两个 tab，切换即生效并回到第一页
  const handleRelevanceChange = (value: string) => {
    setRelevanceFilter(value);
    setPage(1);
  };

  // 项目过滤：点「全部」清空；点项目则切换选中（可多选）。切换后回到第一页。
  const handleProjectChange = (value: string) => {
    setProjectFilter((prev) => {
      if (value === '') return [];
      if (prev.includes(value)) return prev.filter((id) => id !== value);
      return [...prev, value];
    });
    setPage(1);
  };


  // 项目下拉选项：首项「全部」+ 名下项目（名称优先，回退编码）
  const projectOptions = useMemo<Array<{ value: string; label: string }>>(
    () => [
      { value: '', label: '全部' },
      ...myProjects.map((p) => ({ value: p.id, label: p.name || p.project_code || p.id })),
    ],
    [myProjects],
  );

  // 项目列表加载完成前，URL 中的 projectFilter 可能含已失效的项目；
  // 列表就绪后丢掉无效 id，避免过滤出空结果。全部失效则回退为「全部」。
  useEffect(() => {
    if (projectFilter.length === 0 || myProjects.length === 0) return;
    const valid = projectFilter.filter((id) => myProjects.some((p) => p.id === id));
    if (valid.length !== projectFilter.length) setProjectFilter(valid);
  }, [myProjects, projectFilter]);


  // 处理人下拉选项：首项「全部」+ 候选用户（姓名优先，回退账号）
  const assigneeOptions = useMemo<Array<{ value: string; label: string }>>(
    () => [
      { value: '', label: '全部' },
      ...assignees.map((u) => ({ value: u.username, label: u.name || u.username })),
    ],
    [assignees],
  );

  // 处理人列表加载完成前，URL 中的 assigneeFilter 可能指向已失效的用户；
  // 列表就绪后校验一次，命中不到则回退为「全部」，避免过滤出空结果。
  useEffect(() => {
    if (!assigneeFilter || assignees.length === 0) return;
    const exists = assignees.some((u) => u.username === assigneeFilter);
    if (!exists) setAssigneeFilter('');
  }, [assignees, assigneeFilter]);

  // 创建人列表就绪后校验 URL 中的 creatorFilter，命中不到则回退为「全部」
  useEffect(() => {
    if (!creatorFilter || assignees.length === 0) return;
    const exists = assignees.some((u) => u.username === creatorFilter);
    if (!exists) setCreatorFilter('');
  }, [assignees, creatorFilter]);

  // 多选：单个状态点击切换选中/取消；'all' 表示全部选中
  const handleStatusToggle = (value: string) => {
    setStatuses((prev) => toggleStatus(prev, relevanceFilter, value));
    setPage(1);
  };

  // 多选：单个优先级点击切换选中/取消；'all' 表示全选/取消全选；空时回退为全选
  const handlePriorityToggle = (value: string) => {
    setPriorityFilter((prev) => {
      if (value === 'all') {
        return sameSet(prev, ALL_PRIORITY_VALUES) ? [] : [...ALL_PRIORITY_VALUES];
      }
      if (prev.includes(value)) {
        const next = prev.filter((v) => v !== value);
        return next.length > 0 ? next : [...ALL_PRIORITY_VALUES]; // 至少保留一项
      }
      return [...prev, value];
    });
    setPage(1);
  };

  // 多选：单个类型点击切换选中/取消；'all' 表示全选/取消全选；空时回退为全选
  const handleTypeToggle = (value: string) => {
    setTypeFilter((prev) => {
      if (value === 'all') {
        return sameSet(prev, ALL_TYPE_VALUES) ? [] : [...ALL_TYPE_VALUES];
      }
      if (prev.includes(value)) {
        const next = prev.filter((v) => v !== value);
        return next.length > 0 ? next : [...ALL_TYPE_VALUES]; // 至少保留一项
      }
      return [...prev, value];
    });
    setPage(1);
  };

  // 打开筛选弹窗：以当前生效的过滤值初始化草稿，弹窗内改动只作用于草稿
  const openFilterMenu = () => {
    setDraft({
      relevance: relevanceFilter,
      statuses,
      project: projectFilter,
      assignee: assigneeFilter,
      creator: creatorFilter,
      priority: priorityFilter,
      type: typeFilter,
      createdStart,
      createdEnd,
      resolvedStart,
      resolvedEnd,
      closedStart,
      closedEnd,
    });
    setShowFilterMenu(true);
  };
  // 草稿字段更新（单选类）
  const setDraftField = (patch: Partial<{
    relevance: string; statuses: typeof DEFAULT_STATUS_BY_GROUP; project: string[]; assignee: string; creator: string; priority: string[]; type: string[];
    createdStart: string; createdEnd: string;
    resolvedStart: string; resolvedEnd: string;
    closedStart: string; closedEnd: string;
  }>) => setDraft((d) => (d ? { ...d, ...patch } : d));
  const draftRelevanceChange = (value: string) => setDraftField({ relevance: value });
  const draftProjectChange = (value: string) => setDraft((d) => {
    if (!d) return d;
    if (value === '') return { ...d, project: [] };
    if (d.project.includes(value)) return { ...d, project: d.project.filter((id) => id !== value) };
    return { ...d, project: [...d.project, value] };
  });
  const draftAssigneeChange = (value: string) => setDraftField({ assignee: value });
  const draftCreatorChange = (value: string) => setDraftField({ creator: value });
  const draftSetCreatedStart = (value: string) => setDraftField({ createdStart: value });
  const draftSetCreatedEnd = (value: string) => setDraftField({ createdEnd: value });
  const draftSetResolvedStart = (value: string) => setDraftField({ resolvedStart: value });
  const draftSetResolvedEnd = (value: string) => setDraftField({ resolvedEnd: value });
  const draftSetClosedStart = (value: string) => setDraftField({ closedStart: value });
  const draftSetClosedEnd = (value: string) => setDraftField({ closedEnd: value });
  // 草稿任务状态切换（与 handleStatusToggle 同逻辑，但作用于草稿）
  const draftStatusToggle = (value: string) => setDraft((d) =>
    d ? { ...d, statuses: toggleStatus(d.statuses, d.relevance, value) } : d);
  // 草稿优先级切换（与 handlePriorityToggle 同逻辑，但作用于草稿）
  const draftPriorityToggle = (value: string) => setDraft((d) => {
    if (!d) return d;
    if (value === 'all') {
      return { ...d, priority: sameSet(d.priority, ALL_PRIORITY_VALUES) ? [] : [...ALL_PRIORITY_VALUES] };
    }
    if (d.priority.includes(value)) {
      const next = d.priority.filter((v) => v !== value);
      return { ...d, priority: next.length > 0 ? next : [...ALL_PRIORITY_VALUES] };
    }
    return { ...d, priority: [...d.priority, value] };
  });
  // 草稿类型切换（与 handleTypeToggle 同逻辑，但作用于草稿）
  const draftTypeToggle = (value: string) => setDraft((d) => {
    if (!d) return d;
    if (value === 'all') {
      return { ...d, type: sameSet(d.type, ALL_TYPE_VALUES) ? [] : [...ALL_TYPE_VALUES] };
    }
    if (d.type.includes(value)) {
      const next = d.type.filter((v) => v !== value);
      return { ...d, type: next.length > 0 ? next : [...ALL_TYPE_VALUES] };
    }
    return { ...d, type: [...d.type, value] };
  });
  // 清空草稿（弹窗内「清空选择」）：相关性回默认、状态回默认集（待处理/进行中/已挂起/已解决）、
  // 优先级回「全部」、项目/处理人回「全部」、创建时间清空。仅作用于草稿，未点「确定」前不生效。
  const draftClear = () => setDraft({
    relevance: 'mine',
    statuses: DEFAULT_STATUS_BY_GROUP,
    project: [],
    assignee: '',
    creator: '',
    priority: [...ALL_PRIORITY_VALUES],
    type: [...ALL_TYPE_VALUES],
    createdStart: '',
    createdEnd: '',
    resolvedStart: '',
    resolvedEnd: '',
    closedStart: '',
    closedEnd: '',
  });
  // 提交草稿生效：将草稿写入正式过滤状态并关闭弹窗（触发 fetchTickets 重新拉取）
  const commitDraft = () => {
    if (!draft) { setShowFilterMenu(false); return; }
    setRelevanceFilter(draft.relevance);
    setStatuses(draft.statuses);
    setProjectFilter(draft.project);
    setAssigneeFilter(draft.assignee);
    setCreatorFilter(draft.creator);
    setPriorityFilter(draft.priority);
    setTypeFilter(draft.type);
    setCreatedStart(draft.createdStart);
    setCreatedEnd(draft.createdEnd);
    setResolvedStart(draft.resolvedStart);
    setResolvedEnd(draft.resolvedEnd);
    setClosedStart(draft.closedStart);
    setClosedEnd(draft.closedEnd);
    setPage(1);
    setShowFilterMenu(false);
  };

  // 弹窗内展示用草稿值（弹窗未打开或 draft 为空时回退到生效值，UI 不致空）
  const dRelevance = draft?.relevance ?? relevanceFilter;
  const dStatus = (draft?.statuses ?? statuses)[statusGroup(dRelevance)];
  const dProject = draft?.project ?? projectFilter;
  const dAssignee = draft?.assignee ?? assigneeFilter;
  const dCreator = draft?.creator ?? creatorFilter;
  const dPriority = draft?.priority ?? priorityFilter;
  const dType = draft?.type ?? typeFilter;
  const dCreatedStart = draft?.createdStart ?? createdStart;
  const dCreatedEnd = draft?.createdEnd ?? createdEnd;
  const dResolvedStart = draft?.resolvedStart ?? resolvedStart;
  const dResolvedEnd = draft?.resolvedEnd ?? resolvedEnd;
  const dClosedStart = draft?.closedStart ?? closedStart;
  const dClosedEnd = draft?.closedEnd ?? closedEnd;
  // 弹窗内项目/处理人展示名（基于草稿值解析，未选回退「全部」）
  const popupProjectLabel = useMemo(() => {
    if (dProject.length === 0) return '全部';
    if (dProject.length === 1) {
      const p = myProjects.find((it) => it.id === dProject[0]);
      return p ? (p.name || p.project_code || dProject[0]) : '全部';
    }
    return `${dProject.length} 个项目`;
  }, [dProject, myProjects]);
  const popupAssigneeLabel = useMemo(() => {
    if (!dAssignee) return '全部';
    const u = assignees.find((it) => it.username === dAssignee);
    return u ? (u.name || u.username) : dAssignee;
  }, [dAssignee, assignees]);
  const popupCreatorLabel = useMemo(() => {
    if (!dCreator) return '全部';
    const u = assignees.find((it) => it.username === dCreator);
    return u ? (u.name || u.username) : dCreator;
  }, [dCreator, assignees]);

  const handleSyncExternalTasks = async () => {
    setSyncing(true);
    try {
      await request('/sources/wecom/projects/sync', {
        method: 'POST',
      });
      Toast({ message: '外部任务同步成功', theme: 'success' });
      refreshTasks();
      setPage(1);
    } catch (err) {
      Toast({ message: `同步失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setSyncing(false);
    }
  };

  /** 上传远程方式截图：走评论附件接口拿到 object_path，本地暂存，随建单一并落库 */
  const handleRemoteShotChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    // 清空 value，保证再次选择同一文件也能触发 onChange
    e.target.value = '';
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      Toast({ message: '仅支持上传图片截图', theme: 'warning' });
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      Toast({ message: '截图不能超过 5MB', theme: 'warning' });
      return;
    }
    setUploadingShot(true);
    try {
      const tempId = `remote-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const objectPath = await uploadCommentAttachment(file, tempId);
      if (!objectPath) throw new Error('未获取到附件路径');
      setRemoteShots((p) => [...p, { objectPath, fileName: file.name }]);
    } catch (err) {
      Toast({ message: `截图上传失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setUploadingShot(false);
    }
  };

  const handleCreateTask = async () => {
    if (!createForm.title.trim()) {
      Toast({ message: '请输入工单标题', theme: 'warning' });
      return;
    }
    if (!createForm.description.trim()) {
      Toast({ message: '请输入工单描述', theme: 'warning' });
      return;
    }
    // 代他人提单：开启开关但未选人时拦截（后端也会二次校验，这里避免白跑一次请求）
    if (onBehalfEnabled && !onBehalfUser) {
      Toast({ message: '请选择被代理人', theme: 'warning' });
      return;
    }
    setCreatingTask(true);
    try {
      // 远程方式写入 metadata_info（结构化，便于后续查询/展示），截图 object_path 数组写入 attachments
      const metadata_info = createForm.remote_type
        ? { remote_type: createForm.remote_type }
        : null;
      const payload: Record<string, unknown> = {
        ...createForm,
        metadata_info,
        // 附件统一 dict 结构 {path, object_path, filename}，与 tasks.attachments 约定对齐
        // （path 供详情页下载，object_path 供 AI 路径去重）
        attachments: remoteShots.length > 0 ? remoteShots.map((s) => ({ path: s.objectPath, object_path: s.objectPath, filename: s.fileName })) : null,
        // 代他人提单：以被代理人 users.id 提交，后端建立 pending 关系并通知对方。
        // 注意 created_by 仍是我（代理人），关系全程不变，撤回权也只属于我。
        on_behalf_of: onBehalfEnabled && onBehalfUser ? onBehalfUser.id : null,
      };
      delete payload.remote_type;
      await request<Ticket>('/', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      Toast({
        message: onBehalfEnabled && onBehalfUser
          ? `已代 ${onBehalfUser.name || onBehalfUser.username} 提交，对方将收到提醒`
          : '工单创建成功',
        theme: 'success',
      });
      setShowCreateModal(false);
      setCreateForm({ title: '', description: '', priority: 'medium', ticket_type: 'problem', remote_type: '' });
      setRemoteShots([]);
      setOnBehalfEnabled(false);
      setOnBehalfUser(null);
      setOnBehalfProjectId('');
      refreshTasks();
      setPage(1);
    } catch (err) {
      Toast({ message: `创建失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setCreatingTask(false);
    }
  };

  return (
    <div className="tasks-view">
      <SubscriptionReminder username={username} />
      <Navbar
        title="系统任务"
        fixed
        right={
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {canManageTasks && (
              <button
                className="tasks-view__sync-btn"
                onClick={handleSyncExternalTasks}
                disabled={syncing}
                aria-label="同步外部任务"
              >
                {syncing ? (
                  <span className="tasks-view__sync-spinner" />
                ) : (
                  <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2">
                    <path d="M21.5 2v6h-6M2.5 22v-6h6M2 11.5a10 10 0 0 1 18.8-4.3M22 12.5a10 10 0 0 1-18.8 4.2"/>
                  </svg>
                )}
                <span>{syncing ? '同步中…' : '同步外部任务'}</span>
              </button>
            )}

            {canManageTasks && (
              <>
                {/* [开发辅助] 快速创建需求单（测试按钮，生产可移除） */}
                <button
                  type="button"
                  onClick={() => { resetRequirementForm(); clearRequirementPerson(); setShowRequirementModal(true); }}
                  title="创建需求单"
                  style={{
                    height: 28,
                    padding: '0 10px',
                    borderRadius: 14,
                    border: 'none',
                    background: 'linear-gradient(135deg, #059669, #10b981)',
                    color: '#fff',
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: 'pointer',
                    whiteSpace: 'nowrap',
                    boxShadow: '0 2px 8px rgba(5,150,105,0.35)',
                  }}
                >
                  + 需求单
                </button>

                {/* 快速创建基线缺陷（FIX）— 橙色主题 */}
                <button
                  type="button"
                  onClick={() => { clearFixPerson(); resetFixForm(); setShowFixModal(true); }}
                  title="创建基线缺陷"
                  style={{
                    height: 28,
                    padding: '0 10px',
                    borderRadius: 14,
                    border: 'none',
                    background: 'linear-gradient(135deg, #f97316, #ea580c)',
                    color: '#fff',
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: 'pointer',
                    whiteSpace: 'nowrap',
                    boxShadow: '0 2px 8px rgba(249,115,22,0.35)',
                  }}
                >
                  + 基线缺陷
                </button>

                {/* [开发辅助] 快速创建版本单（测试按钮，生产可移除） */}
                <button
                  type="button"
                  onClick={() => { clearReleasePerson(); setShowReleaseModal(true); }}
                  title="创建版本单"
                  style={{
                    height: 28,
                    padding: '0 10px',
                    borderRadius: 14,
                    border: 'none',
                    background: 'linear-gradient(135deg, #3b82f6, #8b5cf6)',
                    color: '#fff',
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: 'pointer',
                    whiteSpace: 'nowrap',
                    boxShadow: '0 2px 8px rgba(59,130,246,0.35)',
                  }}
                >
                  + 版本单
                </button>
              </>
            )}

            {/* 责任双树入口在后台「用户管理」，此处不保留临时按钮 */}
            <UserAvatarMenu />
          </div>
        }
      />

      <TaskCategoryTabs />

      {/* 筛选区（搜索 + 状态 tab）：固定在滚动区外，不随列表滚动上移（对齐历史工单） */}
      <div className="tasks-view__filters">
          <div className="tasks-view__search-row">
            <div className="tasks-view__search-card">
              <Search size={16} strokeWidth={2} />
              <input
                data-testid="tasks-search"
                className="tasks-search"
                placeholder="搜索工单号、标题或项目…"
                value={searchInput}
                onChange={(e) => { setSearchInput(e.target.value); }}
              />
            </div>
          </div>

          <div className="tasks-view__sort-row">
            <span className="tasks-view__sort-label">排序</span>
            <button
              className={`tasks-view__sort-option ${sortBy === 'priority' && sortOrder === 'desc' ? 'is-active' : ''}`}
              onClick={() => {
                setSortBy('priority');
                setSortOrder('desc');
                setPage(1);
              }}
            >
              紧急优先
            </button>
            {sortOptions.map((option) => (
              <button
                key={option.value}
                className={`tasks-view__sort-option ${sortBy === option.value ? 'is-active' : ''}`}
                onClick={() => {
                  if (sortBy === option.value) {
                    if (sortOrder === 'desc') {
                      setSortOrder('asc');
                    } else {
                      setSortBy('priority');
                      setSortOrder('desc');
                    }
                  } else {
                    setSortBy(option.value);
                    setSortOrder('desc');
                  }
                  setPage(1);
                }}
              >
                {option.label}
                {sortBy === option.value && (
                  <span className="tasks-view__sort-arrow">
                    {sortOrder === 'desc' ? '↓' : '↑'}
                  </span>
                )}
              </button>
            ))}
          </div>

          {/* 业务周期 / 工作分类 / 全量筛选：同一行（图 1 三行合并；标签名去掉，只留值）；
              工作分类默认全部（两按钮都高亮），点击取消该分类、再点恢复 */}
          <div className="tasks-view__cycle-row">
            <ChipDropdown
              label={bizCycleLabel(bizCycle)}
              active
              options={BIZ_CYCLE_OPTIONS}
              selectedValue={bizCycle}
              searchPlaceholder=""
              emptyText="无周期选项"
              searchable={false}
              onSelect={(v) => { setBizCycle(v); setPage(1); }}
            />
            <span className="tasks-view__filter-divider" aria-hidden="true" />
            <button
              className={`tasks-view__filter-chip ${bizCategory !== 'product' ? 'is-active' : ''}`}
              onClick={() => { setBizCategory((prev) => (prev === 'product' ? '' : 'product')); setPage(1); }}
            >
              产品工单
            </button>
            <button
              className={`tasks-view__filter-chip ${bizCategory !== 'project' ? 'is-active' : ''}`}
              onClick={() => { setBizCategory((prev) => (prev === 'project' ? '' : 'project')); setPage(1); }}
            >
              项目工单
            </button>
            <button className="tasks-filter-btn tasks-filter-btn--full" onClick={openFilterMenu}>
              <SlidersHorizontal size={14} strokeWidth={2} />
              <span>全量筛选</span>
              <ChevronDown size={12} strokeWidth={2} />
            </button>
          </div>

          <div className="tasks-view__filter-row">
            <div ref={filterChipsRef} className="tasks-view__filter-chips">
              {relevanceOptions.map((option) => (
                <button
                  key={option.value}
                  className={`tasks-view__filter-chip ${relevanceFilter === option.value ? 'is-active' : ''}`}
                  onClick={() => { handleRelevanceChange(option.value); }}
                >
                  {option.label}
                  <TaskCountBadge count={categoryCount(option.value)} />
                </button>
              ))}
              <span className="tasks-view__filter-divider" aria-hidden="true" />
              <button
                key="status_all"
                className={`tasks-view__filter-chip ${sameSet(statusFilter, ALL_STATUS_VALUES) ? 'is-active' : ''}`}
                onClick={() => { handleStatusToggle('all'); }}
              >
                全部
              </button>
          {/* 相关性分类 tab（图 1 样式：选中黑底白字；数量角标贴 tab 边框右上角） */}
          <div className="tasks-view__relevance-tabs" role="tablist" aria-label="工单相关性分类">
            {relevanceOptions.map((option) => (
              <button
                key={option.value}
                role="tab"
                aria-selected={relevanceFilter === option.value}
                className={`tasks-view__relevance-tab ${relevanceFilter === option.value ? 'is-active' : ''}`}
                onClick={() => { handleRelevanceChange(option.value); }}
              >
                {option.label}
                {typeof relevanceCounts[option.value] === 'number' && (
                  <span className="tasks-count-badge">
                    {relevanceCounts[option.value] > 999 ? '999+' : relevanceCounts[option.value]}
                  </span>
                )}
              </button>
            ))}
          </div>

          {/* 「我参与过」细分行（图 1 红框样式：选中白底蓝框蓝字；数量角标贴按钮右上角） */}
          {relevanceFilter === 'participated' && (
            <div className="tasks-view__sub-tabs" role="tablist" aria-label="我参与过细分">
              {PARTICIPATED_SUB_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  role="tab"
                  aria-selected={subFilter === option.value}
                  className={`tasks-view__sub-tab ${subFilter === option.value ? 'is-active' : ''}`}
                  onClick={() => { setSubFilter(option.value); setPage(1); }}
                >
                  {option.label}
                  {typeof subCounts[option.value] === 'number' && (
                    <span className="tasks-count-badge">
                      {subCounts[option.value] > 999 ? '999+' : subCounts[option.value]}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}

        </div>
        </div>
      </div>

      {/* 视图切换：普通列表 / 关系列表（选中浅蓝底 + 蓝字） */}
      <div className="tasks-view__view-toggle">
        <div className="tasks-view__view-toggle-track">
          {([
            { value: 'flat', label: '普通列表' },
            { value: 'relation', label: '关系列表' },
          ] as const).map((opt) => (
            <button
              key={opt.value}
              type="button"
              className={`tasks-view__view-toggle-btn${view === opt.value ? ' is-active' : ''}`}
              onClick={() => setView(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>
        {view === 'relation' && allParents.size > 0 && (
          <div style={{ display: 'inline-flex', gap: 4 }}>
            <button
              type="button"
              onClick={handleExpandAll}
              style={{
                padding: '4px 10px', fontSize: 12,
                borderRadius: 6, border: '1px solid var(--border)',
                background: 'var(--bg-card)', color: 'var(--text-muted)',
                cursor: 'pointer', fontFamily: 'inherit',
              }}
            >
              全部展开
            </button>
            <button
              type="button"
              onClick={handleCollapseAll}
              style={{
                padding: '4px 10px', fontSize: 12,
                borderRadius: 6, border: '1px solid var(--border)',
                background: 'var(--bg-card)', color: 'var(--text-muted)',
                cursor: 'pointer', fontFamily: 'inherit',
              }}
            >
              全部折叠
            </button>
          </div>
        )}
      </div>

      {/* 统计信息（图 1：「共 N 张工单」） */}
      <div className="tasks-view__total" data-testid="tasks-total">
        共 {total} 张工单
      </div>

      {/* 工单卡片列表：唯一滚动区（进详情/返回滚动位置靠这个容器，见 tasksListScroll） */}
      <div className="tasks-list-section" data-testid="tasks-list-scroll">
        <div className="tasks-cards">
          {loading ? <Loading text="加载中…" /> : tickets.length === 0 ? (
            <div className="tasks-empty">暂无工单</div>
          ) : view === 'relation' ? (
            <RelationList
              rows={rows}
              collapsed={collapsed}
              onToggle={handleToggleCollapse}
              onOpen={openDetail}
              avatarMap={avatarMap}
              currentUserId={userId}
              currentUsername={username}
              onToggleFollow={handleToggleFollow}
              onLocateParticipant={openParticipantDiscussion}
              dismissible={relevanceFilter === 'related'}
              onDismissRelated={handleDismissRelated}
              overdueHighlight={relevanceFilter === 'mine'}
            />
          ) : (
            tickets.map((t) => (
              <TicketCard
                key={t.id}
                t={t}
                onOpen={openDetail}
                avatarMap={avatarMap}
                currentUserId={userId}
                currentUsername={username}
                onToggleFollow={handleToggleFollow}
                onLocateParticipant={openParticipantDiscussion}
                dep={flatRefs.get(t.id) ?? null}
                dismissible={relevanceFilter === 'related'}
                onDismissRelated={handleDismissRelated}
                overdueHighlight={relevanceFilter === 'mine'}
              />
            ))
          )}
          {!loading && contextTickets.length > 0 && (
            <details className="tasks-context" key={page}>
              <summary>关联工单（{contextTickets.length}） · 不计入本页待办</summary>
              {contextTickets.map((t) => (
                <button type="button" key={t.id} onClick={() => openDetail(t.id)}>
                  #{t.id} · {t.title}
                </button>
              ))}
            </details>
          )}
          <Pagination current={page} total={total} pageSize={pageSize} onChange={setPage} />
        </div>
      </div>

      <Popup visible={showFilterMenu} onClose={() => setShowFilterMenu(false)} placement="bottom" showOverlay>
        <div className="filter-menu">
          <div className="filter-menu__body">
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">相关性</h4>
            <div className="filter-menu__items">
              {relevanceOptions.map((option) => (
                <button
                  key={option.value}
                  className={`filter-menu__item ${dRelevance === option.value ? 'is-active' : ''}`}
                  onClick={() => { draftRelevanceChange(option.value); }}
                >
                  {option.label}
                  <TaskCountBadge count={categoryCount(option.value)} />
                </button>
              ))}
            </div>
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">任务状态（多选）</h4>
            <div className="filter-menu__items">
              <button
                key="status_all"
                className={`filter-menu__item ${sameSet(dStatus, ALL_STATUS_VALUES) ? 'is-active' : ''}`}
                onClick={() => { draftStatusToggle('all'); }}
              >
                全部
              </button>
              {statusOptions.map((option) => (
                <button
                  key={option.value}
                  className={`filter-menu__item ${dStatus.includes(option.value) ? 'is-active' : ''}`}
                  onClick={() => { draftStatusToggle(option.value); }}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">工单类型（多选）</h4>
            <div className="filter-menu__items">
              <button
                key="type_all"
                className={`filter-menu__item ${sameSet(dType, ALL_TYPE_VALUES) ? 'is-active' : ''}`}
                onClick={() => { draftTypeToggle('all'); }}
              >
                全部
              </button>
              {typeOptions.map((option) => (
                <button
                  key={option.value}
                  className={`filter-menu__item ${dType.includes(option.value) ? 'is-active' : ''}`}
                  onClick={() => { draftTypeToggle(option.value); }}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">项目（多选）</h4>
            <FilterMenuDropdown
              label={popupProjectLabel}
              options={projectOptions}
              selectedValue={dProject}
              searchPlaceholder="搜索项目名称 / 编码…"
              emptyText="未找到匹配项目"
              onSelect={draftProjectChange}
              multiple
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">处理人</h4>
            <FilterMenuDropdown
              label={popupAssigneeLabel}
              options={assigneeOptions}
              selectedValue={dAssignee}
              searchPlaceholder="搜索姓名 / 账号…"
              emptyText="未找到匹配处理人"
              onSelect={draftAssigneeChange}
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">创建人</h4>
            <FilterMenuDropdown
              label={popupCreatorLabel}
              options={assigneeOptions}
              selectedValue={dCreator}
              searchPlaceholder="搜索姓名 / 账号…"
              emptyText="未找到匹配创建人"
              onSelect={draftCreatorChange}
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">创建时间（选择时间范围）</h4>
            <DateRangeField
              startValue={dCreatedStart}
              endValue={dCreatedEnd}
              onStartChange={draftSetCreatedStart}
              onEndChange={draftSetCreatedEnd}
              startRef={startDtInputRef}
              endRef={endDtInputRef}
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">解决时间（选择时间范围）</h4>
            <DateRangeField
              startValue={dResolvedStart}
              endValue={dResolvedEnd}
              onStartChange={draftSetResolvedStart}
              onEndChange={draftSetResolvedEnd}
              startRef={resolvedStartDtInputRef}
              endRef={resolvedEndDtInputRef}
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">关单时间（选择时间范围）</h4>
            <DateRangeField
              startValue={dClosedStart}
              endValue={dClosedEnd}
              onStartChange={draftSetClosedStart}
              onEndChange={draftSetClosedEnd}
              startRef={closedStartDtInputRef}
              endRef={closedEndDtInputRef}
            />
          </div>
          <div className="filter-menu__divider"></div>
          <div className="filter-menu__section">
            <h4 className="filter-menu__title">优先级（多选）</h4>
            <div className="filter-menu__items">
              <button
                key="priority_all"
                className={`filter-menu__item ${sameSet(dPriority, ALL_PRIORITY_VALUES) ? 'is-active' : ''}`}
                onClick={() => { draftPriorityToggle('all'); }}
              >
                全部
              </button>
              {priorityOptions.map((option) => (
                <button
                  key={option.value}
                  className={`filter-menu__item ${dPriority.includes(option.value) ? 'is-active' : ''}`}
                  onClick={() => { draftPriorityToggle(option.value); }}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          </div>
          {/* 底部操作按钮：清空选择 / 确定（并排） */}
          <div className="filter-menu__actions">
            <button
              type="button"
              className="filter-menu__action filter-menu__action--ghost"
              onClick={draftClear}
            >
              清空选择
            </button>
            <button
              type="button"
              className="filter-menu__action filter-menu__action--primary"
              onClick={commitDraft}
            >
              确定
            </button>
          </div>
        </div>
      </Popup>

      {/* 新建工单悬浮按钮：液态玻璃质感，可拖动 */}
      {canManageTasks && fabPos && (
        <div className="tasks-view__fab" style={{ left: fabPos.x, top: fabPos.y, width: FAB_SIZE }}>
          <button
            className={`tasks-view__fab-btn${creatingTask ? ' is-submitting' : ''}${fabDragging ? ' is-dragging' : ''}`}
            onPointerDown={handleFabPointerDown}
            onPointerMove={handleFabPointerMove}
            onPointerUp={handleFabPointerUp}
            onPointerCancel={handleFabPointerUp}
            onClick={() => { if (!fabDragRef.current.moved) setShowCreateModal(true); }}
            disabled={creatingTask}
            aria-label="新建工单"
          >
            <span className="tasks-view__fab-highlight" />
            {creatingTask ? (
              <span className="chat-ticket-spinner" />
            ) : (
              <svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" xmlns="http://www.w3.org/2000/svg" className="tasks-view__fab-icon">
                <path d="M16 1H8V5H16V1Z" />
                <path d="M6 3H3V23H13.8762C13.0139 21.897 12.5 20.5085 12.5 19C12.5 15.4101 15.4101 12.5 19 12.5C19.6978 12.5 20.3699 12.61 21 12.8135V3H18V7H6V3Z" />
                <path d="M24 20H20V24H18V20H14V18H18V14H20V18H24V20Z" />
              </svg>
            )}
          </button>
          <span className="tasks-view__fab-label">{creatingTask ? '提交中…' : '新建工单'}</span>
        </div>
      )}

      {/* 新建工单表单弹窗 */}
      <Popup visible={showCreateModal} onClose={() => setShowCreateModal(false)} placement="bottom" showOverlay>
        <div className="tasks-create-modal">
          <h4 className="tasks-create-modal__title">新建工单</h4>
          <Form onSubmit={handleCreateTask}>
            <FormItem label="标题">
              <ClearableInput
                value={createForm.title}
                onChange={(v) => setCreateForm((p) => ({ ...p, title: String(v) }))}
                placeholder="请输入工单标题"
              />
            </FormItem>
            <FormItem label="类型">
              <div className="tasks-create-modal__radio-group">
                {Object.entries(TICKET_TYPE_DISPLAY_MAP).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${createForm.ticket_type === value ? 'is-active' : ''}`}
                    onClick={() => setCreateForm((p) => ({ ...p, ticket_type: value }))}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </FormItem>
            <FormItem label="优先级">
              <div className="tasks-create-modal__radio-group">
                {Object.entries(PRIORITY_DISPLAY_MAP).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${createForm.priority === value ? 'is-active' : ''}`}
                    onClick={() => setCreateForm((p) => ({ ...p, priority: value }))}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </FormItem>
            <FormItem label="描述">
              <Textarea
                value={createForm.description}
                onChange={(v) => setCreateForm((p) => ({ ...p, description: String(v) }))}
                placeholder="请描述问题详情…"
                rows={4}
              />
            </FormItem>
            {/* 代他人提单：现场人员不会用手机 / 腾不出手 / 电话报障时，由他人代提 */}
            <FormItem label="为他人提单">
              <div className="tasks-create-modal__behalf">
                <div className="tasks-create-modal__behalf-row">
                  <span className="tasks-create-modal__behalf-label">
                    代他人提交工单
                  </span>
                  <Switch
                    value={onBehalfEnabled}
                    onChange={(v) => {
                      const on = Boolean(v);
                      setOnBehalfEnabled(on);
                      if (!on) {
                        setOnBehalfUser(null);
                        setOnBehalfProjectId('');
                      }
                    }}
                  />
                </div>
                {onBehalfEnabled && (
                  <div className="tasks-create-modal__behalf-body">
                    <p className="tasks-create-modal__behalf-tip">
                      本单将以对方名义建立，对方会收到提醒并可确认跟进；撤回权仍归你。
                    </p>
                    {/* 项目用于把「同项目人员」排在选人列表前面（选填） */}
                    <div className="tasks-create-modal__behalf-field">
                      <span className="tasks-create-modal__behalf-field-label">项目</span>
                      <ProjectSelect
                        value={onBehalfProjectId || null}
                        onChange={(v) => setOnBehalfProjectId(v ? String(v.project_code ?? v.id ?? '') : '')}
                        placeholder="选择项目（用于优先展示同项目人员）"
                      />
                    </div>
                    <div className="tasks-create-modal__behalf-field">
                      <span className="tasks-create-modal__behalf-field-label">被代理人</span>
                      <OnBehalfSelect
                        value={onBehalfUser?.id}
                        projectId={onBehalfProjectId}
                        placeholder="请选择被代理人"
                        onChange={(u) => setOnBehalfUser(u)}
                      />
                    </div>
                  </div>
                )}
              </div>
            </FormItem>
            <FormItem label="远程方式">
              <select
                className="tasks-create-modal__select"
                value={createForm.remote_type}
                onChange={(e) => setCreateForm((p) => ({ ...p, remote_type: e.target.value }))}
              >
                {REMOTE_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </FormItem>
            {createForm.remote_type && (
              <FormItem label="远程截图">
                <div className="tasks-create-modal__remote">
                  <p className="tasks-create-modal__remote-tip">
                    请上传 {REMOTE_TYPE_OPTIONS.find((o) => o.value === createForm.remote_type)?.label || '远程'} 的设备码/连接码截图，便于远程协助（选填）。
                  </p>
                  {remoteShots.length > 0 && (
                    <ul className="tasks-create-modal__remote-list">
                      {remoteShots.map((s, i) => (
                        <li key={s.objectPath} className="tasks-create-modal__remote-item">
                          <span className="tasks-create-modal__remote-name">{s.fileName}</span>
                          <button
                            type="button"
                            className="tasks-create-modal__remote-remove"
                            onClick={() => setRemoteShots((p) => p.filter((_, idx) => idx !== i))}
                            aria-label="移除截图"
                          >
                            移除
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                  <input
                    ref={remoteShotInputRef}
                    type="file"
                    accept="image/*"
                    style={{ display: 'none' }}
                    onChange={handleRemoteShotChange}
                  />
                  <Button
                    theme="default"
                    size="small"
                    onClick={() => remoteShotInputRef.current?.click()}
                    loading={uploadingShot}
                    disabled={creatingTask}
                  >
                    {uploadingShot ? '上传中…' : '+ 上传截图'}
                  </Button>
                </div>
              </FormItem>
            )}
            <FormItem>
              <div className="tasks-create-modal__actions">
                <Button theme="default" block onClick={() => setShowCreateModal(false)}>取消</Button>
                <Button theme="primary" block type="submit" loading={creatingTask}>创建工单</Button>
              </div>
            </FormItem>
          </Form>
        </div>
      </Popup>

      {/* 版本单创建弹窗（独立于通用工单，字段为版本单专属） */}
      <Popup
        visible={showReleaseModal}
        onClose={() => { setShowReleaseModal(false); clearReleasePerson(); }}
        placement="bottom"
        showOverlay
      >
        <div className="tasks-create-modal">
          <h4 className="tasks-create-modal__title">创建版本单</h4>
          <Form
            onSubmit={async () => {
              if (creatingRelease) return;
              if (!releaseForm.title.trim()) { Toast({ message: '请填写版本单标题', theme: 'warning' }); return; }
              if (!releaseForm.release_version.trim()) { Toast({ message: '请填写版本号', theme: 'warning' }); return; }
              setCreatingRelease(true);
              try {
                const body: Record<string, unknown> = {
                  title: releaseForm.title.trim(),
                  description: `版本 ${releaseForm.release_version} 发布工单（由 Navbar "+版本单" 按钮创建）`,
                  ticket_type: 'release',
                  priority: releaseForm.priority,
                  status: 'new',    // 版本单新建进 NEW，后续由 step 推进（task_steps: 规划→测试→发布→发布完成）
                  // 选填：创建时可指定处理人 / 所属项目；不传则由后端路由分配
                  assigned_to: releaseAssignee || null,
                  project_id: releaseProject?.project_code || null,
                  project_name: releaseProject?.name || null,
                  metadata_info: {
                    release_version: releaseForm.release_version.trim(),
                    release_branch: releaseForm.release_branch.trim(),
                    target_env: releaseForm.target_env,
                    change_summary: releaseForm.change_summary.trim(),
                  },
                  // 业务专属时间（强类型）
                  planned_release_at: releaseForm.planned_release_at || null,
                };
                const resp = await request<{ id: number }>('/', {
                  method: 'POST',
                  body: JSON.stringify(body),
                });
                const newId = resp?.id;
                Toast({ message: newId ? '版本单创建成功' : '已创建', theme: 'success' });
                if (newId) navigate(`/tasks/${newId}`);
                setShowReleaseModal(false);
                // 重置表单
                setReleaseForm({ title: '', release_version: '', release_branch: '', target_env: 'prod', planned_release_at: '', priority: 'medium', change_summary: '' });
                clearReleasePerson();
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                Toast({ message: `创建失败：${msg}`, theme: 'error' });
              } finally {
                setCreatingRelease(false);
              }
            }}
          >
            <FormItem label="标题">
              <ClearableInput
                value={releaseForm.title}
                onChange={(v) => setReleaseForm((p) => ({ ...p, title: String(v) }))}
                placeholder="例：v2.3.1 支付模块重构发布"
              />
            </FormItem>
            <FormItem label="版本号">
              <ClearableInput
                value={releaseForm.release_version}
                onChange={(v) => setReleaseForm((p) => ({ ...p, release_version: String(v) }))}
                placeholder="例：v2.3.1"
              />
            </FormItem>
            <FormItem label="发布分支">
              <ClearableInput
                value={releaseForm.release_branch}
                onChange={(v) => setReleaseForm((p) => ({ ...p, release_branch: String(v) }))}
                placeholder="例：release/2.3 或 main"
              />
            </FormItem>
            <FormItem label="目标环境">
              <div className="tasks-create-modal__radio-group">
                {([
                  { value: 'prod', label: '生产环境' },
                  { value: 'staging', label: '预发环境' },
                  { value: 'test', label: '测试环境' },
                  { value: 'dev', label: '开发环境' },
                ] as const).map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${releaseForm.target_env === opt.value ? 'is-active' : ''}`}
                    onClick={() => setReleaseForm((p) => ({ ...p, target_env: opt.value }))}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </FormItem>
            <FormItem label="所属项目">
              <ProjectSelect
                value={releaseProject?.project_code ?? null}
                onChange={(p) => {
                  if (!p) { setReleaseProject(null); return; }
                  setReleaseProject({
                    id: String(p.id ?? ''),
                    project_code: String(p.project_code ?? ''),
                    name: String(p.name ?? ''),
                  });
                }}
                placeholder="选择项目（可选）"
              />
            </FormItem>
            <FormItem label="处理人">
              <UserSelect
                value={releaseAssignee ?? null}
                onChange={(u) => {
                  if (!u) { setReleaseAssignee(null); return; }
                  setReleaseAssignee(String(u.id ?? ''));
                }}
                placeholder="选择处理人（可选）"
                title="选择处理人"
              />
            </FormItem>
            <FormItem label="优先级">
              <div className="tasks-create-modal__radio-group">
                {Object.entries(PRIORITY_DISPLAY_MAP).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${releaseForm.priority === value ? 'is-active' : ''}`}
                    onClick={() => setReleaseForm((p) => ({ ...p, priority: value as typeof releaseForm.priority }))}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </FormItem>
            <FormItem label="计划发布时间">
              <ClearableInput
                value={releaseForm.planned_release_at}
                onChange={(v) => setReleaseForm((p) => ({ ...p, planned_release_at: String(v) }))}
                placeholder="例：2026-12-10 10:00:00（可留空）"
              />
            </FormItem>
            <FormItem label="变更内容">
              <Textarea
                value={releaseForm.change_summary}
                onChange={(v) => setReleaseForm((p) => ({ ...p, change_summary: String(v) }))}
                placeholder="列出本次发布包含的变更项，每行一条..."
                rows={4}
              />
            </FormItem>
            <FormItem>
              <div className="tasks-create-modal__actions">
                <Button theme="default" block onClick={() => { setShowReleaseModal(false); clearReleasePerson(); }}>取消</Button>
                <Button theme="primary" block type="submit" loading={creatingRelease}>创建版本单</Button>
              </div>
            </FormItem>
          </Form>
        </div>
      </Popup>

      {/* 需求单创建弹窗（独立于通用工单，字段为需求单专属） */}
      <Popup
        visible={showRequirementModal}
        onClose={() => {
          setShowRequirementModal(false);
          resetRequirementForm();
          clearRequirementPerson();
        }}
        placement="bottom"
        showOverlay
      >
        <div className="tasks-create-modal">
          <h4 className="tasks-create-modal__title">创建需求单</h4>
          <Form
            onSubmit={async () => {
              if (creatingRequirement) return;
              if (!requirementForm.title.trim()) { Toast({ message: '请填写需求单标题', theme: 'warning' }); return; }
              setCreatingRequirement(true);
              try {
                const body: Record<string, unknown> = {
                  title: requirementForm.title.trim(),
                  description: requirementForm.description.trim(),
                  ticket_type: 'requirement',
                  priority: requirementForm.priority,
                  status: 'new',              // 需求单新建进 NEW，下一步人工/系统进 IN_PROGRESS + 启动 task_steps
                  // 选填：创建时可指定处理人 / 所属项目；不传则由后端路由分配
                  // project_id 绑定项目业务编码（project_code），project_name 存展示名
                  assigned_to: requirementAssignee || null,
                  project_id: requirementProject?.project_code || null,
                  project_name: requirementProject?.name || null,
                  metadata_info: {
                    business_value: requirementForm.business_value.trim(),
                    target_user: requirementForm.target_user.trim(),
                  },
                  // 业务专属时间（强类型）
                  expected_delivery_date: requirementForm.expected_date || null,
                };
                const resp = await request<{ id: number }>('/', {
                  method: 'POST',
                  body: JSON.stringify(body),
                });
                const newId = resp?.id;
                Toast({ message: newId ? '需求单创建成功' : '已创建', theme: 'success' });
                if (newId) navigate(`/tasks/${newId}`);
                setShowRequirementModal(false);
                resetRequirementForm();
                clearRequirementPerson();
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                Toast({ message: `创建失败：${msg}`, theme: 'error' });
              } finally {
                setCreatingRequirement(false);
              }
            }}
          >
            <FormItem label="标题">
              <ClearableInput
                value={requirementForm.title}
                onChange={(v) => setRequirementForm((p) => ({ ...p, title: String(v) }))}
                placeholder="例：用户中心支持第三方登录（微信/钉钉）"
              />
            </FormItem>
            <FormItem label="需求描述">
              <Textarea
                value={requirementForm.description}
                onChange={(v) => setRequirementForm((p) => ({ ...p, description: String(v) }))}
                placeholder="描述需求背景、现状问题、期望结果..."
                rows={3}
              />
            </FormItem>
            <FormItem label="业务价值">
              <ClearableInput
                value={requirementForm.business_value}
                onChange={(v) => setRequirementForm((p) => ({ ...p, business_value: String(v) }))}
                placeholder="例：提升用户留存 15%，降低客服接入成本"
              />
            </FormItem>
            <FormItem label="目标用户">
              <ClearableInput
                value={requirementForm.target_user}
                onChange={(v) => setRequirementForm((p) => ({ ...p, target_user: String(v) }))}
                placeholder="例：C 端个人用户 / B 端企业客户"
              />
            </FormItem>
            <FormItem label="所属项目">
              <ProjectSelect
                value={requirementProject?.project_code ?? null}
                onChange={(p) => {
                  if (!p) { setRequirementProject(null); return; }
                  setRequirementProject({
                    id: String(p.id ?? ''),
                    project_code: String(p.project_code ?? ''),
                    name: String(p.name ?? ''),
                  });
                }}
                placeholder="选择项目（可选）"
              />
            </FormItem>
            <FormItem label="处理人">
              <UserSelect
                value={requirementAssignee ?? null}
                onChange={(u) => {
                  if (!u) { setRequirementAssignee(null); return; }
                  setRequirementAssignee(String(u.id ?? ''));
                }}
                placeholder="选择处理人（可选）"
                title="选择处理人"
              />
            </FormItem>
            <FormItem label="优先级">
              <div className="tasks-create-modal__radio-group">
                {Object.entries(PRIORITY_DISPLAY_MAP).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${requirementForm.priority === value ? 'is-active' : ''}`}
                    onClick={() => setRequirementForm((p) => ({ ...p, priority: value as typeof requirementForm.priority }))}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </FormItem>
            <FormItem label="预计交付时间">
              <ClearableInput
                value={requirementForm.expected_date}
                onChange={(v) => setRequirementForm((p) => ({ ...p, expected_date: String(v) }))}
                placeholder="例：2026-01-31（默认 15 天后，可修改）"
              />
            </FormItem>
            <FormItem>
              <div className="tasks-create-modal__actions">
                <Button
                  theme="default"
                  block
                  onClick={() => {
                    setShowRequirementModal(false);
                    resetRequirementForm();
                    clearRequirementPerson();
                  }}
                >
                  取消
                </Button>
                <Button theme="primary" block type="submit" loading={creatingRequirement}>创建需求单</Button>
              </div>
            </FormItem>
          </Form>
        </div>
      </Popup>

      {/* 基线缺陷（FIX）创建弹窗 — bug 字段组 + ticket_type: 'fix' */}
      <Popup
        visible={showFixModal}
        onClose={() => {
          setShowFixModal(false);
          resetFixForm();
          clearFixPerson();
        }}
        placement="bottom"
        showOverlay
      >
        <div className="tasks-create-modal">
          <h4 className="tasks-create-modal__title">创建基线缺陷</h4>
          <Form
            onSubmit={async () => {
              if (creatingFix) return;
              if (!fixForm.title.trim()) { Toast({ message: '请填写缺陷标题', theme: 'warning' }); return; }
              if (!fixForm.steps_to_reproduce.trim()) { Toast({ message: '请填写复现步骤', theme: 'warning' }); return; }
              if (!fixForm.expected_result.trim()) { Toast({ message: '请填写预期结果', theme: 'warning' }); return; }
              if (!fixForm.actual_result.trim()) { Toast({ message: '请填写实际结果', theme: 'warning' }); return; }
              setCreatingFix(true);
              try {
                const body: Record<string, unknown> = {
                  title: fixForm.title.trim(),
                  description: fixForm.description.trim(),
                  ticket_type: 'fix',
                  priority: fixForm.priority,
                  status: 'new',
                  assigned_to: fixAssignee || null,
                  project_id: fixProject?.project_code || null,
                  project_name: fixProject?.name || null,
                  metadata_info: {
                    steps_to_reproduce: fixForm.steps_to_reproduce.trim(),
                    expected_result: fixForm.expected_result.trim(),
                    actual_result: fixForm.actual_result.trim(),
                    severity: fixForm.severity,
                    frequency: fixForm.frequency,
                    version: fixForm.version.trim(),
                  },
                };
                const resp = await request<{ id: number }>('/', {
                  method: 'POST',
                  body: JSON.stringify(body),
                });
                const newId = resp?.id;
                Toast({ message: newId ? '基线缺陷创建成功' : '已创建', theme: 'success' });
                if (newId) navigate(`/tasks/${newId}`);
                setShowFixModal(false);
                resetFixForm();
                clearFixPerson();
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                Toast({ message: `创建失败：${msg}`, theme: 'error' });
              } finally {
                setCreatingFix(false);
              }
            }}
          >
            <FormItem label="缺陷标题">
              <ClearableInput
                value={fixForm.title}
                onChange={(v) => setFixForm((p) => ({ ...p, title: String(v) }))}
                placeholder="例：v2.11.0 跨楼层充电不生效"
              />
            </FormItem>
            <FormItem label="问题描述">
              <Textarea
                value={fixForm.description}
                onChange={(v) => setFixForm((p) => ({ ...p, description: String(v) }))}
                placeholder="简要描述问题背景、影响范围..."
                rows={2}
              />
            </FormItem>
            <FormItem label="复现步骤">
              <Textarea
                value={fixForm.steps_to_reproduce}
                onChange={(v) => setFixForm((p) => ({ ...p, steps_to_reproduce: String(v) }))}
                placeholder="逐步描述如何复现该缺陷..."
                rows={3}
              />
            </FormItem>
            <FormItem label="预期结果">
              <Textarea
                value={fixForm.expected_result}
                onChange={(v) => setFixForm((p) => ({ ...p, expected_result: String(v) }))}
                placeholder="描述正常情况下应该出现的结果..."
                rows={2}
              />
            </FormItem>
            <FormItem label="实际结果">
              <Textarea
                value={fixForm.actual_result}
                onChange={(v) => setFixForm((p) => ({ ...p, actual_result: String(v) }))}
                placeholder="描述当前实际出现的异常结果..."
                rows={2}
              />
            </FormItem>
            <FormItem label="严重程度">
              <div className="tasks-create-modal__radio-group">
                {['致命', '严重', '一般', '轻微'].map((opt) => (
                  <button
                    key={opt}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${fixForm.severity === opt ? 'is-active' : ''}`}
                    onClick={() => setFixForm((p) => ({ ...p, severity: opt }))}
                  >{opt}</button>
                ))}
              </div>
            </FormItem>
            <FormItem label="出现频率">
              <div className="tasks-create-modal__radio-group">
                {['必现', '偶现', '概率性'].map((opt) => (
                  <button
                    key={opt}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${fixForm.frequency === opt ? 'is-active' : ''}`}
                    onClick={() => setFixForm((p) => ({ ...p, frequency: opt }))}
                  >{opt}</button>
                ))}
              </div>
            </FormItem>
            <FormItem label="优先级">
              <div className="tasks-create-modal__radio-group">
                {Object.entries(PRIORITY_DISPLAY_MAP).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`tasks-create-modal__radio-btn ${fixForm.priority === value ? 'is-active' : ''}`}
                    onClick={() => setFixForm((p) => ({ ...p, priority: value as typeof fixForm.priority }))}
                  >{label}</button>
                ))}
              </div>
            </FormItem>
            <FormItem label="涉及版本">
              <ClearableInput
                value={fixForm.version}
                onChange={(v) => setFixForm((p) => ({ ...p, version: String(v) }))}
                placeholder="例：v2.11.0（可留空）"
              />
            </FormItem>
            <FormItem label="所属项目">
              <ProjectSelect
                value={fixProject?.project_code ?? null}
                onChange={(p) => {
                  if (!p) { setFixProject(null); return; }
                  setFixProject({
                    id: String(p.id ?? ''),
                    project_code: String(p.project_code ?? ''),
                    name: String(p.name ?? ''),
                  });
                }}
                placeholder="选择项目（可选）"
              />
            </FormItem>
            <FormItem label="处理人">
              <UserSelect
                value={fixAssignee ?? null}
                onChange={(u) => {
                  if (!u) { setFixAssignee(null); return; }
                  setFixAssignee(String(u.id ?? ''));
                }}
                placeholder="选择处理人（可选）"
                title="选择处理人"
              />
            </FormItem>
            <FormItem>
              <div className="tasks-create-modal__actions">
                <Button
                  theme="default"
                  block
                  onClick={() => { setShowFixModal(false); resetFixForm(); clearFixPerson(); }}
                >取消</Button>
                <Button theme="primary" block type="submit" loading={creatingFix}>创建基线缺陷</Button>
              </div>
            </FormItem>
          </Form>
        </div>
      </Popup>
    </div>
  );
}
