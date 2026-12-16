// 我要摇人：历史工单列表（右上角 ≡ 入口）
// 数据源：AI 模块 GET /api/ai/memory/tickets/all（按当前用户过滤）
// 搜索：前端模糊过滤（title/description）；状态筛选：qaListTickets status filter（后端）
// 分页：每页 PAGE_SIZE 条，下拉刷新、触底加载更多。
import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { Loading, Toast, Button, Popup, DialogPlugin } from 'tdesign-mobile-react';
import AppButton from '@/shared/components/AppButton';
import { Search, Star } from 'lucide-react';
import { qaListTickets, type AiTicketBrief } from '@/api/ai';
import { toggleTaskFollow } from '@/api/taskFollow';
import { urgeTicket, reportTicket, cancelTicket, reDispatchTicket, fetchRedispatch } from '@/api/ticket';
import type { RedispatchCandidate } from '@/api/ticket';
import RedispatchCandidateList from '@/shared/components/RedispatchCandidateList';
import { isTerminalTicketStatus, canUrgeTicket, canReportTicket, canShowCancelButton, canCancelTicketByUser } from '@/shared/constants/ticket';
import { useHorizontalScroll } from '@/shared/hooks/useHorizontalScroll';
import { useWorkbenchStore } from '@/stores/workbench';
import { useAuthStore } from '@/stores/auth';
import PullToRefresh from '@/shared/components/PullToRefresh';
import UserSelect from '@/shared/components/UserSelect';
import TitleEllipsis from '@/shared/components/TitleEllipsis';
import ParticipantStack, { type ParticipantItem } from '@/shared/components/ParticipantStack';
import PersonArrow from '@/shared/components/PersonArrow';
import { formatDateTime } from '@/shared/utils/url';
import { navigateInWechat } from '@/shared/utils/wechatJsSdk';
import type { UserItem } from '@/api/users';
import { captureHistoryScrollFromDom, readHistoryScrollEntry, callHistoryScroll } from './callHistoryScroll';

const PAGE_SIZE = 20;
// 返回恢复滚动（ORS-1447）的补拉页数上限：防请求风暴；超限位置钳在已拉到的
// 部分（恢复不了就放弃清档）。
const MAX_CATCHUP_PAGES = 12;

// 筛选状态持久化：跳转详情页会卸载本组件，返回时用 sessionStorage 恢复上次筛选，
// 避免「返回后回到全部工单」而非保持筛选结果页。
const HISTORY_FILTER_STATUS_KEY = 'call.history.statusFilter';
const HISTORY_FILTER_SEARCH_KEY = 'call.history.search';
// 「我关注的」开关（与状态筛选叠加）：同样随会话恢复，返回列表页保持上次视图
const HISTORY_FILTER_FOLLOWED_KEY = 'call.history.followedOnly';

const readSession = (key: string, fallback: string): string => {
  try { return sessionStorage.getItem(key) ?? fallback; } catch { return fallback; }
};
const writeSession = (key: string, value: string) => {
  try { sessionStorage.setItem(key, value); } catch { /* 忽略隐私模式等写入失败 */ }
};


const TYPE_LABEL: Record<string, string> = {
  problem: '报障', bug: '缺陷', feature: '需求', support: '支持', other: '其他',
};
// 类型 Tag 色调（设计稿 kindTone：需求 blue / 报障·缺陷 gray / 支持·其他 muted）
const TYPE_TONE: Record<string, string> = {
  feature: 'blue', problem: 'gray', bug: 'gray', support: 'muted', other: 'muted',
};
// 列表仅展示「除已关闭外」的工单；countKey 对应列表接口返回 by_status 的键（'__active__' 表示除已关闭外总数）
const STATUS_TABS = [
  { value: '', label: '全部', countKey: '__active__' },
  { value: 'new', label: '待处理', countKey: 'new' },
  { value: 'in_progress', label: '处理中', countKey: 'in_progress' },
  { value: 'pending', label: '已挂起', countKey: 'pending' },
  { value: 'resolved', label: '已解决', countKey: 'resolved' },
  { value: 'canceled', label: '已取消', countKey: 'canceled' },
  { value: 'closed', label: '已关闭', countKey: 'closed' },
];
// 状态徽标：浅灰底 + 蓝阶文字（设计稿 statusStyles 映射）
const STATUS_META: Record<string, { label: string; color: string; bg: string }> = {
  new:         { label: '待处理', color: 'var(--blue-3)', bg: 'var(--secondary)' },
  pending:     { label: '已挂起', color: 'var(--blue-2)', bg: 'var(--secondary)' },
  dispatched:  { label: '已派单', color: 'var(--blue-3)', bg: 'var(--secondary)' },
  in_progress: { label: '处理中', color: 'var(--blue-2)', bg: 'var(--secondary)' },
  resolved:    { label: '已解决', color: 'var(--blue-1)', bg: 'var(--secondary)' },
  canceled:    { label: '已取消', color: 'var(--muted-foreground)', bg: 'var(--secondary)' },
  closed:      { label: '已关闭', color: 'var(--muted-foreground)', bg: 'var(--secondary)' },
};

export default function HistoryTickets({ showHeader = true }: { showHeader?: boolean }) {
  const navigate = useNavigate();
  // 最新列表长度 ref：进详情前抓「已加载深度」、恢复流程补拉循环都用它读取
  const ticketsRef = useRef<AiTicketBrief[]>([]);
  // 点参与人头像 → 进详情页并定位到讨论区（DiscussionPanel.locateComment 同口径）
  const openParticipantDiscussion = useCallback((taskId: number | string, authorUsername: string) => {
    // 进详情前抓滚动位置+已加载深度（PC 微信整页跳转也覆盖；见 callHistoryScroll）
    captureHistoryScrollFromDom(ticketsRef.current.length);
    const qs = new URLSearchParams({ focus: 'discussion', author: authorUsername });
    // PC 微信不认 JS-SDK 分享 link、只认「最近一次整页加载时的 URL」，SPA 进详情会让转发卡片
    // 停留在旧工单，故统一走 navigateInWechat（PC 微信整页跳转，其他端等价 navigate）
    navigateInWechat(navigate, `/call/ticket/db_${taskId}?${qs.toString()}`);
  }, [navigate]);
  const tasksRefreshKey = useWorkbenchStore((s) => s.tasksRefreshKey);
  const refreshTasks = useWorkbenchStore((s) => s.refreshTasks);
  const username = useAuthStore((s) => s.username);
  const userId = useAuthStore((s) => s.userId);
  const isAdmin = useAuthStore((s) => s.isAdmin);

  // 状态 tab 栏横向滚动 ref（PC 桌面端滚轮/拖拽横滑，移动端原生触摸滑动）
  const tabsRef = useRef<HTMLDivElement>(null);
  useHorizontalScroll(tabsRef);

  const [tickets, setTickets] = useState<AiTicketBrief[]>([]);
  ticketsRef.current = tickets;
  const [loading, setLoading] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const hasMoreRef = useRef(hasMore);
  hasMoreRef.current = hasMore;
  const [skip, setSkip] = useState(0);
  // 筛选状态初值从 sessionStorage 恢复（详情页返回后保持上次筛选结果）
  const [search, setSearch] = useState(() => readSession(HISTORY_FILTER_SEARCH_KEY, ''));
  const [statusFilter, setStatusFilter] = useState(() => readSession(HISTORY_FILTER_STATUS_KEY, ''));
  // 「我关注的」：与状态 tab 叠加的独立开关（关闭时不传该参数，后端行为与改造前一致）
  const [followedOnly, setFollowedOnly] = useState(() => readSession(HISTORY_FILTER_FOLLOWED_KEY, '') === '1');
  const [statusCounts, setStatusCounts] = useState<Record<string, number>>({});

  // ── 返回恢复滚动（ORS-1447）──
  // 挂载时读一次存档：有存档 = 从详情（或别处）回到列表，待数据到位后恢复；
  // 恢复目标 = 抓取时的 scrollTop；恢复前先补拉到抓取时的已加载深度（触底加载列表）。
  // scrollTop=0（在顶部进的详情）无需恢复，mount 即消费存档，免白跑补拉。
  const [savedEntry] = useState(() => {
    const entry = readHistoryScrollEntry();
    if (!entry) return null;
    if (entry.scrollTop <= 0) {
      callHistoryScroll.clear();
      return null;
    }
    return entry;
  });
  const pendingRestoreRef = useRef<{ targetLoaded: number } | null>(
    savedEntry ? { targetLoaded: savedEntry.loadedCount ?? PAGE_SIZE } : null,
  );
  const restoringRef = useRef(false);
  // loadInitial 定义在前、attemptRestore 定义在后：经 ref 中转调用
  const attemptRestoreRef = useRef<(() => void) | null>(null);

  // 构造筛选参数：admin 不过滤，其余按当前用户过滤；「全部」= 除已关闭外全部
  const buildFilters = useCallback(() => {
    const f: {
      status?: string; keyword?: string; username?: string; exclude_status?: string;
      viewer?: string; followed?: boolean;
    } = {};
    if (statusFilter) f.status = statusFilter;
    // 历史工单默认排除已关闭；草稿是个人未完成单，只在「待我处理」出现，不混进历史
    else f.exclude_status = 'closed,draft';
    // 用户可能输入 #123 来表示工单编号，需先去掉 # 前缀再传给后端
    if (search.trim()) f.keyword = search.trim().replace(/^#/, '');
    if (!isAdmin && username) f.username = username;
    // 关注维度与「看谁的工单」解耦：viewer 恒传当前登录用户（admin 虽不过滤创建者，
    // 但仍需回填自己的星标态）；followed 为独立的「我关注的」开关，与状态筛选叠加。
    if (username) f.viewer = username;
    if (followedOnly) f.followed = true;
    return f;
  }, [statusFilter, search, username, isAdmin, followedOnly]);
  const buildFiltersRef = useRef(buildFilters);
  buildFiltersRef.current = buildFilters;

  // 首屏 / 下拉刷新：重置分页
  const loadInitial = useCallback(async () => {
    setLoading(true);
    try {
      const res = await qaListTickets(0, PAGE_SIZE, buildFilters());
      const items = res?.data?.items || [];
      const total = res?.data?.total ?? items.length;
      setTickets(items);
      setSkip(items.length);
      setHasMore(total > items.length);
      // ref 在 render 期才同步，而尾部 attemptRestore 会在 re-render 前同步触发，
      // 这里必须就地同步，否则补拉循环读到旧值（无更多/0 条）而直接退出
      ticketsRef.current = items;
      hasMoreRef.current = total > items.length;
      // 复用列表接口返回的各状态分布 + 除已关闭外总数，填充 tab 计数（无需额外统计接口）
      const d = res?.data;
      if (d?.by_status) setStatusCounts({ ...d.by_status, __active__: d.active_total ?? 0 });
    } catch (err) {
      Toast({ message: `历史工单加载失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
    // 挂在这里而非 mount effect：任何刷新路径（首拉/下拉/store refreshKey）后都能续上恢复流程；
    // 无待恢复存档时零开销直返。
    attemptRestoreRef.current?.();
  }, [buildFilters]);

  // 触底加载更多：追加下一页
  const loadMore = useCallback(async () => {
    // 恢复补拉进行中勿并发追加（两边各自游标会拉到同一页，key 重复崩 React）
    if (restoringRef.current) return;
    const res = await qaListTickets(skip, PAGE_SIZE, buildFilters());
    const items = res?.data?.items || [];
    const total = res?.data?.total ?? 0;
    setTickets((prev) => [...prev, ...items]);
    setSkip((s) => s + items.length);
    setHasMore(total > skip + items.length);
  }, [skip, buildFilters]);
  const loadMoreRef = useRef(loadMore);
  loadMoreRef.current = loadMore;

  // 恢复滚动（ORS-1447）：先补拉到进详情时的深度（触底加载列表不补拉撑不起旧
  // scrollTop），数据到位后等容器高度撑起再写回（短轮询重试，同系统任务页 TasksView
  // 的恢复口径）。筛选变更会把 pending 置空 → 循环与写回自动放弃。
  const attemptRestore = useCallback(() => {
    const pending = pendingRestoreRef.current;
    if (!pending || restoringRef.current) return;
    restoringRef.current = true;
    void (async () => {
      let pages = 0;
      // 独立游标取数：不复用 loadMore（其 skip 读 state 闭包，连续 await 之间
      // re-render 未发生时会重复请求同一页）
      let fetched = ticketsRef.current.length;
      try {
        while (
          pendingRestoreRef.current != null &&
          fetched < pending.targetLoaded &&
          hasMoreRef.current &&
          pages < MAX_CATCHUP_PAGES
        ) {
          pages += 1;
          const res = await qaListTickets(fetched, PAGE_SIZE, buildFiltersRef.current());
          if (pendingRestoreRef.current == null) break; // 期间筛选被改，本页丢弃
          const items = res?.data?.items || [];
          if (!items.length) break; // 防空页空转
          const total = res?.data?.total ?? 0;
          setTickets((prev) => [...prev, ...items]);
          setSkip((s) => s + items.length);
          setHasMore(total > fetched + items.length);
          hasMoreRef.current = total > fetched + items.length;
          fetched += items.length;
          ticketsRef.current = [...ticketsRef.current, ...items];
        }
      } finally {
        let tries = 0;
        const attempt = () => {
          if (pendingRestoreRef.current == null) {
            // 期间用户改了筛选（存档已随之清掉）→ 放弃恢复
            restoringRef.current = false;
            return;
          }
          if (callHistoryScroll.restoreIntoDom()) {
            // 写回成功（内部已一次性消费存档）
            pendingRestoreRef.current = null;
            restoringRef.current = false;
            return;
          }
          if (tries >= 8) {
            // 高度始终撑不起（短列表/超上限钳底）也别把脏存档留给下次
            callHistoryScroll.clear();
            pendingRestoreRef.current = null;
            restoringRef.current = false;
            return;
          }
          tries += 1;
          window.setTimeout(attempt, 50);
        };
        window.setTimeout(attempt, 0);
      }
    })();
  }, []);
  attemptRestoreRef.current = attemptRestore;

  // 联动加载：statusFilter 变 → 立即加载（含 keyword 联动）；search 变 → 防抖 400ms（非空）；search 空 → 立即
  const loadInitialRef = useRef(loadInitial);
  loadInitialRef.current = loadInitial;
  // 筛选变化即持久化，返回列表页时恢复保持筛选结果
  useEffect(() => { writeSession(HISTORY_FILTER_SEARCH_KEY, search); }, [search]);
  useEffect(() => { writeSession(HISTORY_FILTER_STATUS_KEY, statusFilter); }, [statusFilter]);
  useEffect(() => { writeSession(HISTORY_FILTER_FOLLOWED_KEY, followedOnly ? '1' : ''); }, [followedOnly]);
  const prevStatus = useRef(statusFilter);
  const prevFollowed = useRef(followedOnly);
  const prevSearch = useRef(search);
  const prevIsAdmin = useRef(isAdmin);
  useEffect(() => {
    const statusChanged = prevStatus.current !== statusFilter;
    const followedChanged = prevFollowed.current !== followedOnly;
    const searchChanged = prevSearch.current !== search;
    const adminChanged = prevIsAdmin.current !== isAdmin;
    prevStatus.current = statusFilter;
    prevFollowed.current = followedOnly;
    prevSearch.current = search;
    prevIsAdmin.current = isAdmin;
    // 用户主动改筛选（或 admin 态异步回填）→ 旧滚动位置对新列表无意义：
    // 丢弃存档并中止进行中的恢复流程
    if (statusChanged || followedChanged || searchChanged || adminChanged) {
      pendingRestoreRef.current = null;
      callHistoryScroll.clear();
    }
    // status / 我关注的 切换、或 search 为空 → 立即加载；search 非空 → 防抖（避免每次按键请求）
    if (statusChanged || followedChanged || !search.trim()) {
      loadInitialRef.current();
      return;
    }
    const t = setTimeout(() => { loadInitialRef.current(); }, 400);
    return () => clearTimeout(t);
    // isAdmin 变化（刷新后 fetchUserDetails 异步回填，false→true）需重载：
    // admin 不加 username 过滤，避免首屏只显示自己创建的工单
  }, [statusFilter, search, isAdmin, followedOnly]);

  // 星标关注切换：乐观更新 + 失败回滚（口径同系统任务页 TasksView.handleToggleFollow）。
  // 正在「我关注的」视图里取消关注时，该卡片应从列表消失，静默重拉一次。
  const handleToggleFollow = useCallback(async (id: number, follow: boolean) => {
    setTickets((prev) => prev.map((t) => (t.id === id ? { ...t, is_followed: follow } : t)));
    const ok = await toggleTaskFollow(id, follow);
    if (!ok) {
      setTickets((prev) => prev.map((t) => (t.id === id ? { ...t, is_followed: !follow } : t)));
      Toast({ message: follow ? '关注失败，请重试' : '取消关注失败，请重试', theme: 'error' });
      return;
    }
    if (followedOnly && !follow) loadInitialRef.current();
  }, [followedOnly]);

  // 点工单卡片 → 进详情：先抓滚动位置+已加载深度，返回列表时恢复（ORS-1447）
  const openTicketDetail = useCallback((t: AiTicketBrief) => {
    captureHistoryScrollFromDom(ticketsRef.current.length);
    navigateInWechat(navigate, `/call/ticket/db_${t.id}`);
  }, [navigate]);

  // 后端已按 keyword 搜索，前端无需再过滤
  const displayedTickets = tickets;

  type ActionType = 'urge' | 'report' | 'cancel';
  const [acting, setActing] = useState<{ id: number; action: ActionType } | null>(null);

  // 催办/上报：先选用户
  const [actionTicket, setActionTicket] = useState<AiTicketBrief | null>(null);
  const [actionType, setActionType] = useState<'urge' | 'report'>('urge');
  const [actionUser, setActionUser] = useState<UserItem | null>(null);
  const [showActionPopup, setShowActionPopup] = useState(false);

  // 重新派单：必选用户倾向派单人 + 可选备注（M2：候选列表来自详情 redispatch.candidates）
  const [redispatchTicket, setRedispatchTicket] = useState<AiTicketBrief | null>(null);
  const [redispatchCands, setRedispatchCands] = useState<RedispatchCandidate[] | null>(null);
  const [redispatchRefDept, setRedispatchRefDept] = useState<string | null>(null);
  const [redispatchCand, setRedispatchCand] = useState<RedispatchCandidate | null>(null);
  const [redispatchRemark, setRedispatchRemark] = useState('');
  const [showRedispatchPopup, setShowRedispatchPopup] = useState(false);
  const [redispatching, setRedispatching] = useState(false);
  const [redispatchLoading, setRedispatchLoading] = useState(false);

  const openActionPopup = (e: React.MouseEvent, t: AiTicketBrief, type: 'urge' | 'report') => {
    e.stopPropagation();
    if (!t.id) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    setActionTicket(t);
    setActionType(type);
    setActionUser(null);
    setShowActionPopup(true);
  };

  const handleActionConfirm = async () => {
    if (!actionTicket?.id || !actionUser) { Toast({ message: '请选择通知用户', theme: 'warning' }); return; }
    setActing({ id: actionTicket.id, action: actionType });
    setActing(null); // 关闭按钮 loading 态由 popup loading 控制
    try {
      if (actionType === 'urge') {
        await urgeTicket(actionTicket.id, actionUser.id);
        Toast({ message: '已催办，已通知处理人', theme: 'success' });
      } else {
        await reportTicket(actionTicket.id, actionUser.id);
        Toast({ message: '已上报，已通知上级', theme: 'success' });
      }
      setShowActionPopup(false);
    } catch (err) {
      Toast({ message: `${actionType === 'urge' ? '催办' : '上报'}失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setActing(null);
    }
  };

  const doCancel = async (t: AiTicketBrief) => {
    if (!t.id) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    setActing({ id: t.id, action: 'cancel' });
    try { await cancelTicket(t.id); Toast({ message: '已撤回，工单已取消', theme: 'success' }); loadInitial(); }
    catch (err) { Toast({ message: `撤回失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' }); }
    finally { setActing(null); }
  };

  const handleCancel = (e: React.MouseEvent, t: AiTicketBrief) => {
    e.stopPropagation();
    if (!t.id) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    const dlg = DialogPlugin.confirm!({
      title: '撤回工单',
      content: '撤回后工单将变为「已取消」，确认撤回吗？',
      confirmBtn: '撤回',
      cancelBtn: '再想想',
      onConfirm: () => { doCancel(t); dlg.destroy(); },
    });
  };

  const openRedispatchPopup = (e: React.MouseEvent, t: AiTicketBrief) => {
    e.stopPropagation();
    if (!t.id) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    const strongText = `${t.title || ''}\n${t.description || ''}`;
    const strongMatch = strongText.match(/指定(?:处理人|人|人员)[:：]\s*([^\]\s，,；;:：）)】]{2,6})/);
    setRedispatchTicket(t);
    setRedispatchCand(null);
    setRedispatchRemark('');
    setRedispatchCands(null);
    setRedispatchRefDept(null);
    setRedispatchLoading(true);
    fetchRedispatch(t.id)
      .then((rd) => {
        const unresolved = (rd?.result?.profile?.specified_name || '').trim();
        if (strongMatch && !unresolved) {
          Toast({ message: `该工单已指定处理人「${strongMatch[1]}」，无法重新派单`, theme: 'warning' });
          setRedispatchTicket(null);
          return;
        }
        setRedispatchCands(rd?.candidates ?? null);
        setRedispatchRefDept(rd?.result?.profile?.dept || null);
        setShowRedispatchPopup(true);
      })
      .catch(() => {
        if (strongMatch) {
          Toast({ message: `该工单已指定处理人「${strongMatch[1]}」，无法重新派单`, theme: 'warning' });
          setRedispatchTicket(null);
          return;
        }
        setRedispatchCands(null);
        setRedispatchRefDept(null);
        setShowRedispatchPopup(true);
      })
      .finally(() => setRedispatchLoading(false));
  };

  const handleRedispatchConfirm = async () => {
    if (!redispatchTicket?.id) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    if (!redispatchCand?.engineer_id) { Toast({ message: '请选择倾向处理人', theme: 'warning' }); return; }
    setRedispatching(true);
    try {
      await reDispatchTicket(redispatchTicket.id, redispatchCand.engineer_id, redispatchRemark.trim() || undefined);
      Toast({ message: '已重新派单，正在重新推荐处理人', theme: 'success' });
      setShowRedispatchPopup(false);
      // 重新派单后端会先清空 assigned_to（回 new 态）再异步重派：
      // ① 立即 loadInitial 一次，让列表马上从「旧处理人」变成「派单中」；
      // ② 再启动轮询（5s×12=60s），直到该工单派单完成（assigned_to 非空）自动显示新处理人；
      // ③ 发出全局工单变更信号，让「摇人对话气泡」（ChatPanel）同步该工单派单状态。
      loadInitial();
      startRedispatchPoll(redispatchTicket.id);
      refreshTasks();
    } catch (err) {
      Toast({ message: `重新派单失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setRedispatching(false);
    }
  };

  // ── 重新派单后轮询：直到目标工单派单完成，列表自动显示新处理人 ──
  const redispatchPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const stopRedispatchPoll = useCallback(() => {
    if (redispatchPollRef.current) {
      clearInterval(redispatchPollRef.current);
      redispatchPollRef.current = null;
    }
  }, []);

  const startRedispatchPoll = (ticketId: number) => {
    stopRedispatchPoll();
    let attempts = 0;
    redispatchPollRef.current = setInterval(async () => {
      attempts++;
      try {
        const res = await qaListTickets(0, PAGE_SIZE, buildFilters());
        const items = res?.data?.items || [];
        const total = res?.data?.total ?? items.length;
        const target = items.find((x) => x.id === ticketId);
        // 派单完成：目标工单不再处于"派单中"（status=new 且处理人为空），或已不在当前视图
        const done = target
          ? !(target.status === 'new' && !target.assigned_to && !target.assigned_to_name)
          : true; // 找不到目标也停止（可能已离开当前筛选视图）
        if (done || attempts >= 12) {
          stopRedispatchPoll();
          // 用最新数据替换列表，让"派单中"实时变成新处理人
          setTickets(items);
          setSkip(items.length);
          setHasMore(total > items.length);
          return;
        }
      } catch {
        /* 单次失败继续轮询 */
      }
    }, 5000);
  };

  // 组件卸载清理轮询，避免卸载后 setState
  useEffect(() => () => { stopRedispatchPoll(); }, [stopRedispatchPoll]);

  return (
    <div className="history-tickets">
      {showHeader && (
        <div className="history-tickets__head">
          <span>历史工单</span>
          <span className="history-tickets__count">{statusCounts.__active__ ?? tickets.length}</span>
        </div>
      )}
      {/* 搜索 + 状态快捷筛选 */}
      <div className="history-toolbar">
        <div className="history-search-wrap">
          <Search className="history-search__icon" size={16} strokeWidth={2} />
          <input
            className="history-search"
            placeholder="搜索工单编号/标题/描述（如 #123）…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {search && (
            <button type="button" className="history-search__clear" onClick={() => setSearch('')} aria-label="清空">×</button>
          )}
        </div>
        {/* 横向滚动容器 */}
        <div
          ref={tabsRef}
          className="history-tabs"
        >
          {STATUS_TABS.map((tab) => {
            const count = statusCounts[tab.countKey];
            return (
              <div key={tab.value} className="history-tab-wrap">
                <button
                  type="button"
                  className={`history-tab${statusFilter === tab.value ? ' is-active' : ''}`}
                  onClick={() => setStatusFilter(statusFilter === tab.value ? '' : tab.value)}
                >
                  {tab.label}
                </button>
                {count != null && <span className="history-tab__count">{count}</span>}
              </div>
            );
          })}
          {/* 「我关注的」开关：放在状态 tabs 末尾，与状态筛选叠加（可查「我关注的 + 处理中」）。
              用独立类名 + 星标图标与互斥单选的状态 tab 区分，避免被误读成单选。 */}
          <div className="history-tab-wrap">
            <button
              type="button"
              className={`history-tab history-tab--follow${followedOnly ? ' is-active' : ''}`}
              aria-pressed={followedOnly}
              title={followedOnly ? '不再只看我关注的' : '只看我关注的'}
              onClick={() => setFollowedOnly((v) => !v)}
            >
              <Star size={13} strokeWidth={2} fill={followedOnly ? 'currentColor' : 'none'} />
              我关注的
            </button>
          </div>
        </div>
      </div>

      <PullToRefresh
        className="history-tickets__viewport"
        onRefresh={loadInitial}
        onLoadMore={loadMore}
        hasMore={hasMore}
        showFooter={displayedTickets.length > 0}
        refreshKey={tasksRefreshKey}
      >
        {loading ? (
          <Loading text="加载中…" />
        ) : displayedTickets.length === 0 ? (
          <div className="history-tickets__empty">
            {search ? '无匹配工单' : followedOnly ? '暂无关注的工单' : '暂无历史工单'}
          </div>
        ) : (
          displayedTickets.map((t) => {
            const statusMeta = STATUS_META[t.status || ''] || { label: t.status || '', color: 'var(--muted-foreground)', bg: 'var(--secondary)' };
            return (
            /* 用 DB id（Task.id）导航：同一会话多次转单时 session_id 会重复
               （external_id 靠 ticket_seq 区分，DB 唯一约束在 (source, external_id) 而非 session_id），
               用 session_id 导航会让详情页 qaGetTicket 命中歧义结果——点的是当前工单，
               显示却是同 session 的另一条。DB id 唯一定位，彻底消除歧义。 */
            <div
              key={t.id}
              className="history-row"
              onClick={() => openTicketDetail(t)}
            >
              {/* 顶行（设计稿：类型 Tag + 标题 flex-1 截断 + 编号胶囊 + 日期） */}
              <div className="history-row__top">
                {t.type && <span className={`history-row__kind history-row__kind--${TYPE_TONE[t.type] || 'muted'}`}>{TYPE_LABEL[t.type] || t.type}</span>}
                <TitleEllipsis text={t.title || '(无标题)'} lines={2} titleClassName="history-row__title" as="span" fontSize={14.5} lineHeight={1.4} />
                <span className="history-row__id">#{t.id}</span>
                <span className="history-row__date">{formatDateTime(t.created_at ?? '').slice(0, 10)}</span>
                {/* 关注星标：视觉复用系统任务页的 .task-card2__star；
                    stopPropagation 阻止冒泡到整行 onClick（避免点星标误开详情），乐观更新见 handleToggleFollow */}
                <button
                  type="button"
                  className={`task-card2__star${t.is_followed ? ' is-followed' : ''}`}
                  aria-label={t.is_followed ? '取消关注' : '添加关注'}
                  title={t.is_followed ? '取消关注' : '添加关注'}
                  aria-pressed={!!t.is_followed}
                  onClick={(e) => { e.stopPropagation(); handleToggleFollow(t.id, !t.is_followed); }}
                >
                  <Star size={17} strokeWidth={2} fill={t.is_followed ? 'currentColor' : 'none'} />
                </button>
              </div>
              {t.description && <span className="history-row__summary">{t.description}</span>}
              {t.project && <span className="history-row__project">所属项目：{t.project}</span>}
              {/* 派单提醒：标签蓝、正文灰，超长省略，跟随整行点击进详情 */}
              {t.redispatch_tip && (
                <div className="history-row__tip">
                  <span className="history-row__tip-label">派单提醒：</span>
                  <span className="history-row__tip-text">{t.redispatch_tip}</span>
                </div>
              )}
              {/* 人员流转（设计稿：发起人头像+姓名 | 流线区——细线贯穿、参与人头像堆叠骑线居中、箭头头部收于右端 | 处理人）。
                  派单中（status=new 且处理人未写入，AI 派单 Worker 60s 轮询中）：显示「派单中」呼吸动效 */}
              <div className="task-card2__people">
                <div className="task-card2__person task-card2__person--creator" title={`发起人：${t.created_by_name || t.created_by || '-'}`} aria-label={`发起人：${t.created_by_name || t.created_by || '-'}`}>
                  <span className="task-card2__avatar">{(t.created_by_name || t.created_by || '?').slice(0, 1).toUpperCase()}</span>
                  <span className="task-card2__person-name">{t.created_by_name || t.created_by || '-'}</span>
                  {/* 代他人提单（代理提单）：所有视角统一「代 X」（X=被代提人；
                      未注册/未实名缺省未知用户）。列表卡片空间窄，不加「提交」二字
                      （详情页横幅仍为「代 X 提交」）。视角标记作闸门防脱敏泄漏。 */}
                  {(t.is_proxy_agent || t.is_principal || t.is_proxy_assignee) && t.proxy_relation_status && (
                    <span
                      className="proxy-card-pill proxy-card-pill--mini"
                      title={`代 ${t.proxy_principal_name || '未知用户'}`}
                    >
                      {t.proxy_principal_name ? `代 ${t.proxy_principal_name}` : '代未知用户'}
                    </span>
                  )}
                </div>
                <div className={(t.participants || []).length > 0 ? 'task-card2__flow task-card2__flow--stacked' : 'task-card2__flow'}>
                  {/* 线在前、堆叠在后：有堆叠时线退到底部作下划线，头像在线上方 */}
                  <PersonArrow />
                  <ParticipantStack
                    participants={(t.participants || []) as ParticipantItem[]}
                    onLocate={(p) => { if (p?.username) openParticipantDiscussion(t.id, p.username); }}
                  />
                </div>
                {(t.status === 'new' && !t.assigned_to && !t.assigned_to_name) ? (
                  <div className="task-card2__person task-card2__person--assignee" title="U老师 正在派单" aria-label="U老师 正在派单">
                    <span className="task-card2__avatar task-card2__avatar--assignee task-card2__avatar--dispatching"><i className="dispatch-pulse" /></span>
                    <span className="task-card2__person-name task-card2__person-name--dispatching">派单中</span>
                  </div>
                ) : (
                  <div className="task-card2__person task-card2__person--assignee" title={`处理人：${t.assigned_to_name || t.assigned_to || '-'}`}>
                    <span className="task-card2__avatar task-card2__avatar--assignee">{(t.assigned_to_name || t.assigned_to || '?').slice(0, 1).toUpperCase()}</span>
                    <span className="task-card2__person-name">{t.assigned_to_name || t.assigned_to || '-'}</span>
                  </div>
                )}
              </div>
              {/* 底部行（设计稿：状态/优先级 Tag bg-secondary text-blue-2 + 操作按钮组） */}
              <div className="history-row__bottom">
                <div className="history-row__bottom-tags">
                  {statusMeta.label && (
                    <span className="history-row__status" style={{ color: 'var(--blue-2)', background: 'var(--secondary)' }}>{statusMeta.label}</span>
                  )}
                  {t.priority && <span className="history-row__priority-tag">{t.priority}</span>}
                  {/* 代他人提单：他人代我提交、仍待我确认的单（品牌色圆点角标） */}
                  {t.is_principal && t.proxy_relation_status === 'pending' && (
                    <span
                      className="proxy-card-pill proxy-card-pill--pending"
                      title="他人代你提交的工单，待你确认跟进"
                    >
                      <span className="proxy-card-pill__dot" />
                      待你跟进
                    </span>
                  )}
                </div>
                {/* 操作按钮：已解决/已取消/已关闭（终态）整组不显示；
                    待处理/已挂起可催办、撤回；处理中仅可上报；不可用按钮禁用 */}
                {!isTerminalTicketStatus(t.status) && (
                  <div className="history-row__actions" onClick={(e) => e.stopPropagation()}>
                    <AppButton tone="blue" size="extra-small" disabled={!canUrgeTicket(t.status) || (acting?.id === t.id && acting?.action === 'urge')} title={canUrgeTicket(t.status) ? undefined : '仅待处理/已挂起工单可催办'} aria-label={canUrgeTicket(t.status) ? undefined : '催办（仅待处理/已挂起工单可催办）'} onClick={(e) => openActionPopup(e, t, 'urge')}>催办</AppButton>
                    <AppButton tone="blue" size="extra-small" disabled={!canReportTicket(t.status) || (acting?.id === t.id && acting?.action === 'report')} title={canReportTicket(t.status) ? undefined : '仅处理中工单可上报'} aria-label={canReportTicket(t.status) ? undefined : '上报（仅处理中工单可上报）'} onClick={(e) => openActionPopup(e, t, 'report')}>上报</AppButton>
                    {(t.source === 'ai' || !t.source) && !!t.assigned_to && (
                    <AppButton tone="blue" size="extra-small" loading={redispatching && redispatchTicket?.id === t.id} onClick={(e) => openRedispatchPopup(e, t)}>重新派单</AppButton>
                    )}
                    {canShowCancelButton(t.status) && canCancelTicketByUser(t.created_by, username, isAdmin, userId) && (
                    <AppButton tone="blue" size="extra-small" loading={acting?.id === t.id && acting?.action === 'cancel'} disabled={acting?.id === t.id && acting?.action === 'cancel'} onClick={(e) => handleCancel(e, t)}>撤回</AppButton>
                    )}
                  </div>
                )}
              </div>
            </div>
            );
          })
        )}
      </PullToRefresh>

      {/* 催办/上报 用户选择弹窗 */}
      <Popup visible={showActionPopup} onClose={() => setShowActionPopup(false)} placement="bottom" showOverlay>
        <div className="conv-dialog">
          <h4 className="conv-dialog__title">{actionType === 'urge' ? '催办 — 选择通知用户' : '上报 — 选择通知用户'}</h4>
          <div style={{ marginBottom: 16 }}>
            <UserSelect
              value={actionUser?.id ?? null}
              onChange={(u) => setActionUser(u)}
              placeholder="选择通知对象"
              title="选择通知用户"
            />
          </div>
          <div className="conv-dialog__btns">
            <Button block theme="default" onClick={() => setShowActionPopup(false)}>取消</Button>
            <Button block theme="primary" disabled={!actionUser} loading={!!acting} onClick={handleActionConfirm}>确定</Button>
          </div>
        </div>
      </Popup>

      {/* 重新派单 弹窗（必选倾向处理人 + 可选备注） */}
      <Popup visible={showRedispatchPopup} onClose={() => setShowRedispatchPopup(false)} placement="bottom" showOverlay>
        <div className="conv-dialog">
          <h4 className="conv-dialog__title">重新派单</h4>
          <p className="conv-dialog__msg">将强制重新智能派单，请选择倾向处理人（不保证100%采纳，仅加权）</p>
          <div style={{ marginBottom: 16 }}>
            <RedispatchCandidateList
              candidates={redispatchCands}
              refDept={redispatchRefDept}
              value={redispatchCand?.engineer_id ?? null}
              onChange={setRedispatchCand}
              loading={redispatchLoading}
            />
          </div>
          <input
            className="conv-dialog__input"
            placeholder="备注（可选）：换人原因或给新处理人的说明"
            value={redispatchRemark}
            onChange={(e) => setRedispatchRemark(e.target.value)}
            maxLength={200}
          />
          <div className="conv-dialog__btns">
            <Button block theme="default" onClick={() => setShowRedispatchPopup(false)}>取消</Button>
            <Button block theme="primary" disabled={!redispatchCand} loading={redispatching} onClick={handleRedispatchConfirm}>确定重新派单</Button>
          </div>
        </div>
      </Popup>
    </div>
  );
}
