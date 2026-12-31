// 工单详情 · 共享讨论区组件
// 历史工单详情页（pages/call/TicketDetailPage）与系统任务工单详情页（pages/tasks/TaskDetailPage）复用。
// 数据共享：两端都走 /api/tasks/{id}/comments（同一工单 → 同一评论流）。
// 布局：当前用户消息靠右（is-right + is-self 蓝气泡），他人靠左。
// 功能开关：enableAttach（附件上传，历史工单用）/ enableAI（@U老师 讨论，系统任务用）。
// 微信化交互：消息引用（长按→引用；气泡内引用块可点击定位原消息）、长按操作菜单（引用/复制/删除）、气泡样式优化。
import { useState, useRef, useEffect, useMemo, useCallback, Fragment } from 'react';
import { Button, Toast, Popover } from 'tdesign-mobile-react';
import { FilePenLine, Paperclip, Send, Smile } from 'lucide-react';
import { Link } from 'react-router-dom';
import './ReleaseCard.css';
import MarkdownRenderer, { ClipboardRefContext } from '@/shared/components/MarkdownRenderer';
import AttachmentViewer, { type AttachmentViewItem } from '@/shared/components/AttachmentViewer';
import AvatarImg from '@/shared/components/AvatarImg';
import EmojiPicker from '@/shared/components/EmojiPicker';
import { replaceWechatEmoji, parseStandaloneEmoji } from '@/shared/emoji/wechat';

import { useAuthStore } from '@/stores/auth';
import API_CONFIG, { ENV_PREFIX } from '@/config/api';
import { createRequest } from '@/api/client';
import { avatarUrl } from '@/api/profile';
import { PERM_DISPATCH_DEV } from '@/shared/constants/dispatchDev';
import { parseUtcDate } from '@/shared/utils/url';
import { formatChatDividerTime, shouldShowTimeDivider } from '@/shared/utils/chatTimeDivider';
import { dedupeFileNames } from '@/shared/utils/uniqueFileNames';
import { TEXT_INPUT_LIMIT, spillOverLimit, makeSpillFile, insertSpillName, appendAttachmentNames, readClipboardText, clipboardLabel } from '@/shared/utils/textOverflowAttachment';
import { attachmentPreviewKind, commentFileProxyUrl } from '@/shared/utils/attachmentPreview';
import { useTaskCommentsWS, type OnlineMember } from '@/shared/hooks/useTaskCommentsWS';
import { ReadReporter } from '@/shared/utils/readReceipt';
import { fetchCommentReadList, reportCommentRead } from '@/api/taskRead';
import type { AiProgressTodo } from '@/api/ws';

export interface DiscussionComment {
  id: string | number;
  content: string;
  created_by_name?: string;
  created_by?: string;
  /** 评论作者头像资源 id（后端评论序列化下发；离线作者也有，避免气泡头像回退成文字缺省） */
  created_by_avatar_resource_id?: number | null;
  created_at: string;
  /** 附件列表：object_path 字符串 或 {path,filename,size} 字典（后端 task_comments.attachments JSON 列两种格式并存） */
  attachments?: Array<string | { path?: string; filename?: string; size?: number }>;
  /** 引用的评论ID（消息引用/回复） */
  reply_to?: string | number;
  /** 被引用评论的简要信息（后端拼装，用于气泡内引用块渲染） */
  quoted?: { id: string | number; content: string; created_by_name?: string };
}

const IMAGE_EXT = /\.(png|jpe?g|gif|webp|bmp)$/i;

/** 执行过程按工单缓存在 sessionStorage：切到别的页再回来仍能看到上次 todo。 */
const aiProgressKey = (taskId: string | number) => `ors:ai-progress:${String(taskId)}`;
type AiProgressSnap = { runId?: string; todos: AiProgressTodo[]; phase: 'running' | 'done' };

function readAiProgress(taskId?: string | number): AiProgressSnap | null {
  if (taskId == null || taskId === '') return null;
  try {
    const raw = sessionStorage.getItem(aiProgressKey(taskId));
    if (!raw) return null;
    const p = JSON.parse(raw);
    if (!p || !Array.isArray(p.todos) || p.todos.length === 0) return null;
    return {
      runId: typeof p.runId === 'string' ? p.runId : undefined,
      todos: p.todos,
      phase: p.phase === 'running' ? 'running' : 'done',
    };
  } catch {
    return null;
  }
}

function writeAiProgress(taskId: string | number | undefined, snap: AiProgressSnap) {
  if (taskId == null || taskId === '') return;
  if (!snap.todos.length) return;
  try {
    sessionStorage.setItem(aiProgressKey(taskId), JSON.stringify(snap));
  } catch { /* 隐私模式等写入失败忽略 */ }
}

function clearAiProgress(taskId: string | number | undefined) {
  if (taskId == null || taskId === '') return;
  try {
    sessionStorage.removeItem(aiProgressKey(taskId));
  } catch { /* ignore */ }
}

function isTeacherComment(c?: { created_by?: string; created_by_name?: string } | null): boolean {
  if (!c) return false;
  return c.created_by === 'U老师' || c.created_by_name === 'U老师';
}

function isProgressRunning(t: AiProgressTodo): boolean {
  if (t.phase === 'running' || t.status === 'in_progress') return true;
  return (t.children || []).some(isProgressRunning);
}

function countTodoNodes(todos?: AiProgressTodo[] | null): number {
  let n = 0;
  const walk = (arr?: AiProgressTodo[]) => {
    for (const t of arr || []) {
      n += 1;
      walk(t.children);
    }
  };
  walk(todos || []);
  return n;
}

/** 收尾包有时只有顶层能力、丢掉建索引/R1 子步骤。过程中较完整的那棵树优先留下。 */
function richerTodos(a?: AiProgressTodo[] | null, b?: AiProgressTodo[] | null): AiProgressTodo[] {
  const left = a || [];
  const right = b || [];
  return countTodoNodes(left) >= countTodoNodes(right) ? left : right;
}

const CAP_LABELS: Record<string, string> = {
  attachment_parse: '读取附件',
  log_analyze: '日志分析',
  image_analyze: '图片分析',
  retrieve_history: '检索历史相似工单',
  retrieve_troubleshooting: '检索排查树',
  retrieve_kb: '检索知识库',
  code_search: '代码检索',
  ticket_ref: '引用工单',
  memory_store: '写入记忆',
  memory_recall: '读取记忆',
  planning: '规划排查步骤',
  ssh_export_logs: '拉取 USP 日志',
};

function ProgressTodoItem({ t }: { t: AiProgressTodo }) {
  const desc = t.description || (t.capability ? CAP_LABELS[t.capability] : '') || t.capability || '分析';
  const done = t.phase === 'done' || t.status === 'completed';
  const running = !done && (t.phase === 'running' || t.status === 'in_progress');
  const pending = !done && !running;
  const children = Array.isArray(t.children) ? t.children : [];
  const stateLabel = done ? '已完成' : running ? '进行中' : '待做';
  return (
    <li
      className={`detail-chat-ai-progress__item ${running ? 'is-running' : ''} ${done ? 'is-done' : ''} ${pending ? 'is-pending' : ''}`}
      data-state={done ? 'done' : running ? 'running' : 'pending'}
    >
      <div className="detail-chat-ai-progress__row">
        <span className="detail-chat-ai-progress__icon" aria-hidden="true">
          {done ? (
            <svg viewBox="0 0 16 16" className="detail-chat-ai-progress__ic done-icon">
              <circle cx="8" cy="8" r="7" />
              <path d="M4.9 8.3l1.9 1.9 4.2-4.2" fill="none" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          ) : running ? (
            <svg viewBox="0 0 16 16" className="detail-chat-ai-progress__ic running-icon">
              <circle cx="8" cy="8" r="6.2" fill="none" />
              <path d="M8 1.8a6.2 6.2 0 0 1 6.2 6.2" fill="none" strokeLinecap="round" />
            </svg>
          ) : (
            <svg viewBox="0 0 16 16" className="detail-chat-ai-progress__ic pending-icon">
              <circle cx="8" cy="8" r="5.5" fill="none" />
            </svg>
          )}
        </span>
        <span className="detail-chat-ai-progress__text" aria-label={`${stateLabel}：${desc}`}>{desc}</span>
      </div>
      {children.length > 0 && (
        <ul className="detail-chat-ai-progress__children">
          {children.map((c, j) => (
            <ProgressTodoItem key={`${c.id ?? j}-${j}`} t={c} />
          ))}
        </ul>
      )}
    </li>
  );
}

/** 解析评论附件（字符串 object_path 或字典），提取 object_path/filename/isImage */
const parseAttachment = (a: string | { path?: string; filename?: string; size?: number }) => {
  const objectPath = typeof a === 'string' ? a : (a.path || '');
  const filename = typeof a === 'string'
    ? (a.split('/').pop() || a)
    : (a.filename || objectPath.split('/').pop() || '文件');
  return { objectPath, filename, isImage: IMAGE_EXT.test(filename) };
};

/** 去除 HTML 标签，得到引用块/复制用的纯文本摘要 */
const stripHtml = (html: string): string => {
  if (!html) return '';
  const tmp = document.createElement('div');
  tmp.innerHTML = html;
  return (tmp.textContent || tmp.innerText || '').replace(/\s+/g, ' ').trim();
};

/** 评论时间格式化（姓名旁，非本人消息）：X月X日 HH:MM:SS */
const formatCommentTime = (dateString: string): string => {
  const date = parseUtcDate(dateString);
  if (!date) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
};

/** 已读名单的阅读时间格式化：统一展示具体时间（当天 HH:MM:SS，跨天 X月X日 HH:MM:SS），不做相对时间 */
const formatReadTime = (dateString?: string | null): string => {
  if (!dateString) return '';
  const date = parseUtcDate(dateString);
  if (!date) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  const now = new Date();
  const isSameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  const hms = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  if (isSameDay) return hms;
  return `${date.getMonth() + 1}月${date.getDate()}日 ${hms}`;
};

export interface ProjectMember {
  id: string;
  username: string;
  name?: string | null;
  role_name?: string | null;
}

interface DiscussionPanelProps {
  /** 评论列表（两端共用 /api/tasks/{id}/comments 数据） */
  comments: DiscussionComment[];
  /** 发送：父级处理 POST 评论 / @U老师 路由 / 附件上传；返回 true=成功，false=失败。
   *  输入框在点击发送后立刻清空（不等 AI 流式结束）；失败时组件会还原原文。
   *  options.replyTo 为引用评论ID；options.uspEnvId 为讨论区选中的可达 USP 环境。 */
  onSend: (text: string, files: File[], options?: { replyTo?: string | number; uspEnvId?: number }) => Promise<boolean>;
  /** 发送中（禁用输入与按钮、按钮文案变“发送中”） */
  sending?: boolean;
  /** 整体禁用（如工单号缺失） */
  disabled?: boolean;
  placeholder?: string;
  /** 附件上传（历史工单） */
  enableAttach?: boolean;
  /** @U老师 讨论（系统任务）：点击在输入框前缀 @U老师 */
  enableAI?: boolean;
  /** 消息区点击（系统任务：点诊断报告链接打开弹窗） */
  onMessagesClick?: (e: React.MouseEvent<HTMLDivElement>) => void;
  /** 标题右侧额外内容（如”帮我分析”按钮，仅系统任务用） */
  headerRight?: React.ReactNode;
  /** 标题，默认”讨论（N）” */
  title?: string;
  className?: string;
  /** @提及用户列表（系统任务：项目成员，用于 @ 弹窗选择） */
  mentionUsers?: ProjectMember[];
  /** @提及全部用户候选（项目成员 + 项目外在职用户）。登录者输入 @过滤字（如 @刘 / @liu）时用其扩展到项目外的人 */
  mentionAllUsers?: ProjectMember[];
  /** 删除评论（按创建人鉴权由后端把关）；不传则不显示删除菜单项 */
  onDeleteComment?: (id: string | number) => Promise<void> | void;
  /** 订阅用 taskId（传入即启用 WS 实时评论 / 在线状态 / 输入中 / 已读回执） */
  taskId?: string | number;
  /** 工单状态变更（WS task.updated 推送）：父级据此更新工单字段，替代派单轮询 */
  onTaskUpdated?: (patch: { status?: string; assigned_to?: string | null; assigned_to_name?: string | null; updated_at?: string | null }) => void;
  /** 乐观 U老师 执行过程区：为 true 时立即显示占位 todo（无需等 WS running），
   *  收到真实 ai.progress 后用真实数据覆盖。用于 [帮我分析] 这类点击即触发、
   *  但 WS 首条 running 可能稍晚到达的场景，避免过程区“晚出现 / 闪一下”。 */
  optimisticAi?: boolean;
  /** 分析进行中允许停止当前轮：过程区显示「停止」，点了由父级 abort 在途 discuss/diagnose；队列保留 */
  onAbortAi?: () => void;
  /** 父级每次真正新开一轮 U老师 分析时递增，用来清空上一轮过程区 */
  aiEpoch?: number;
  /** 已排队、等本轮结束后再跑的 @U老师 原文（不上评论墙，只在过程区展示） */
  aiQueueItems?: string[];
  /** 把过程区里第 index 条排队提升为「插入本轮」 */
  onInsertQueueItem?: (index: number) => Promise<boolean>;
  /** 取消排队：这条不发了 */
  onRemoveQueueItem?: (index: number) => void;
  /** @U老师 流式正文草稿（边生成边展示；评论落库后由父级清空） */
  aiStreamReply?: string;
  /** 进场自动定位：目标评论 id（列表卡片点引用/参与人头像跳进来时传，滚动 + is-flash 高亮） */
  focusCommentId?: string | number | null;
  /** 进场无 commentId 时，按作者 username 定位到该作者在该工单的**最近一条**评论（参与人头像跳转用） */
  focusAuthor?: string | null;
}

export default function DiscussionPanel({
  comments,
  onSend,
  sending = false,
  disabled = false,
  placeholder,
  enableAttach = false,
  enableAI = false,
  onMessagesClick,
  headerRight,
  title,
  className = '',
  mentionUsers,
  mentionAllUsers,
  onDeleteComment,
  taskId,
  onTaskUpdated,
  optimisticAi = false,
  onAbortAi,
  aiEpoch = 0,
  aiQueueItems = [],
  onInsertQueueItem,
  onRemoveQueueItem,
  aiStreamReply = '',
  focusCommentId = null,
  focusAuthor = null,
}: DiscussionPanelProps) {
  const { username, name, avatarResourceId, hasPermission, uspProductAccess } = useAuthStore();
  const canUseUspEnv = hasPermission(PERM_DISPATCH_DEV);
  // 长按操作菜单的浮层由 TDesign Mobile <Popover> 承载（自带箭头/动画/外点关闭）；
  // 通过「透明、pointer-events:none 的代理锚点」定位到被长按气泡的 rect，避免覆盖气泡交互。
  // ── U老师 执行过程（Claude Code 式动态展示）──
  // 本页回复上屏后收起；仅「进行中」快照在刷新/重进时灌回，已完成的不再自动展开。
  const cachedSnap = readAiProgress(taskId);
  const [aiRunId, setAiRunId] = useState<string | undefined>(() =>
    cachedSnap?.phase === 'running' ? cachedSnap.runId : undefined,
  );
  const [aiTodos, setAiTodos] = useState<AiProgressTodo[]>(() =>
    cachedSnap?.phase === 'running' ? (cachedSnap.todos || []) : [],
  );
  const [aiPhase, setAiPhase] = useState<'running' | 'done'>(() =>
    cachedSnap?.phase === 'running' ? 'running' : 'done',
  );  const aiActive = sending || optimisticAi;
  const aiActiveRef = useRef<boolean>(aiActive);
  aiActiveRef.current = aiActive;
  const [uspEnvOptions, setUspEnvOptions] = useState<Array<{ id: number; name: string }>>([]);
  const [uspEnvId, setUspEnvId] = useState<number | ''>('');
  const aiPhaseRef = useRef(aiPhase);
  aiPhaseRef.current = aiPhase;
  const aiRunIdRef = useRef(aiRunId);
  aiRunIdRef.current = aiRunId;
  const aiTodosRef = useRef(aiTodos);
  aiTodosRef.current = aiTodos;
  // 本轮开始时评论区最后一条 id：用来判断「新的 U老师回复」而不是历史回复。
  const runAnchorCommentIdRef = useRef<string | number | null>(null);
  const prevAiActiveRef = useRef<boolean>(aiActive);
  const abortedRunIdsRef = useRef<Set<string>>(new Set());
  const bestTodosRef = useRef<AiProgressTodo[]>(
    cachedSnap?.phase === 'running' ? (cachedSnap.todos || []) : [],
  );

  const persistProgress = useCallback((phase: 'running' | 'done', todos = aiTodosRef.current, runId = aiRunIdRef.current) => {
    const best = richerTodos(todos, bestTodosRef.current);
    if (phase === 'done') {
      // 完成后清掉快照：刷新不应再把已关过程区顶回来
      clearAiProgress(taskId);
      bestTodosRef.current = [];
      return;
    }
    if (!best.length) return;
    bestTodosRef.current = best;
    writeAiProgress(taskId, { runId, todos: best, phase: 'running' });
  }, [taskId]);

  const dismissAiProcess = useCallback(() => {
    clearAiProgress(taskId);
    bestTodosRef.current = [];
    aiTodosRef.current = [];
    setAiRunId(undefined);
    setAiTodos([]);
    setAiPhase('done');
  }, [taskId]);

  const abortShownRun = useCallback(() => {
    const rid = aiRunIdRef.current;
    if (rid) abortedRunIdsRef.current.add(rid);
    dismissAiProcess();
  }, [dismissAiProcess]);

  const applyAiProgress = useCallback((ev: { run_id?: string; phase: 'running' | 'done'; todos: AiProgressTodo[] }) => {
    const runId = ev.run_id || aiRunIdRef.current;
    const incoming = ev.todos || [];
    if (runId && runId !== aiRunIdRef.current) {
      bestTodosRef.current = [];
    }
    if (ev.phase === 'done') {
      persistProgress('done', incoming.length ? incoming : aiTodosRef.current, runId);
      setAiRunId(undefined);
      setAiTodos([]);
      setAiPhase('done');
      return;
    }
    if (runId) setAiRunId(runId);
    setAiPhase('running');
    setAiTodos(incoming);
    persistProgress('running', incoming, runId);
  }, [persistProgress]);

  const handleWsAiProgress = useCallback((ev: { run_id?: string; phase: 'running' | 'done'; todos: AiProgressTodo[] }) => {
    if (ev.run_id && abortedRunIdsRef.current.has(ev.run_id)) return;
    if (aiActiveRef.current) {
      applyAiProgress(ev);
      return;
    }
    // 本页开过这一轮（有 runAnchor）：回复上屏后过程区已收起，迟到的进度包只收尾清快照，不要再展开。
    const startedHere = runAnchorCommentIdRef.current != null;
    if (ev.phase === 'done') {
      persistProgress('done', ev.todos?.length ? ev.todos : aiTodosRef.current, ev.run_id || aiRunIdRef.current);
      if (!startedHere && aiTodosRef.current.length > 0) {
        // 非本页发起、但过程区还开着：收起，勿灌回已完成步骤
        setAiRunId(undefined);
        setAiTodos([]);
        setAiPhase('done');
      }
      return;
    }
    if (startedHere || aiPhaseRef.current === 'done') return;
    applyAiProgress(ev);
  }, [applyAiProgress, persistProgress, taskId]);

  useEffect(() => {
    const snap = readAiProgress(taskId);
    if (!snap || snap.phase !== 'running') {
      // 已完成或无快照：不展开过程区（刷新后也不要把关上的 todo 再顶上来）
      clearAiProgress(taskId);
      setAiRunId(undefined);
      setAiTodos([]);
      setAiPhase('done');
      bestTodosRef.current = [];
      return;
    }
    // 仅灌回「进行中」的排查（刷新时仍在跑）
    setAiRunId(snap.runId);
    setAiTodos(snap.todos);
    setAiPhase('running');
    bestTodosRef.current = richerTodos(snap.todos, bestTodosRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId]);

  useEffect(() => {
    if (!aiEpoch) return;
    abortShownRun();
  }, [aiEpoch, abortShownRun]);

  // ── WS 实时订阅：合并基线评论与增量事件，含在线/输入中/已读 + U老师 进度 ──
  const {
    displayComments,
    online,
    typingUser,
    readMap,
    sendTyping,
    sendRead,
    isWsOpen,
    readySeq,
    mergeReadRecords,
    readRecords,
    deletedIds,
  } = useTaskCommentsWS(taskId, comments, { currentUser: username, onTaskUpdated, onAiProgress: handleWsAiProgress });

  // 有 todo / 流式草稿就显示；本页回复上屏或整场 done 后会清空 aiTodos 收起；仅进行中刷新会灌回。
  const showAiProcess =
    aiTodos.length > 0 ||
    optimisticAi ||
    !!aiStreamReply ||
    (sending && aiRunId !== undefined);

  // 乐观占位 todo：仅当 optimisticAi 且尚无真实 todo 时启用（planning+进行中）
  // 文案用通用“分析/规划”，[帮我分析] 与 @U老师 讨论共用。
  const optimisticTodo: AiProgressTodo[] = optimisticAi && aiTodos.length === 0
    ? [{ id: 0, description: 'U老师 正在分析并规划排查步骤', status: 'in_progress', capability: 'planning', phase: 'running' as const }]
    : [];
  // 渲染用 todo：真实优先；否则用乐观占位（保证过程区“立刻出现”占位项）
  const displayTodos = aiTodos.length > 0 ? aiTodos : optimisticTodo;

  // 逐项状态：任一 todo 仍是进行中（phase=running / status=in_progress），就视为整场仍在执行。
  // 头部「正在排查 / 已完成」据此判断而非只看事件封套 phase，杜绝「已完成却还有项在转圈」的矛盾。
  const anyTodoRunning = displayTodos.some(isProgressRunning);
  const waitingReply = displayTodos.length > 0 && !anyTodoRunning && aiPhase === 'running';
  const allTodosDone = displayTodos.length > 0 && !anyTodoRunning && aiPhase === 'done';

  // 新一轮开始：记下当时最后一条评论，用来识别「本轮新回复」。
  // 回复上屏或 POST 结束后立刻收起过程区，不用等到再发下一条。
  useEffect(() => {
    const wasActive = prevAiActiveRef.current;
    if (aiActive && !wasActive) {
      const last = displayComments[displayComments.length - 1];
      runAnchorCommentIdRef.current = last?.id ?? null;
    }
    prevAiActiveRef.current = aiActive;
    // 本页这一轮刚跑完：回复已返回，过程区立刻收（快照仍在，下次进工单能灌回）。
    if (wasActive && !aiActive) {
      dismissAiProcess();
    }
  }, [aiActive, dismissAiProcess, displayComments]);

  // 本页亲眼开过一轮、且评论区已经出现本轮 U老师 回复 → 过程区可以收。
  // 退出再进来灌回的历史 todo 没有 runAnchor，不要清掉。
  useEffect(() => {
    if (runAnchorCommentIdRef.current == null && !aiActive) return;
    if (aiTodos.length === 0 && aiPhase !== 'running') return;
    const last = displayComments[displayComments.length - 1];
    if (!isTeacherComment(last)) return;
    const anchor = runAnchorCommentIdRef.current;
    if (anchor != null && String(last.id) === String(anchor)) return;
    dismissAiProcess();
  }, [displayComments, aiTodos.length, aiPhase, dismissAiProcess, aiActive]);

  // username → 展示名 映射（用于在线头像 / 输入中提示）
  const nameMap = useMemo(() => {
    const m: Record<string, string> = {};
    for (const c of displayComments) {
      if (c.created_by) m[c.created_by] = c.created_by_name || c.created_by;
    }
    // 补充在线成员的名字
    for (const o of online) {
      if (o.username && !m[o.username]) m[o.username] = o.name || o.username;
    }
    return m;
  }, [displayComments, online]);
  const initialOf = (u?: string) => (u ? (nameMap[u] || u).slice(0, 1).toUpperCase() : '?');
  const typingName = typingUser ? (nameMap[typingUser] || typingUser) : '';

  // username → 头像资源 id 映射：在线成员携带 avatar_resource_id；自己用 authStore 的 avatarResourceId
  const avatarMap = useMemo(() => {
    const m: Record<string, number | null> = {};
    for (const o of online) {
      if (o.username) m[o.username] = o.avatar_resource_id ?? null;
    }
    if (username) m[username] = avatarResourceId;
    return m;
  }, [online, username, avatarResourceId]);
  const avatarSrcOf = (u?: string): string => {
    if (!u) return '';
    const rid = avatarMap[u];
    return rid ? avatarUrl(rid) : '';
  };

  // ── 已读名单：某条评论的读者列表（对所有人可见，读者排除作者自己）──
  // 统一返回结构 { username, name, avatar_resource_id, read_at }，供气泡头像堆叠与名单弹层复用，
  // 保证「气泡显示的人数/头像」与「弹层列表」口径一致，避免名单空时气泡孤立显示 +N 而弹层为空。
  const getReadersForComment = useCallback(
    (cid: string | number): Array<{ username: string; name?: string | null; avatar_resource_id?: number | null; read_at?: string | null }> => {
      const createdBy = displayComments.find((x) => x.id === cid)?.created_by;
      // 精确名单（后端 readRecords，按 read_at 倒序），排除作者自己。
      // 不再用游标 readMap 反推兜底：游标语义是「读到哪一条」而非「读了这条」，
      // 反推会把「读过末尾的人」虚算成每条历史消息的读者，名单虚高且口径错误；
      // 名单为空就如实显示暂无已读。
      return (readRecords[String(cid)] || [])
        .filter((r) => r.username !== createdBy)
        .slice()
        .sort((a, b) => {
          const ta = a.read_at ? (parseUtcDate(a.read_at)?.getTime() ?? 0) : 0;
          const tb = b.read_at ? (parseUtcDate(b.read_at)?.getTime() ?? 0) : 0;
          return tb - ta;
        });
    },
    [displayComments, readRecords],
  );

  // 打开已读名单弹层：除本地增量外，再按需向服务端拉一次最新名单。
  // welcome 全量快照在大工单会被截断（后端 READ_RECORDS_SNAPSHOT_LIMIT），
  // 且断线期间别人产生的已读收不到广播 —— 弹层打开时强制拉一次，保证看到最新名单。
  const openReadList = useCallback((cid: string | number, anchor: DOMRect) => {
    setReadListCommentId(cid);
    setReadListAnchor(anchor);
    if (taskId === undefined) return;
    void fetchCommentReadList(taskId, cid).then((list) => {
      mergeReadRecords(cid, list);
    });
  }, [taskId, mergeReadRecords]);

  const [commentText, setCommentText] = useState('');
  /** 表情选择器显隐：点表情按钮切换，点面板外部 / 发送后收起 */
  const [showEmoji, setShowEmoji] = useState(false);
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const pendingFilesRef = useRef(pendingFiles);
  pendingFilesRef.current = pendingFiles;
  const [spillHintKey, setSpillHintKey] = useState(0);
  const spillHintTimer = useRef<number | null>(null);
  const notifySpill = useCallback(() => {
    setSpillHintKey((k) => k + 1);
    if (spillHintTimer.current) window.clearTimeout(spillHintTimer.current);
    spillHintTimer.current = window.setTimeout(() => {
      setSpillHintKey(0);
      spillHintTimer.current = null;
    }, 3200);
  }, []);
  useEffect(() => () => {
    if (spillHintTimer.current) window.clearTimeout(spillHintTimer.current);
  }, []);
  const [viewer, setViewer] = useState<AttachmentViewItem | null>(null);
  // 待发送图片的预览 objectURL（与 pendingFiles 一一对应，非图片为空串），
  // 让用户一眼区分多张同名图片（如剪贴板默认 image.png）；依赖变化时自动 revoke 旧 URL。
  const previewUrls = useMemo(
    () => pendingFiles.map((f) => (f.type.startsWith('image/') ? URL.createObjectURL(f) : '')),
    [pendingFiles],
  );
  useEffect(() => {
    const urls = previewUrls.filter(Boolean);
    if (urls.length) return () => urls.forEach((u) => URL.revokeObjectURL(u));
  }, [previewUrls]);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const chatMessagesRef = useRef<HTMLDivElement>(null);
  // 消息内容容器：用 ResizeObserver 监听其高度变化（图片加载/Markdown 渲染/消息追加撑高），
  // 用户处于贴底态时自动跟随滚到底，避免进入后停在顶部或最新消息被截断在边框。
  const chatContentRef = useRef<HTMLDivElement>(null);

  // @mention state
  const [showMentions, setShowMentions] = useState(false);
  const [mentionFilter, setMentionFilter] = useState('');
  const [mentionIndex, setMentionIndex] = useState(0);

  // @# 工单引用 state（Q2d-①：@# 弹相似工单列表选；@#44123 直接写编号不弹）
  const [showTicketRef, setShowTicketRef] = useState(false);
  const [ticketRefList, setTicketRefList] = useState<Array<{ task_id: number; title: string; status?: string; project_name?: string }>>([]);
  const [ticketRefIndex, setTicketRefIndex] = useState(0);
  const [ticketRefLoading, setTicketRefLoading] = useState(false);

  // 引用（消息引用）state：当前正在引用的评论
  const [quoted, setQuoted] = useState<DiscussionComment | null>(null);
  // 长按操作菜单：{ 评论, 气泡定位矩形 }
  const [menu, setMenu] = useState<{ comment: DiscussionComment; rect: DOMRect } | null>(null);
  // 已读名单弹层：正在查看哪条评论的已读名单（飞书式）
  const [readListCommentId, setReadListCommentId] = useState<string | number | null>(null);
  const [readListAnchor, setReadListAnchor] = useState<DOMRect | null>(null);
  const longPressTimer = useRef<number | null>(null);
  // 长按后抑制紧随的 click（避免误触容器诊断链接等）
  const suppressClickRef = useRef(false);

  const typingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 最新值 ref：供 ReadReporter 的 send 回调用（闭包要拿到最新的 sendRead/taskId）
  const sendReadRef = useRef(sendRead);
  sendReadRef.current = sendRead;
  const taskIdRef = useRef(taskId);
  taskIdRef.current = taskId;
  const isWsOpenRef = useRef(isWsOpen);
  isWsOpenRef.current = isWsOpen;

  // ── 滚动管理（微信式）：仅在贴底时自动滚动；非贴底时累计新消息数并提示 ──
  const isAtBottomRef = useRef(true);
  // 用户主动发消息后进入「强制贴底」模式：新消息无条件滚到底，直到用户手动上翻历史才退出
  const forceScrollRef = useRef(false);
  // 当前讨论区会话标识（taskId）；变化时重置贴底状态，使进入/切换讨论区默认滚到底部最新
  const sessionIdRef = useRef<string | number | undefined>(undefined);
  // 标记是否为用户主动滚动（滚轮/触摸），用于在此类滚动时让输入框失焦（收起软键盘）
  const userScrollRef = useRef(false);
  const [newCount, setNewCount] = useState(0);
  const checkAtBottom = useCallback(() => {
    const el = chatMessagesRef.current;
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  }, []);
  // 最新评论 id（每次变化时更新，供贴底补报使用）
  const lastMsgIdRef = useRef<string | number | null>(null);

  // ── 已读上报器（飞书式：视口停留判定 + 未送达自动重试）──
  // 旧实现在「进入页面那一帧」就把全部评论上报，此时 WS 仍在 CONNECTING，
  // 帧被静默丢弃，而 id 已被标记为「已上报」→ 历史消息永久漏报；
  // 同时「贴底即全量已读」会把刚打开页面、一条都没看的历史消息误标为已读。
  // 现改为：IntersectionObserver 判定气泡真的进入视口并停留够久才算已读，
  // 只有确认送达才计入 confirmed，失败留在 pending 等连接就绪后补发。
  const readReporterRef = useRef<ReadReporter | null>(null);
  useEffect(() => {
    const reporter = new ReadReporter({
      send: (ids, lastId) => {
        // WS 已连接 → 走 WS（实时、低开销）
        if (isWsOpenRef.current() && sendReadRef.current(lastId ?? 0, ids)) return true;
        // WS 未连接（尚未建连 / 重连中）→ 立刻走 REST 兜底，不再等、不再丢
        const tid = taskIdRef.current;
        if (tid === undefined) return false;
        void reportCommentRead(tid, ids, lastId).then((ok) => {
          if (ok) reporter.confirm(ids);
        });
        return false;
      },
    });
    readReporterRef.current = reporter;
    return () => {
      reporter.destroy();
      if (readReporterRef.current === reporter) readReporterRef.current = null;
    };
  }, [taskId]);

  // 视口可见 → 已读：气泡进入滚动容器视口并停留满 dwellMs 才计入。
  // 这是「划过即已读」的正确语义，替代旧的「贴底即全部已读」。
  useEffect(() => {
    const root = chatMessagesRef.current;
    const reporter = readReporterRef.current;
    if (!root || !reporter) return;
    // 降级：不支持 IntersectionObserver 的环境（老 WebView）退回「贴底即全部已读」，
    // 宁可误报也不能完全不上报（与改造前行为一致）。
    if (typeof IntersectionObserver === 'undefined') {
      reporter.markRead(
        displayComments.map((c) => Number(c.id)).filter((n) => Number.isFinite(n) && n > 0),
      );
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = Number((entry.target as HTMLElement).dataset.commentId);
          if (!Number.isFinite(id) || id <= 0) continue;
          if (entry.isIntersecting) reporter.enterViewport(id);
          else reporter.leaveViewport(id);
        }
      },
      { root, threshold: 0.6 },
    );
    root.querySelectorAll<HTMLElement>('[data-comment-id]').forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, [displayComments, taskId]);

  // WS 就绪 / 断线重连成功（readySeq 自增）→ 补发此前未送达的已读。
  // 旧实现重连后不补报，断线窗口内读到的消息永久漏报。
  useEffect(() => {
    if (readySeq <= 0) return;
    readReporterRef.current?.flush();
  }, [readySeq]);

  const scrollToBottom = useCallback(() => {
    const el = chatMessagesRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    setNewCount(0);
  }, []);
  const handleScroll = useCallback(() => {
    // 已读名单弹层以点击瞬间的视口坐标（fixed）定位，不会跟随消息气泡滚动，
    // 滚动后位置错乱，故只要有滚动就收起弹层。
    if (readListCommentId !== null) {
      setReadListCommentId(null);
      setReadListAnchor(null);
    }
    isAtBottomRef.current = checkAtBottom();
    if (isAtBottomRef.current) {
      // 已读上报不再依赖滚动事件：由气泡的 IntersectionObserver 视口判定驱动，
      // 划过但没到底 / 到底但没滚动 两种情况都能覆盖。
      setNewCount(0);
    } else {
      // 用户主动离开底部（翻看历史）→ 退出「发消息后强制贴底」模式，
      // 回到微信式「新消息累计提示」，避免一直打断阅读历史。
      forceScrollRef.current = false;
    }
    // 用户主动在消息区滚动（滚轮/触摸）→ 输入框失焦收起软键盘，避免遮挡历史浏览；
    // 程序滚动（发消息/聚焦触发的强制滚底）不触发，避免聚焦后被立刻失焦
    if (userScrollRef.current) {
      userScrollRef.current = false;
      inputRef.current?.blur();
    }
  }, [checkAtBottom, readListCommentId]);

  // 新消息到达：贴底 / 发消息后强制贴底 / 初次进入 / 进入新讨论区 则跟随滚动；
  // 否则累计提示数（不强制打断阅读历史）。
  // 已读上报不由本分支负责：滚到底后气泡进入视口，由 IntersectionObserver 触发。
  useEffect(() => {
    // 进入 / 切换讨论区（taskId 变化）→ 重置贴底状态，使下次首条评论触发 isPrevInit 强制滚到底
    if (taskId !== sessionIdRef.current) {
      sessionIdRef.current = taskId;
      lastMsgIdRef.current = null;
      isAtBottomRef.current = true;
      forceScrollRef.current = true;
    }
    if (!displayComments.length) return;
    const last = displayComments[displayComments.length - 1];
    const lid = last.id;
    if (lid !== lastMsgIdRef.current) {
      const isPrevInit = lastMsgIdRef.current === null;
      lastMsgIdRef.current = lid;
      if (isPrevInit || isAtBottomRef.current || forceScrollRef.current) {
        scrollToBottom();
      } else {
        setNewCount((n) => n + 1);
      }
    }
  }, [displayComments, scrollToBottom, taskId]);

  // 内容高度变化跟随（图片加载/Markdown 渲染/消息追加撑高）：贴底态自动滚到底，
  // 解决进入后停在顶部、最新消息被截断在边框等问题。仅监听内容容器尺寸，不干扰用户主动滚动。
  useEffect(() => {
    const content = chatContentRef.current;
    const el = chatMessagesRef.current;
    if (!content || !el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      if (isAtBottomRef.current) el.scrollTop = el.scrollHeight;
    });
    ro.observe(content);
    return () => ro.disconnect();
  }, []);

  // 卸载时清理残留定时器，避免组件销毁后定时器仍触发回调
  useEffect(() => {
    return () => {
      if (longPressTimer.current) clearTimeout(longPressTimer.current);
      if (typingTimer.current) clearTimeout(typingTimer.current);
    };
  }, []);

  // commentText 变化时自适应高度（覆盖 @U老师 按钮 / mention 选择等程序化修改）
  useEffect(() => {
    const el = inputRef.current;
    if (el) {
      el.style.height = 'auto';
      el.style.height = Math.min(el.scrollHeight, 160) + 'px';
    }
  }, [commentText]);

  const handleSelectFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    if (files.length) {
      // 与已有待发送文件合并后去重重命名，预览区与上传均用唯一文件名
      setPendingFiles((prev) => dedupeFileNames([...prev, ...files]));
    }
    e.target.value = '';
  };
  const removeFile = (idx: number) => setPendingFiles((prev) => prev.filter((_, i) => i !== idx));

  // @U老师：在输入框前缀 @U老师（父级 onSend 依此前缀路由到 U老师 讨论）
  const handleAIClick = () => {
    if (!commentText.startsWith('@U老师 ')) setCommentText('@U老师 ' + commentText);
  };

  // 讨论区可选可达 USP 环境：试验期仅开发者模式权限可见
  useEffect(() => {
    if (!enableAI || !canUseUspEnv) {
      setUspEnvOptions([]);
      setUspEnvId('');
      return;
    }
    let cancelled = false;
    const req = createRequest(`${ENV_PREFIX}/api`, 'UspEnv');
    (async () => {
      try {
        const raw = await req('/usp-envs/options', { skipCache: true });
        const data = (raw && typeof raw === 'object' && 'data' in raw)
          ? (raw as { data: Array<{ id: number; name: string }> }).data
          : raw;
        if (cancelled) return;
        const list = Array.isArray(data)
          ? data.filter((x) => x && typeof x.id === 'number' && x.name).map((x) => ({ id: x.id, name: x.name }))
          : [];
        setUspEnvOptions(list);
      } catch {
        if (!cancelled) setUspEnvOptions([]);
      }
    })();
    return () => { cancelled = true; };
  }, [enableAI, canUseUspEnv]);

  // ── @mention: 过滤项目成员 ──
  // @候选池：无输入 → 项目成员（默认）；有输入（@刘）→ 项目成员 + 全部在职用户补全，可 @ 到项目外的人
  const mentionCandidates = useMemo(() => {
    const members = Array.isArray(mentionUsers) ? mentionUsers : [];
    if (!mentionFilter) return members;
    const all = Array.isArray(mentionAllUsers) ? mentionAllUsers : [];
    // 全部用户中补上项目成员里没有的（项目成员保持在最前）
    const memberSet = new Set(members.map((m) => m.username));
    return [...members, ...all.filter((u) => u.username && !memberSet.has(u.username))];
  }, [mentionUsers, mentionAllUsers, mentionFilter]);

  const filteredMentionUsers = useMemo(() => {
    if (mentionCandidates.length === 0) return [];
    if (!mentionFilter) return mentionCandidates;
    const kw = mentionFilter.toLowerCase();
    // 只匹配中文名 name，不匹配账号 username（避免拼音子串误命中）
    return mentionCandidates.filter((u) => (u.name || '').toLowerCase().includes(kw));
  }, [mentionCandidates, mentionFilter]);

  // 重置 mentionIndex 当过滤结果变化时
  useEffect(() => {
    setMentionIndex(0);
  }, [filteredMentionUsers]);

  // ── @mention: 检测 @ 触发 + 自动增高 ──
  const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const el = e.target;
    let val = el.value;
    const spilled = spillOverLimit(val, pendingFilesRef.current.map((f) => f.name));
    if (spilled.filename) {
      val = spilled.text;
      el.value = val;
      setPendingFiles((prev) => [...prev, makeSpillFile(spilled.content, spilled.filename!)]);
      notifySpill();
    }
    setCommentText(val);

    // 自动增高：先归零再用 scrollHeight 撑开
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 160) + 'px';

    const cursorPos = el.selectionStart ?? val.length;
    const textBeforeCursor = val.slice(0, cursorPos);

    // ── @# 工单引用触发（独立于人员 @，两种讨论区都可用）：光标前是 "@#..." ──
    // 只有"刚刚输入 @#（找相似）"或"@#数字（明确引用）"两种；后者不弹列表（@#44123 直接引用）。
    const atHashMatch = textBeforeCursor.match(/@#(\d*)$/);
    if (atHashMatch) {
      setShowMentions(false);
      if (atHashMatch[1]) {
        // 已带编号 → 明确引用，不弹列表
        setShowTicketRef(false);
      } else {
        // 只有 "@#" → 拉相似工单列表让用户选
        setShowTicketRef(true);
        void fetchSimilarTickets();
        // 初始化导航索引
        setTicketRefIndex(0);
      }
      return;
    }

    // ── 无任何触发符（既非 @# 也非 @）→ 收起两个面板 ──
    if (!/@#\d*$/.test(textBeforeCursor) && !/@[\w一-鿿]*$/.test(textBeforeCursor)) {
      setShowTicketRef(false);
    }

    // ── @mention: 无任何候选（项目成员 + 全部用户都为空）则跳过（@# 已在上方处理）──
    // 注：项目成员为空但提供了全部在职用户时仍继续，便于 @ 项目外的人
    if (!(mentionUsers && mentionUsers.length > 0) && !(mentionAllUsers && mentionAllUsers.length > 0)) {
      setShowMentions(false);
      return;
    }

    const atMatch = textBeforeCursor.match(/@([\w一-鿿]*)$/);
    if (atMatch) {
      setMentionFilter(atMatch[1]);
      setShowMentions(true);
    } else {
      setShowMentions(false);
    }

    // ── 输入中实时提示：有内容时通知房间，停输 3s 自动结束 ──
    if (val.trim()) {
      sendTyping(true);
      if (typingTimer.current) clearTimeout(typingTimer.current);
      typingTimer.current = setTimeout(() => sendTyping(false), 3000);
    } else {
      sendTyping(false);
    }
  };

  // ── @mention: 选中用户 → 替换 @filter 为 @名字  ──
  const handleMentionSelect = (user: ProjectMember) => {
    const cursorPos = inputRef.current?.selectionStart ?? commentText.length;
    const textBeforeCursor = commentText.slice(0, cursorPos);
    const textAfterCursor = commentText.slice(cursorPos);

    const displayName = user.name || user.username;
    const newBefore = textBeforeCursor.replace(/@([\w一-鿿]*)$/, `@${displayName} `);
    const newText = newBefore + textAfterCursor;

    setCommentText(newText);
    setShowMentions(false);

    setTimeout(() => {
      inputRef.current?.focus();
      const pos = newBefore.length;
      inputRef.current?.setSelectionRange(pos, pos);
    }, 0);
  };

  // ── 表情：在光标处插入 ──
  const insertAtCursor = (text: string) => {
    const cursorPos = inputRef.current?.selectionStart ?? commentText.length;
    const before = commentText.slice(0, cursorPos);
    const after = commentText.slice(cursorPos);
    setCommentText(before + text + after);
    setTimeout(() => {
      inputRef.current?.focus();
      const pos = cursorPos + text.length;
      inputRef.current?.setSelectionRange(pos, pos);
    }, 0);
  };

  // ── @# 工单引用: 拉取"相似已解决工单"列表（后端 /api/tasks/{taskId}/similar）──
  const fetchSimilarTickets = useCallback(async () => {
    if (taskId === undefined) return;
    setTicketRefLoading(true);
    try {
      const { createRequest } = await import('@/api/client');
      const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
      const res = await request<{ task_id: number; similar: Array<{ task_id: number; title: string; status?: string; project_name?: string }> }>(
        `/${taskId}/similar`
      );
      const list = (res?.similar || []).slice(0, 8);
      setTicketRefList(list);
    } catch {
      setTicketRefList([]);
    } finally {
      setTicketRefLoading(false);
    }
  }, [taskId]);

  // ── @# 工单引用: 选中 → 替换 "@#" 为 "@#编号 " ──
  const handleTicketRefSelect = (t: { task_id: number; title: string }) => {
    const cursorPos = inputRef.current?.selectionStart ?? commentText.length;
    const textBeforeCursor = commentText.slice(0, cursorPos);
    const textAfterCursor = commentText.slice(cursorPos);

    const newBefore = textBeforeCursor.replace(/@#\d*$/, `@#${t.task_id} `);
    const newText = newBefore + textAfterCursor;

    setCommentText(newText);
    setShowTicketRef(false);

    setTimeout(() => {
      inputRef.current?.focus();
      const pos = newBefore.length;
      inputRef.current?.setSelectionRange(pos, pos);
    }, 0);
  };

  // ── 键盘事件：处理 @mention / @# 导航 / Enter 发送 / Shift+Enter 换行 ──
  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (showTicketRef && ticketRefList.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setTicketRefIndex((prev) => (prev + 1) % ticketRefList.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setTicketRefIndex((prev) => (prev - 1 + ticketRefList.length) % ticketRefList.length);
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        handleTicketRefSelect(ticketRefList[ticketRefIndex]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setShowTicketRef(false);
        return;
      }
    }
    if (showMentions && filteredMentionUsers.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setMentionIndex((prev) => (prev + 1) % filteredMentionUsers.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setMentionIndex((prev) => (prev - 1 + filteredMentionUsers.length) % filteredMentionUsers.length);
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        handleMentionSelect(filteredMentionUsers[mentionIndex]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setShowMentions(false);
        return;
      }
    }
    // Enter 发送（Shift+Enter 换行不做处理，让 textarea 原生行为插入换行）
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  // ── 粘贴文件/图片：从剪贴板提取文件，加入待发送列表 ──
  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const pastedFiles: File[] = [];
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.kind === 'file') {
        const file = item.getAsFile();
        if (file) pastedFiles.push(file);
      }
    }
    // 优先从 files 属性获取（文件管理器复制场景）
    if (pastedFiles.length === 0 && e.clipboardData.files.length > 0) {
      for (let i = 0; i < e.clipboardData.files.length; i++) {
        pastedFiles.push(e.clipboardData.files[i]);
      }
    }
    const realFiles = pastedFiles.filter((f) => f.size > 0);
    if (realFiles.length > 0) {
      e.preventDefault();
      // 与已有待发送文件合并后去重重命名，避免多张同名图片（如剪贴板默认 image.png）在预览/上传时混淆
      setPendingFiles((prev) => dedupeFileNames([...prev, ...realFiles]));
      return;
    }
    const pasted = readClipboardText(e);
    if (!pasted) return;
    const ta = e.currentTarget;
    const start = ta.selectionStart ?? commentText.length;
    const end = ta.selectionEnd ?? start;
    const before = commentText.slice(0, start);
    const after = commentText.slice(end);
    const names = pendingFilesRef.current.map((f) => f.name);
    if (pasted.length > TEXT_INPUT_LIMIT) {
      e.preventDefault();
      const spilled = spillOverLimit(pasted, names);
      if (!spilled.filename) return;
      const nextInput = insertSpillName(before, spilled.text, after);
      setCommentText(nextInput.length <= TEXT_INPUT_LIMIT ? nextInput : spilled.text);
      setPendingFiles((prev) => [...prev, makeSpillFile(spilled.content, spilled.filename!)]);
      notifySpill();
      return;
    }
    const next = before + pasted + after;
    if (next.length > TEXT_INPUT_LIMIT) {
      e.preventDefault();
      const spilled = spillOverLimit(next, names);
      setCommentText(spilled.text);
      if (spilled.filename) {
        setPendingFiles((prev) => [...prev, makeSpillFile(spilled.content, spilled.filename!)]);
        notifySpill();
      }
    }
  };

  const canSend = !sending && !disabled && (commentText.trim().length > 0 || pendingFiles.length > 0);

  const handleSend = async () => {
    if (!canSend) return;
    const text0 = commentText.trim();
    let files = pendingFiles;
    const spilled = spillOverLimit(text0, files.map((f) => f.name));
    const text = spilled.text.trim();
    if (spilled.filename) {
      files = [...files, makeSpillFile(spilled.content, spilled.filename)];
      notifySpill();
    }
    const replyTo = quoted ? quoted.id : undefined;
    const quotedSnap = quoted;
    const sendOpts: { replyTo?: string | number; uspEnvId?: number } = {};
    if (replyTo !== undefined) sendOpts.replyTo = replyTo;
    if (canUseUspEnv && uspEnvId !== '' && Number.isFinite(Number(uspEnvId))) {
      sendOpts.uspEnvId = Number(uspEnvId);
    }
    // 立刻清空：@U老师 流式可能很久，不能等 onSend 整段结束才清，否则发出的话一直挂在输入框
    setCommentText('');
    setPendingFiles([]);
    setQuoted(null);
    setShowEmoji(false);
    forceScrollRef.current = true;
    isAtBottomRef.current = true;
    scrollToBottom();

    let ok = false;
    try {
      ok = await onSend(text, files, Object.keys(sendOpts).length ? sendOpts : undefined);
    } catch (err) {
      Toast({ message: `发送失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    }
    if (!ok) {
      // 失败还原，便于改完重发（含排队失败 / 评论 POST 失败）
      setCommentText(text0);
      setPendingFiles(files.filter((f) => !spilled.filename || f.name !== spilled.filename));
      if (quotedSnap) setQuoted(quotedSnap);
    }
    // 发送完成（无论成功/失败）焦点回到输入框，避免点「发送」按钮夺焦后需手动点回，支持连续输入；
    // textarea 始终挂载，下一帧渲染（sending 解除 disabled）后 focus 生效。
    setTimeout(() => { inputRef.current?.focus(); }, 0);
  };

  const handleInsertQueued = async (index: number) => {
    if (!onInsertQueueItem) return;
    try {
      await onInsertQueueItem(index);
    } catch (err) {
      Toast({ message: `插入本轮失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    }
  };

  // ── 长按操作菜单（微信式）：长按 400ms 或右键唤起 ──
  const cancelLongPress = useCallback(() => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
  }, []);

  const openMenu = useCallback((comment: DiscussionComment, rect: DOMRect) => {
    setMenu({ comment, rect });
    // 清除系统已选文本（长按可能触发原生选取），避免与自定义菜单叠加显示
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) sel.removeAllRanges();
    // 标记“刚长按”，抑制随后触摸屏 click 冒泡到容器（误触诊断链接等）
    suppressClickRef.current = true;
    setTimeout(() => { suppressClickRef.current = false; }, 350);
  }, []);

  // 菜单打开期间监听滚动：滚动即自动关闭（仿微信，避免 fixed 定位锚点与气泡实际位置脱节造成定位漂移）。
  // scroll 事件不冒泡，故用捕获阶段监听 window，可覆盖页面滚动与内部滚动容器滚动；
  // wheel 兜底 PC 端在 overflow 容器外的滚轮（此时未必触发 scroll）。
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    window.addEventListener('scroll', close, true);
    window.addEventListener('wheel', close, true);
    return () => {
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('wheel', close, true);
    };
  }, [menu]);

  const startLongPress = (comment: DiscussionComment, e: React.TouchEvent | React.MouseEvent) => {
    if (disabled || sending) return;
    const target = e.currentTarget as HTMLElement;
    // 落点在文字内容区（Markdown 正文）→ 放行原生文本选择（长按选字复制），不弹自定义菜单。
    // 落点在头像/名字/引用块/附件/留白等非文字区 → 弹自定义「引用/复制/删除」菜单（方案A 双端）。
    const hit = e.target as HTMLElement | null;
    if (hit && hit.closest('.markdown-body')) return;
    cancelLongPress();
    longPressTimer.current = window.setTimeout(() => {
      longPressTimer.current = null;
      openMenu(comment, target.getBoundingClientRect());
    }, 400);
  };

  // 点击引用块 / 引用条 → 平滑滚动并高亮定位原消息
  const locateComment = useCallback((id: string | number) => {
    const el = document.getElementById(`comment-${id}`);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    el.classList.add('is-flash');
    setTimeout(() => el.classList.remove('is-flash'), 1200);
  }, []);

  // 进场自动定位（列表卡片点参与人头像跳进来）：
  // 优先按 focusCommentId 精确定位；否则按 focusAuthor 定位到该作者在本工单的最近一条评论。
  // 依赖 comments 长度：首帧评论可能尚未渲染，等数据到位再执行（只跑一次）。
  const autoLocatedRef = useRef(false);
  useEffect(() => {
    if (autoLocatedRef.current) return;
    const byId = focusCommentId != null && focusCommentId !== '';
    if (!byId && !focusAuthor) return;
    if (comments.length === 0) return;
    let targetId: string | number | null = byId ? focusCommentId : null;
    if (targetId == null && focusAuthor) {
      // 评论按时间升序，取最后一个匹配作者的即为「最近一条」
      const mine = comments.filter((c) => c.created_by === focusAuthor);
      if (mine.length > 0) targetId = mine[mine.length - 1].id;
    }
    if (targetId == null) return;
    autoLocatedRef.current = true;
    // 下一帧再滚，确保气泡 DOM 已提交
    const timer = window.setTimeout(() => locateComment(targetId as string | number), 60);
    return () => window.clearTimeout(timer);
  }, [comments, focusCommentId, focusAuthor, locateComment]);

  // 菜单动作
  const handleQuote = () => {
    if (menu) {
      setQuoted(menu.comment);
      setMenu(null);
      setTimeout(() => inputRef.current?.focus(), 0);
    }
  };
  const handleCopy = () => {
    if (!menu) return;
    const names = (menu.comment.attachments || []).map((a) => parseAttachment(a).filename);
    const text = appendAttachmentNames(stripHtml(menu.comment.content), names);
    const done = () => Toast({ message: '已复制', theme: 'success' });
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text));
    } else {
      fallbackCopy(text);
    }
    setMenu(null);
  };
  const fallbackCopy = (text: string) => {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      Toast({ message: '已复制', theme: 'success' });
    } catch {
      Toast({ message: '复制失败', theme: 'error' });
    } finally {
      document.body.removeChild(ta);
    }
  };
  const handleDelete = async () => {
    if (!menu || !onDeleteComment) return;
    const id = menu.comment.id;
    setMenu(null);
    try {
      await onDeleteComment(id);
    } catch (err) {
      Toast({ message: `删除失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    }
  };

  // 输入框轮播提示（评论小技巧）：默认每 ~2s 切换展示 @U老师 / @#工单号 / @同事 等使用提示
  const [phIndex, setPhIndex] = useState(0);
  const AI_PLACEHOLDER_TIPS = [
    '直接讨论或者@其他人讨论',
    '@#工单号 可引入历史工单进行讨论',
    '@U老师 输入你的问题进行交流分析',
    '试试 @一下同事，让ta收到通知',
  ];
  useEffect(() => {
    // 仅系统任务（enableAI）且未外部指定 placeholder 时才轮播展示小技巧
    if (!enableAI || placeholder) return;
    const timer = setInterval(() => setPhIndex((i) => (i + 1) % AI_PLACEHOLDER_TIPS.length), 1500);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enableAI, placeholder]);

  const ph = placeholder ?? (enableAI ? AI_PLACEHOLDER_TIPS[phIndex] : '参与讨论…');

  // 长按菜单浮层交给 TDesign <Popover>（popper 定位 + 箭头 + 动画 + 外点关闭）承载。
  // 用一个「透明、pointer-events:none 的代理锚点」定位到被长按气泡的 rect：
  // 既让 popper 以气泡为基准绘制箭头与上下位置，又不拦截气泡本身的交互/滚动。
  const menuAnchorStyle: React.CSSProperties = menu
    ? {
        position: 'fixed',
        left: menu.rect.left,
        top: menu.rect.top,
        width: menu.rect.width,
        height: menu.rect.height,
        pointerEvents: 'none',
        background: 'transparent',
      }
    : { display: 'none' };
  // 垂直方向依气泡距讨论区容器顶部距离动态选择上方/下方，避免贴近顶部时被遮挡
  const menuPlacement: 'top' | 'bottom' = menu
    ? (() => {
        const containerTop = chatMessagesRef.current?.getBoundingClientRect().top ?? 0;
        const spaceAbove = menu.rect.top - containerTop;
        return spaceAbove >= 64 ? 'top' : 'bottom';
      })()
    : 'top';

  return (
    <div className={`detail-card detail-chat-container ${className}`.trim()}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h4 className="detail-card__h">{title ?? `讨论（${displayComments.length}）`}</h4>
        {headerRight}
      </div>
      {/* 在线成员（实时，按用户去重） */}
      {taskId !== undefined && online.length > 0 && (
        <div className="detail-chat-presence">
          {online.map((o) => (
            <AvatarImg
              key={o.username}
              className="detail-chat-presence__avatar detail-chat-presence__avatar--img"
              src={o.avatar_resource_id ? avatarUrl(o.avatar_resource_id) : null}
              alt={o.name || o.username}
              title={o.name || o.username}
              fallback={(
                <span className="detail-chat-presence__avatar" title={o.name || o.username}>
                  {initialOf(o.username)}
                </span>
              )}
            />
          ))}
          <span className="detail-chat-presence__text">{online.length} 人在线</span>
        </div>
      )}
      <div
        className="detail-chat-messages"
        ref={chatMessagesRef}
        onScroll={handleScroll}
        onWheel={() => { userScrollRef.current = true; }}
        onTouchMove={() => { userScrollRef.current = true; }}
        onClick={(e) => {
          // 长按释放后的 click 抑制，避免误触容器诊断链接
          if (suppressClickRef.current) {
            suppressClickRef.current = false;
            return;
          }
          onMessagesClick?.(e);
        }}
      >
        <div ref={chatContentRef} className="detail-chat-messages__inner">
        {displayComments.length > 0 ? (
          displayComments.map((c, idx) => {
            const release = c.created_by === 'system'
              && /^USP v([^\s/\\?#]{1,100}) Release 草稿已就绪（(研发版(?:、客户版)?)）$/.exec(c.content);
            const authorName = release ? '系统' : c.created_by_name || c.created_by || '未知用户';
            const isCurrentUser =
              (c.created_by?.toLowerCase() === username?.toLowerCase()) ||
              (c.created_by_name?.toLowerCase() === username?.toLowerCase()) ||
              (c.created_by_name?.toLowerCase() === name?.toLowerCase());
            // 聊天历史记录模式：首条消息或与上一条间隔≥5分钟，插入居中时间分隔
            const prevCreatedAt = idx > 0 ? displayComments[idx - 1].created_at : undefined;
            const showDivider = shouldShowTimeDivider(c.created_at, prevCreatedAt, 5 * 60 * 1000);
            // 连续消息合并：与上一条同一作者且无需时间分隔时，省略头像/姓名（微信式）
            const prev = idx > 0 ? displayComments[idx - 1] : null;
            const isContinued = !!prev
              && !showDivider
              && (prev.created_by?.toLowerCase() === c.created_by?.toLowerCase());
            // 气泡头像：优先用评论自带头像（后端下发，离线作者也有）；缺失时兜底在线成员映射
            const avSrc =
              (c.created_by_avatar_resource_id ? avatarUrl(c.created_by_avatar_resource_id) : '') ||
              avatarSrcOf(c.created_by);
            const avatarEl = (
              <AvatarImg
                className="detail-chat-avatar detail-chat-avatar--img"
                src={avSrc || null}
                alt={authorName}
                fallback={<span className="detail-chat-avatar">{initialOf(c.created_by)}</span>}
              />
            );
            return (
              <Fragment key={c.id}>
                {showDivider && (
                  <div className="detail-chat-time-divider">
                    {formatChatDividerTime(c.created_at)}
                  </div>
                )}
                <div className={`detail-chat-row ${isCurrentUser ? 'is-right' : ''} ${isContinued ? 'is-continued' : ''}`}>
                  {/* 头像列：连续消息省略（占位保持对齐） */}
                  {!isCurrentUser && (isContinued ? <span className="detail-chat-avatar-ph" /> : avatarEl)}
                  <div
                    id={`comment-${c.id}`}
                    data-comment-id={c.id}
                    className={`detail-chat-bubble ${isCurrentUser ? 'is-self' : ''}`}
                    onTouchStart={(e) => startLongPress(c, e)}
                    onTouchEnd={cancelLongPress}
                    onTouchMove={cancelLongPress}
                    onMouseDown={(e) => { if (e.button === 0) startLongPress(c, e); }}
                    onMouseUp={cancelLongPress}
                    onMouseLeave={cancelLongPress}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      cancelLongPress();
                      openMenu(c, e.currentTarget.getBoundingClientRect());
                    }}
                  >
                    {/* 引用块（微信式：气泡内顶部高亮，点击定位原消息；被引用消息已删除则显示占位） */}
                    {c.quoted && (() => {
                      const qDeleted = deletedIds.has(String(c.quoted.id));
                      return (
                        <div
                          className={`detail-chat-quote${qDeleted ? ' is-deleted' : ''}`}
                          onClick={qDeleted ? undefined : (e) => { e.stopPropagation(); locateComment(c.quoted!.id); }}
                        >
                          <span className="detail-chat-quote__name">{c.quoted.created_by_name || '用户'}</span>
                          <span className="detail-chat-quote__text">{qDeleted ? '该消息已被删除' : stripHtml(c.quoted.content)}</span>
                        </div>
                      );
                    })()}
                    {!isCurrentUser && !isContinued && (
                      <div className="detail-chat-name">
                        <span className="detail-chat-name__text">{authorName}</span>
                        <span className="detail-chat-name__time">{formatCommentTime(c.created_at)}</span>
                      </div>
                    )}
                    {/* [微笑] 等表情 shortcode → Markdown 图片（微信经典表情包） */}
                    {(() => {
                      if (release) {
                        const [, version, editions] = release;
                        return (
                          <section className="discussion-release" aria-label="Release 草稿">
                            <strong><FilePenLine size={17} aria-hidden />USP v{version} · Release</strong>
                            <span>{editions}草稿已就绪</span>
                            {uspProductAccess
                              ? <Link to={`/admin/usp?version=${encodeURIComponent(version)}&editRelease=1`}>查看并编辑 Release</Link>
                              : <span>需要 USP 产品访问权限</span>}
                          </section>
                        );
                      }
                      // 整条消息就是一个表情（WeChat 式单发表情）→ 跳过 Markdown 渲染，
                      // 直接展示 28px 图（与选择面板 / 行内一致）；仅独占一行、不放大
                      const solo = parseStandaloneEmoji(c.content);
                      if (solo) {
                        return (
                          <img
                            src={solo.url}
                            alt={solo.code}
                            className="md-emoji md-emoji--standalone"
                            draggable={false}
                          />
                        );
                      }
                      return (
                        <ClipboardRefContext.Provider
                          value={(filename) => {
                            const hit = (c.attachments || []).map(parseAttachment).find((a) => (
                              a.filename === filename
                              || clipboardLabel(a.filename) === clipboardLabel(filename)
                              || /clipboard/i.test(a.filename)
                            ));
                            if (!hit?.objectPath) return;
                            const url = commentFileProxyUrl(API_CONFIG.TASKS.BASE_URL, hit.objectPath);
                            const raw = (c.attachments || []).find((a) => parseAttachment(a).filename === hit.filename);
                            const name = hit.filename || filename;
                            setViewer({
                              filename: name,
                              size: typeof raw === 'object' && raw ? raw.size : undefined,
                              previewUrl: url,
                              downloadUrl: url,
                              previewKind: attachmentPreviewKind(name, url),
                            });
                          }}
                        >
                          <MarkdownRenderer content={replaceWechatEmoji(c.content)} compact breaks />
                        </ClipboardRefContext.Provider>
                      );
                    })()}
                    {c.attachments && c.attachments.length > 0 && (
                      <div className="detail-chat-attachments">
                        {c.attachments.map((a, i) => {
                          const att = parseAttachment(a);
                          if (!att.objectPath) return null;
                          const url = commentFileProxyUrl(API_CONFIG.TASKS.BASE_URL, att.objectPath);
                          const openViewer = () =>
                            setViewer({
                              filename: att.filename || 'file',
                              size: typeof a === 'object' ? a.size : undefined,
                              previewUrl: url,
                              downloadUrl: url,
                              previewKind: attachmentPreviewKind(att.filename || 'file', url),
                            });
                          if (att.isImage) {
                            return (
                              <img
                                key={i}
                                src={url}
                                alt={att.filename}
                                className="detail-chat-attachment-img"
                                loading="lazy"
                                decoding="async"
                                onClick={openViewer}
                                onError={(e) => {
                                  // 微信 WebView 偶发 img 静默渲染失败（HTTP 200 但白屏，多见于大图/缓存损坏）。
                                  // 加时间戳破缓存重试一次；仍失败则换成文件名占位，避免纯白方框无反馈。
                                  const el = e.currentTarget;
                                  if (!el.dataset.retried) {
                                    el.dataset.retried = '1';
                                    const sep = url.includes('?') ? '&' : '?';
                                    el.src = `${url}${sep}_r=${Date.now()}`;
                                  } else {
                                    el.style.display = 'none';
                                    const ph = document.createElement('div');
                                    ph.className = 'detail-chat-attachment-file';
                                    ph.textContent = `📎 ${att.filename}`;
                                    ph.onclick = openViewer;
                                    el.parentNode?.appendChild(ph);
                                  }
                                }}
                              />
                            );
                          }
                          return (
                            <div key={i} className="detail-chat-attachment-file" onClick={openViewer}>
                              📎 {att.filename}
                            </div>
                          );
                        })}
                      </div>
                    )}
                    {(() => {
                      const cid = c.id;
                      // 已读名单对所有人可见（飞书式）：自己的和别人的消息都显示，
                      // 读者由 getReadersForComment 统一给出（已排除作者本人）。
                      const readers = getReadersForComment(cid);
                      const readCount = readers.length;
                      if (readCount <= 0) return null;
                      const isOpen = readListCommentId === cid;
                      // 头像堆叠：最多展示 3 个头像，超出第 3 个显示「+N」数字（飞书式）
                      const visibleAvatars = readers.slice(0, 3);
                      const overflowCount = readCount - visibleAvatars.length;
                      return (
                        <button
                          type="button"
                          className={`detail-chat-read${isOpen ? ' is-open' : ''}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            if (isOpen) {
                              setReadListCommentId(null);
                              setReadListAnchor(null);
                            } else {
                              openReadList(cid, e.currentTarget.getBoundingClientRect());
                            }
                          }}
                          title="查看已读名单"
                        >
                          <span className="detail-chat-read__avatars">
                            {visibleAvatars.map((r) => (
                              <AvatarImg
                                key={r.username}
                                className="detail-chat-read__avatar"
                                src={r.avatar_resource_id ? avatarUrl(r.avatar_resource_id) : null}
                                alt={r.name || r.username}
                                fallback={(
                                  <span className="detail-chat-read__avatar">
                                    {(r.name || r.username || '?').slice(0, 1).toUpperCase()}
                                  </span>
                                )}
                              />
                            ))}
                            {overflowCount > 0 && (
                              <span className="detail-chat-read__more">+{overflowCount}</span>
                            )}
                          </span>
                        </button>
                      );
                    })()}
                  </div>
                  {/* 自己消息头像列（右侧）：连续消息省略（占位保持对齐） */}
                  {isCurrentUser && (isContinued ? <span className="detail-chat-avatar-ph" /> : avatarEl)}
                </div>
              </Fragment>
            );
          })
        ) : (
          <div className="detail-chat-empty">暂无评论</div>
        )}
        </div>
      </div>

      {/* 新消息提示条（微信式）：滚在历史区时收到新消息，显示悬浮条，点击跳底 */}
      {newCount > 0 && (
        <div className="detail-chat-newmsg" onClick={scrollToBottom}>
          <span>{newCount} 条新消息</span>
          <span className="detail-chat-newmsg__arrow">↓</span>
        </div>
      )}

      {/* 长按操作菜单：TDesign Popover（自带箭头/动画/外点关闭），代理锚点定位到被长按气泡 */}
      <Popover
        visible={!!menu}
        placement={menuPlacement}
        showArrow
        theme="light"
        closeOnClickOutside
        onVisibleChange={(v) => { if (!v) setMenu(null); }}
        style={menuAnchorStyle}
        content={
          menu ? (
            <div className="detail-chat-menu">
              <button type="button" className="detail-chat-menu__item" onClick={handleQuote}>引用</button>
              <button type="button" className="detail-chat-menu__item" onClick={handleCopy}>复制</button>
              {onDeleteComment && (
                <button type="button" className="detail-chat-menu__item is-danger" onClick={handleDelete}>删除</button>
              )}
            </div>
          ) : null
        }
      />

      {/* 已读名单弹层（飞书式）：头像 + 姓名 + 阅读时间，按阅读时间倒序 */}
      {readListCommentId !== null && readListAnchor && (() => {
        const cid = readListCommentId;
        const readers = getReadersForComment(cid);
        const anchorStyle: React.CSSProperties = {
          position: 'fixed',
          left: readListAnchor.left,
          top: readListAnchor.top,
          width: readListAnchor.width,
          height: readListAnchor.height,
          pointerEvents: 'none',
          background: 'transparent',
        };
        const spaceAbove = readListAnchor.top - (chatMessagesRef.current?.getBoundingClientRect().top ?? 0);
        const placement: 'top' | 'bottom' = spaceAbove >= 160 ? 'top' : 'bottom';
        return (
          <Popover
            visible
            placement={placement}
            showArrow
            theme="light"
            closeOnClickOutside
            onVisibleChange={(v) => { if (!v) { setReadListCommentId(null); setReadListAnchor(null); } }}
            style={anchorStyle}
            content={
              <div className="detail-chat-readlist">
                <div className="detail-chat-readlist__title">已读 {readers.length} 人</div>
                {readers.length > 0 ? (
                  <div className="detail-chat-readlist__body">
                    {readers.map((r) => (
                      <div key={r.username} className="detail-chat-readlist__item">
                        <AvatarImg
                          className="detail-chat-readlist__avatar"
                          src={r.avatar_resource_id ? avatarUrl(r.avatar_resource_id) : null}
                          alt={r.name || r.username}
                          fallback={(
                            <span className="detail-chat-readlist__avatar">
                              {(r.name || r.username || '?').slice(0, 1).toUpperCase()}
                            </span>
                          )}
                        />
                        <span className="detail-chat-readlist__name">{r.name || r.username}</span>
                        <span className="detail-chat-readlist__time">{formatReadTime(r.read_at)}</span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="detail-chat-readlist__empty">暂无已读记录</div>
                )}
              </div>
            }
          />
        );
      })()}

      {typingUser && (
        <div className="detail-chat-typing">{typingName} 正在输入…</div>
      )}
      <div className="detail-chat-input" style={{ position: 'relative' }}>
        {spillHintKey > 0 && (
          <div key={spillHintKey} className="detail-chat-spill-hint" role="status">
            超出 {TEXT_INPUT_LIMIT} 字限制，已自动转为附件
          </div>
        )}
        {/* 引用条：引用某条消息后显示在输入框上方，可点击定位/取消 */}
        {quoted && (
          <div className="detail-chat-quote-bar">
            <div className="detail-chat-quote-bar__body" onClick={() => locateComment(quoted.id)}>
              <span className="detail-chat-quote-bar__name">引用 {quoted.created_by_name || '用户'}</span>
              <span className="detail-chat-quote-bar__text">{stripHtml(quoted.content)}</span>
            </div>
            <button type="button" className="detail-chat-quote-bar__close" onClick={() => setQuoted(null)} aria-label="取消引用">✕</button>
          </div>
        )}
        {/* @mention suggestion panel */}
        {showMentions && filteredMentionUsers.length > 0 && (
          <div className="detail-chat-mention-panel">
            {filteredMentionUsers.map((u, i) => (
              <div
                key={u.id}
                className={`detail-chat-mention-item ${i === mentionIndex ? 'is-active' : ''}`}
                onMouseDown={(e) => { e.preventDefault(); handleMentionSelect(u); }}
              >
                <span className="detail-chat-mention-name">{u.name || u.username}</span>
                <span className="detail-chat-mention-role">{u.role_name || ''}</span>
              </div>
            ))}
          </div>
        )}
        {/* @# 工单引用 suggestion panel（相似已解决工单） */}
        {showTicketRef && (
          <div className="detail-chat-mention-panel">
            {ticketRefLoading ? (
              <div className="detail-chat-mention-item">
                <span className="detail-chat-mention-name">正在加载相似工单…</span>
              </div>
            ) : ticketRefList.length === 0 ? (
              <div className="detail-chat-mention-item">
                <span className="detail-chat-mention-name">没有相似工单，可手动输入 @#工单号 引用</span>
              </div>
            ) : (
              ticketRefList.map((t, i) => (
                <div
                  key={t.task_id}
                  className={`detail-chat-mention-item ${i === ticketRefIndex ? 'is-active' : ''}`}
                  onMouseDown={(e) => { e.preventDefault(); handleTicketRefSelect(t); }}
                >
                  <span className="detail-chat-mention-name">#{t.task_id} {t.title}</span>
                  <span className="detail-chat-mention-role">{(t.status || '').replace('resolved', '已解决')}</span>
                </div>
              ))
            )}
          </div>
        )}
        {/* U老师 执行过程（Claude Code 式动态展示）：Supervisor 派发能力时逐项实时滚动，
            最终回复只写纯答复（不含此过程）；[帮我分析] 点按瞬间用乐观占位立即显示 */}
        {enableAI && showAiProcess && (displayTodos.length > 0 || !!aiStreamReply) && (
          <div className={`detail-chat-ai-progress${allTodosDone && !aiStreamReply ? ' is-finished' : ''}`}>
            <div className="detail-chat-ai-progress__head">
              {!allTodosDone && (
                <span className="detail-chat-ai-progress__spinner" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </span>
              )}
              {aiStreamReply
                ? 'U老师 正在回复'
                : waitingReply
                  ? '正在生成回复'
                  : !allTodosDone
                    ? 'U老师 正在排查执行'
                    : '排查执行完成'}
              {aiQueueItems.length > 0 && (
                <span className="detail-chat-ai-progress__queue">结束后跟进 {aiQueueItems.length} 条</span>
              )}
              {onAbortAi && (!allTodosDone || !!aiStreamReply) && (
                <button
                  type="button"
                  className="detail-chat-ai-progress__abort"
                  onClick={() => {
                    abortShownRun();
                    onAbortAi();
                  }}
                >
                  停止
                </button>
              )}
            </div>
            {displayTodos.length > 0 && (
              <ul className="detail-chat-ai-progress__list">
                {displayTodos.map((t, i) => (
                  <ProgressTodoItem key={`${t.id ?? i}-${i}`} t={t} />
                ))}
              </ul>
            )}
            {!!aiStreamReply && (
              <div className="detail-chat-ai-stream">
                <MarkdownRenderer content={aiStreamReply} compact />
              </div>
            )}
            {aiQueueItems.length > 0 && (
              <>
              <p className="detail-chat-ai-progress__queue-note">这些会等本轮结束再开始。要改当前排查，点插入本轮。</p>
              <ul className="detail-chat-ai-progress__queue-list">
                {aiQueueItems.map((q, i) => (
                  <li key={`${i}-${q.slice(0, 12)}`} className="detail-chat-ai-progress__queue-item">
                    <span className="detail-chat-ai-progress__queue-text">
                      跟进 {i + 1}/{aiQueueItems.length}：{q.replace(/\s*@U老师\s*/g, ' ').trim() || q}
                    </span>
                    {onInsertQueueItem && (
                      <button
                        type="button"
                        className="detail-chat-ai-progress__queue-insert"
                        onClick={() => { void handleInsertQueued(i); }}
                      >
                        插入本轮
                      </button>
                    )}
                    {onRemoveQueueItem && (
                      <button
                        type="button"
                        className="detail-chat-ai-progress__queue-remove"
                        onClick={() => onRemoveQueueItem(i)}
                      >
                        删除
                      </button>
                    )}
                  </li>
                ))}
              </ul>
              </>
            )}
          </div>
        )}
        {(enableAI || (enableAttach && pendingFiles.length > 0)) && (
          <div className="detail-chat-toolbar">
            {enableAI && (
              <>
                <Button size="small" theme="default" className="detail-chat-mention-btn" onClick={handleAIClick} disabled={sending || disabled}>
                  @U老师
                </Button>
                {canUseUspEnv && uspEnvOptions.length > 0 && (
                  <label className="detail-chat-usp-env">
                    环境
                    <select
                      value={uspEnvId === '' ? '' : String(uspEnvId)}
                      onChange={(e) => {
                        const v = e.target.value;
                        setUspEnvId(v ? Number(v) : '');
                      }}
                      disabled={sending || disabled}
                      aria-label="选择可达 USP 环境"
                    >
                      <option value="">不拉取服务器日志</option>
                      {uspEnvOptions.map((o) => (
                        <option key={o.id} value={o.id}>{o.name}</option>
                      ))}
                    </select>
                  </label>
                )}
              </>
            )}
            {enableAttach && pendingFiles.length > 0 && (
              <div className="detail-chat-files">
                {pendingFiles.map((f, i) => (
                  <span key={i} className="detail-chat-file">
                    {previewUrls[i] ? (
                      <span className="detail-chat-file__thumb">
                        <img src={previewUrls[i]} alt={f.name} />
                      </span>
                    ) : (
                      <span className="detail-chat-file__icon">📄</span>
                    )}
                    <span className="detail-chat-file__name">{clipboardLabel(f.name)}</span>
                    <button type="button" onClick={() => removeFile(i)} aria-label="移除">×</button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
        <div className="detail-chat-input-row">
          <textarea
            ref={inputRef}
            className="detail-chat-input-field"
            value={commentText}
            onChange={handleInputChange}
            onKeyDown={handleInputKeyDown}
            onPaste={handlePaste}
            onFocus={() => {
              // 用户聚焦输入框（准备回复）→ 立即定位到底部最新，并进入「强制贴底」模式，
              // 与发消息行为一致：聚焦后新消息（含回显）无条件跟滚，直到用户手动上翻历史才退出。
              forceScrollRef.current = true;
              isAtBottomRef.current = true;
              scrollToBottom();
            }}
            placeholder={disabled ? '工单号缺失，无法评论' : ph}
            disabled={sending || disabled}
            rows={1}
          />
          {/* 表情按钮（与附件/发送按钮同款：36px 圆角方形、居中图标；onMouseDown 阻止冒泡防误关面板） */}
          <button
            type="button"
            className="detail-chat-emoji"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={() => setShowEmoji((v) => !v)}
            disabled={sending || disabled}
            aria-label="表情"
            aria-expanded={showEmoji}
          >
            <Smile size={18} strokeWidth={2} />
          </button>
          {enableAttach && (
            <button
              type="button"
              className="detail-chat-attach"
              onClick={() => fileInputRef.current?.click()}
              disabled={sending || disabled}
              aria-label="上传图片或文件"
            >
              <Paperclip size={18} strokeWidth={2} />
            </button>
          )}
          {/* 发送按钮（设计稿 04/05 工单详情输入区：size-10 bg-primary 圆形 + Send 纸飞机图标；ArrowUp 仅用于对话首页） */}
          <Button size="small" theme="primary" className="detail-chat-send" onClick={handleSend} disabled={!canSend} aria-label="发送">
            {sending ? <span className="detail-attachment-file__spinner" /> : <Send size={18} strokeWidth={2.2} />}
          </Button>
          {enableAttach && (
            <input ref={fileInputRef} type="file" multiple style={{ display: 'none' }} onChange={handleSelectFile} />
          )}
        </div>
        {/* 表情选择器（微信经典表情包）：沿用 mention-panel 同款卡片浮层，浮于输入栏上方；点击外部关闭，选完保留可连续选择 */}
        {showEmoji && (
          <EmojiPicker
            onSelect={(code) => insertAtCursor(`[${code}]`)}
            onClose={() => setShowEmoji(false)}
          />
        )}
      </div>

      {/* 附件预览：图片灯箱 / PDF 内联 / Markdown 渲染 */}
      <AttachmentViewer item={viewer} onClose={() => setViewer(null)} />
    </div>
  );
}
