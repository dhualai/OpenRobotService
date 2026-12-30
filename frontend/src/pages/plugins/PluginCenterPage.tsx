import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { Toast } from 'tdesign-mobile-react';
import { useAuthStore } from '@/stores/auth';
import { PERM_PLUGIN_CENTER, canAccessPluginCenter } from '@/shared/constants/pluginCenter';
import {
  analyzeRequirement,
  downloadExamplePackage,
  downloadJobPackage,
  downloadJobReport,
  fetchPluginCatalog,
  fetchPluginJob,
  fetchPluginJobs,
  fetchPluginTicketDetail,
  listPluginTickets,
  startPluginDevelop,
  type DevJobEvent,
  type DevJobResult,
  type DevJobSummary,
  type PluginCatalogItem,
  type PluginSpec,
  type PluginTicket,
} from '@/api/pluginCenter';
import { buildTicketRequirement } from '@/shared/utils/pluginTicket';
import { STATUS_DISPLAY_MAP, TICKET_TYPE_DISPLAY_MAP } from '@/shared/constants/ticket';
import './PluginCenterPage.css';

type Tab = 'dev' | 'market' | 'mine';
type MineSeg = 'dev' | 'installed';
type MarketCat = '全部' | '编排' | '适配' | '只读';

/* ---------- 线性图标（与原型 / lucide 同款线条） ---------- */
function SvgIcon({ children, size = 19 }: { children: ReactNode; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {children}
    </svg>
  );
}
const IconBack = () => <SvgIcon size={21}><path d="m15 18-6-6 6-6" /></SvgIcon>;
const IconHistory = () => <SvgIcon><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /><path d="M12 7v5l3 2" /></SvgIcon>;
const IconPlus = () => <SvgIcon><path d="M12 5v14M5 12h14" /></SvgIcon>;
const IconChatTab = () => <SvgIcon><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="m8.5 10 2 2-2 2" /><path d="M13 14h3" /></SvgIcon>;
const IconStoreTab = () => <SvgIcon><path d="M3 9h18l-1.3 10.2a2 2 0 0 1-2 1.8H6.3a2 2 0 0 1-2-1.8Z" /><path d="M8 9V7a4 4 0 0 1 8 0v2" /></SvgIcon>;
const IconBoxTab = () => <SvgIcon><path d="M21 8v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8" /><path d="m3 8 9-5 9 5" /><path d="M9 12h6" /></SvgIcon>;
const IconSend = () => <SvgIcon size={16}><path d="M12 19V5" /><path d="m5 12 7-7 7 7" /></SvgIcon>;
const IconSearch = () => <SvgIcon size={16}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.2-3.2" /></SvgIcon>;
const IconSpread = () => <SvgIcon size={16}><path d="m12 3-1.9 5.1a2 2 0 0 1-1.2 1.2L4 11l4.9 1.7a2 2 0 0 1 1.2 1.2L12 19l1.9-5.1a2 2 0 0 1 1.2-1.2L20 11l-4.9-1.7a2 2 0 0 1-1.2-1.2Z" /></SvgIcon>;
const IconCheck = () => <SvgIcon size={13}><path d="M20 6 9 17l-5-5" /></SvgIcon>;
const IconX = () => <SvgIcon size={18}><path d="M6 6l12 12M18 6 6 18" /></SvgIcon>;
const IconLog = () => <SvgIcon size={20}><path d="M4 6h16M4 12h10M4 18h13" /><circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none" /></SvgIcon>;
const IconPower = () => <SvgIcon size={20}><path d="M12 3v9" /><path d="M6.3 7.3a8 8 0 1 0 11.4 0" /></SvgIcon>;
const IconWave = () => <SvgIcon size={20}><path d="M2 12h3l2.2-6 3.4 12 2.8-8 1.8 4H22" /></SvgIcon>;
const IconMove = () => <SvgIcon size={20}><path d="M12 3v18M3 12h18" /><path d="m9 6 3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3" /></SvgIcon>;
const IconLift = () => <SvgIcon size={20}><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M9 8v8M15 8v8M9 16l3-2 3 2" /></SvgIcon>;
const IconTransfer = () => <SvgIcon size={20}><path d="M4 7h13l-3-3M20 17H7l3 3" /></SvgIcon>;

const PLUGIN_ICONS: Record<PluginCatalogItem['icon'], ReactNode> = {
  log: <IconLog />, power: <IconPower />, wave: <IconWave />,
  move: <IconMove />, lift: <IconLift />, transfer: <IconTransfer />,
};

/* ---------- 对话消息模型 ---------- */
interface WorkStep { text: ReactNode; done: boolean }
type ChatMsg =
  | { id: number; kind: 'user'; text: string }
  | { id: number; kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { id: number; kind: 'spec'; spec: PluginSpec; requirement: string; confirmed: boolean }
  | { id: number; kind: 'delivery'; jobId: string; result: DevJobResult }
  | { id: number; kind: 'error'; text: string };

type ChatMsgInput =
  | { kind: 'user'; text: string }
  | { kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { kind: 'spec'; spec: PluginSpec; requirement: string; confirmed: boolean }
  | { kind: 'delivery'; jobId: string; result: DevJobResult }
  | { kind: 'error'; text: string };

const QUICK_PROMPTS: { kind: 'ticket' | 'tos' | 'clone'; label: string }[] = [
  { kind: 'ticket', label: '引用工单开发' },
  { kind: 'tos', label: '空满触发搬运（TOS）' },
  { kind: 'clone', label: '从已有插件改版' },
];

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function requirementFor(kind: 'tos' | 'clone' | 'custom', input?: string): string {
  if (kind === 'custom') return input || '';
  if (kind === 'clone') return '基于 usp.log_viewer 改一版：只看 ERROR/WARN，并支持按机器人编号过滤。';
  return '韩国 TOS 项目：两个起点两个终点，光电检测空满，任一起点有货且终点有空位时自动创建 pick→drop 搬运任务，不要重复下单。';
}

function fmtTime(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function eventToStep(ev: DevJobEvent): WorkStep | null {
  if (ev.type === 'tool') {
    return {
      text: <span><code className="pc-mono">{ev.name || 'tool'}</code> {ev.brief || ''}</span>,
      done: true,
    };
  }
  if (ev.type === 'status' && ev.text) {
    return { text: ev.text, done: true };
  }
  return null;
}

export default function PluginCenterPage() {
  const navigate = useNavigate();
  const isAdmin = useAuthStore((s) => s.isAdmin);
  const username = useAuthStore((s) => s.username);
  const name = useAuthStore((s) => s.name);
  const hasPerm = useAuthStore((s) => s.hasPermission(PERM_PLUGIN_CENTER));
  const canAccess = canAccessPluginCenter({ isAdmin, hasPermission: hasPerm, name, username });

  const [tab, setTab] = useState<Tab>('dev');

  // ---------- 在线插件开发 ----------
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [input, setInput] = useState('');
  const [running, setRunning] = useState(false);
  const [demoStarted, setDemoStarted] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [ticketPickerOpen, setTicketPickerOpen] = useState(false);
  const [ticketQuery, setTicketQuery] = useState('');
  const [ticketItems, setTicketItems] = useState<PluginTicket[]>([]);
  const [ticketLoading, setTicketLoading] = useState(false);
  const [ticketError, setTicketError] = useState('');
  const [ticketReload, setTicketReload] = useState(0);
  const ticketReqSeq = useRef(0);
  const supplementBaseRef = useRef<string | null>(null);
  const msgSeq = useRef(0);
  const runningRef = useRef(false);
  const confirmingRef = useRef(false);
  const aliveRef = useRef(true);
  const chatRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // ---------- 插件市场 / 我的插件 ----------
  const [plugins, setPlugins] = useState<PluginCatalogItem[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState('');
  const [marketQuery, setMarketQuery] = useState('');
  const [marketCat, setMarketCat] = useState<MarketCat>('全部');
  const [mineSeg, setMineSeg] = useState<MineSeg>('dev');
  const [jobs, setJobs] = useState<DevJobSummary[]>([]);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [jobsError, setJobsError] = useState('');

  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  useEffect(() => {
    const el = chatRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const toast = useCallback((message: string) => {
    Toast({ message });
  }, []);

  const pushMsg = useCallback((msg: ChatMsgInput): number => {
    msgSeq.current += 1;
    const id = msgSeq.current;
    setMessages((prev) => [...prev, { ...msg, id } as ChatMsg]);
    return id;
  }, []);

  const updateMsg = useCallback((id: number, updater: (m: ChatMsg) => ChatMsg) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? updater(m) : m)));
  }, []);

  const loadCatalog = useCallback(async () => {
    setCatalogLoading(true);
    setCatalogError('');
    try {
      const items = await fetchPluginCatalog();
      if (aliveRef.current) setPlugins(items);
    } catch (err) {
      if (aliveRef.current) setCatalogError(err instanceof Error ? err.message : String(err));
    } finally {
      if (aliveRef.current) setCatalogLoading(false);
    }
  }, []);

  const loadJobs = useCallback(async () => {
    setJobsLoading(true);
    setJobsError('');
    try {
      const items = await fetchPluginJobs();
      if (aliveRef.current) setJobs(items);
    } catch (err) {
      if (aliveRef.current) setJobsError(err instanceof Error ? err.message : String(err));
    } finally {
      if (aliveRef.current) setJobsLoading(false);
    }
  }, []);

  useEffect(() => { void loadCatalog(); }, [loadCatalog]);
  useEffect(() => {
    if (tab === 'mine') void loadJobs();
  }, [tab, loadJobs]);

  useEffect(() => {
    if (!ticketPickerOpen) { setTicketQuery(''); return; }
    const seq = ++ticketReqSeq.current;
    setTicketLoading(true);
    setTicketError('');
    const timer = setTimeout(() => {
      listPluginTickets(ticketQuery, 30)
        .then((items) => { if (seq === ticketReqSeq.current) setTicketItems(items); })
        .catch((err) => {
          if (seq === ticketReqSeq.current) {
            setTicketItems([]);
            setTicketError(err instanceof Error ? err.message : String(err));
          }
        })
        .finally(() => { if (seq === ticketReqSeq.current) setTicketLoading(false); });
    }, ticketQuery.trim() ? 250 : 0);
    return () => clearTimeout(timer);
  }, [ticketPickerOpen, ticketQuery, ticketReload]);

  // ---------- 真实插件开发流程 ----------
  const runSpecFlow = useCallback(async (source: {
    displayText: string;
    initialStep: string;
    postLoadStep?: string;
    loadRequirement: () => Promise<string>;
  }) => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning(true);
    setDemoStarted(true);
    try {
      setTab('dev');
      pushMsg({ kind: 'user', text: source.displayText });
      const workId = pushMsg({
        kind: 'work', title: '正在分析需求…', done: false,
        steps: [{ text: source.initialStep, done: false }],
      });
      try {
        const req = await source.loadRequirement();
        if (!aliveRef.current) return;
        if (source.postLoadStep) {
          updateMsg(workId, (m) => {
            if (m.kind !== 'work') return m;
            return {
              ...m,
              steps: [
                { text: source.initialStep, done: true },
                { text: source.postLoadStep!, done: false },
              ],
            };
          });
        }
        const spec = await analyzeRequirement(req);
        if (!aliveRef.current) return;
        updateMsg(workId, (m) => {
          if (m.kind !== 'work') return m;
          return { ...m, done: true, title: '分析完成 · 需要你确认', steps: m.steps.map((s) => ({ ...s, done: true })) };
        });
        pushMsg({ kind: 'spec', spec, requirement: req, confirmed: false });
      } catch (err) {
        if (!aliveRef.current) return;
        const msg = err instanceof Error ? err.message : String(err);
        updateMsg(workId, (m) => {
          if (m.kind !== 'work') return m;
          return { ...m, done: true, title: '需求分析失败', steps: m.steps.map((s) => ({ ...s, done: false })) };
        });
        pushMsg({ kind: 'error', text: `需求分析失败：${msg}` });
        toast('需求分析失败，请稍后重试');
      }
    } finally {
      runningRef.current = false;
      if (aliveRef.current) setRunning(false);
    }
  }, [pushMsg, updateMsg, toast]);

  const startDemo = useCallback(async (kind: 'ticket' | 'tos' | 'clone' | 'custom', customText?: string, displayText?: string) => {
    supplementBaseRef.current = null;
    if (kind === 'ticket') {
      setTicketPickerOpen(true);
      return;
    }
    const req = requirementFor(kind, customText);
    await runSpecFlow({
      displayText: displayText ?? req,
      initialStep: '调用 LLM 检索接口目录并生成需求规格…',
      loadRequirement: async () => req,
    });
  }, [runSpecFlow]);

  const handlePickTicket = useCallback(async (ticket: PluginTicket) => {
    if (runningRef.current) return;
    setTicketPickerOpen(false);
    setInput('');
    supplementBaseRef.current = null;
    await runSpecFlow({
      displayText: `引用工单 #${ticket.id}${ticket.title ? `《${ticket.title}》` : ''}`,
      initialStep: `读取工单 #${ticket.id} 详情…`,
      postLoadStep: '调用 LLM 检索接口目录并生成需求规格…',
      loadRequirement: async () => {
        const detail = await fetchPluginTicketDetail(ticket.id);
        return buildTicketRequirement(detail, ticket.title);
      },
    });
  }, [runSpecFlow]);

  const develop = useCallback(async (specMsg: { id: number; requirement: string; spec: PluginSpec }) => {
    if (confirmingRef.current) return;
    confirmingRef.current = true;
    updateMsg(specMsg.id, (m) => (m.kind === 'spec' ? { ...m, confirmed: true } : m));
    const workId = pushMsg({ kind: 'work', title: '正在开发…', done: false, steps: [{ text: '启动插件开发 Agent…', done: false }] });
    try {
      const { job_id } = await startPluginDevelop(specMsg.requirement, specMsg.spec);
      let consecutiveErrors = 0;
      for (;;) {
        if (!aliveRef.current) return;
        await sleep(1200);
        if (!aliveRef.current) return;
        let job;
        try {
          job = await fetchPluginJob(job_id);
          consecutiveErrors = 0;
        } catch (err) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= 4) throw err;
          continue;
        }
        const mapped = (job.events || []).map(eventToStep).filter((s): s is WorkStep => s !== null);
        const steps = mapped.length ? mapped.slice(-14) : [{ text: '插件开发 Agent 运行中…', done: false }];
        const isDone = job.status === 'succeeded';
        updateMsg(workId, (m) => {
          if (m.kind !== 'work') return m;
          return {
            ...m,
            steps: steps.map((s, i) => ({ ...s, done: isDone ? true : i < steps.length - 1 })),
          };
        });
        if (job.status === 'succeeded') {
          updateMsg(workId, (m) => (m.kind === 'work' ? { ...m, done: true, title: '开发完成' } : m));
          const result: DevJobResult = job.result || { plugin_id: job.plugin_id || specMsg.spec.plugin_id };
          pushMsg({ kind: 'delivery', jobId: job_id, result });
          toast('插件开发完成');
          void loadJobs();
          break;
        }
        if (job.status === 'failed') {
          updateMsg(workId, (m) => (m.kind === 'work' ? { ...m, done: true, title: '开发失败' } : m));
          pushMsg({ kind: 'error', text: `开发失败：${job.error || 'Agent 未完成开发'}` });
          void loadJobs();
          break;
        }
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      updateMsg(workId, (m) => (m.kind === 'work' ? { ...m, done: true, title: '启动开发失败' } : m));
      pushMsg({ kind: 'error', text: `启动开发失败：${msg}` });
      toast('启动开发失败，请稍后重试');
    } finally {
      confirmingRef.current = false;
    }
  }, [pushMsg, updateMsg, toast, loadJobs]);

  const handleSend = useCallback(() => {
    const trimmed = input.trim();
    if (!trimmed) { toast('先输入需求描述'); return; }
    const base = supplementBaseRef.current;
    const supplement = trimmed.replace(/^再补充一点[:：]\s*/, '').trim();
    if (base && !supplement) { toast('请补充修改内容'); return; }
    supplementBaseRef.current = null;
    setInput('');
    if (base) {
      const combined = `${base}\n\n补充要求：${supplement}`;
      void startDemo('custom', combined, `补充要求：${supplement}`);
    } else {
      void startDemo('custom', trimmed);
    }
  }, [input, startDemo, toast]);

  const handleEditSpec = useCallback((requirement: string) => {
    supplementBaseRef.current = requirement;
    setInput('再补充一点：');
    inputRef.current?.focus();
    toast('可以继续补充需求');
  }, [toast]);

  const handleInstall = useCallback((id: string) => {
    setPlugins((prev) => prev.map((p) => (p.id === id ? { ...p, installed: true } : p)));
    const target = plugins.find((p) => p.id === id);
    toast(`已安装 ${target?.name || id}（演示：仅标记状态）`);
  }, [plugins, toast]);

  const handleDownloadJob = useCallback(async (job: DevJobSummary) => {
    try {
      if (job.example && job.plugin_id) {
        await downloadExamplePackage(job.plugin_id);
      } else {
        await downloadJobPackage(job.id, job.package?.filename || `${job.plugin_id || 'plugin'}.zip`);
      }
      toast('插件包已开始下载');
    } catch (err) {
      toast(err instanceof Error ? err.message : '下载失败');
    }
  }, [toast]);

  const filteredPlugins = useMemo(() => {
    const q = marketQuery.trim().toLowerCase();
    return plugins.filter((p) => {
      if (marketCat !== '全部' && p.cat !== marketCat) return false;
      if (!q) return true;
      return `${p.name} ${p.id} ${p.desc} ${p.tags.join(' ')}`.toLowerCase().includes(q);
    });
  }, [plugins, marketCat, marketQuery]);

  const installedPlugins = useMemo(() => plugins.filter((p) => p.installed), [plugins]);

  const headerTitle = tab === 'dev' ? '在线插件开发' : tab === 'market' ? '插件中心' : '我的插件';

  if (!canAccess) {
    return (
      <div className="pc-denied">
        <div className="pc-denied__card">
          <b>暂无权限</b>
          <p>USP 插件中心当前仅对部门内部开放。</p>
          <button type="button" className="pc-btn pc-btn--primary" onClick={() => navigate('/admin')}>返回后台管理</button>
        </div>
      </div>
    );
  }

  return (
    <div className="pc-shell">
      <div className="pc-root">
        <header className="pc-header">
          <button type="button" className="pc-icon-btn" aria-label="返回后台管理" onClick={() => navigate('/admin/entries')}>
            <IconBack />
          </button>
          <div className="pc-header__title">{headerTitle}</div>
          <div className="pc-header__actions">
            {tab === 'dev' && (
              <>
                <button type="button" className="pc-icon-btn" title="历史会话" aria-label="历史会话" onClick={() => setSheetOpen(true)}>
                  <IconHistory />
                </button>
                <button type="button" className="pc-icon-btn" title="新会话" aria-label="新会话" onClick={() => { setTab('dev'); toast('新会话已创建'); }}>
                  <IconPlus />
                </button>
              </>
            )}
          </div>
        </header>

        {/* ================= Tab 1：在线插件开发 ================= */}
        <main className="pc-content" hidden={tab !== 'dev'}>
          <div className="pc-context-bar">
            <span className="pc-ctx-chip pc-ctx-chip--blue">项目 YHJFWQ82</span>
            <span className="pc-ctx-chip">USP 2.11.2</span>
            <span className="pc-ctx-chip">接口文档 V2.5 + 编排版</span>
            <span className="pc-ctx-chip">Skill v0.2.0</span>
          </div>
          <div className="pc-chat" ref={chatRef}>
            <div className="pc-msg pc-msg--agent">
              <span className="pc-avatar pc-avatar--agent">✦</span>
              <div className="pc-bubble">
                <p>你好，我是<b>插件开发 Agent</b>。告诉我你想做的插件，我来查接口、生成代码并跑校验。</p>
                <p className="pc-muted">也可以从工单或已有插件开始：</p>
                <div className="pc-quick-grid">
                  {QUICK_PROMPTS.map((q) => (
                    <button key={q.kind} type="button" className="pc-quick" disabled={running || demoStarted}
                      onClick={() => void startDemo(q.kind)}>
                      {q.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {messages.map((msg) => {
              if (msg.kind === 'user') {
                return (
                  <div key={msg.id} className="pc-msg pc-msg--user">
                    <span className="pc-avatar pc-avatar--user">我</span>
                    <div className="pc-bubble">{msg.text}</div>
                  </div>
                );
              }
              if (msg.kind === 'work') {
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-work-card">
                      <div className={`pc-work-title${msg.done ? ' is-done' : ''}`}>
                        {!msg.done && <span className="pc-spin" />}
                        <span>{msg.title}</span>
                      </div>
                      <div>
                        {msg.steps.map((s, i) => (
                          <div key={i} className={`pc-tool-step${s.done ? ' is-done' : ' is-running'}`}>
                            <span className="pc-step-ico">{s.done ? <IconCheck /> : <span className="pc-dot" />}</span>
                            <span>{s.text}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                );
              }
              if (msg.kind === 'error') {
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-bubble pc-error-bubble">{msg.text}</div>
                  </div>
                );
              }
              if (msg.kind === 'spec') {
                const spec = msg.spec;
                const details = spec.interface_details?.length
                  ? spec.interface_details.map((d) => d.id)
                  : spec.interfaces;
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-spec-card">
                      <div className="pc-spec-head">
                        <b>需求规格卡 · {spec.name}</b>
                        <span className={`pc-spec-status${msg.confirmed ? ' is-ok' : ''}`}>{msg.confirmed ? '已确认' : '待确认'}</span>
                      </div>
                      <div className="pc-spec-body">
                        <div className="pc-spec-row"><span className="pc-k">插件 ID</span><span className="pc-v"><code>{spec.plugin_id}</code> · {spec.summary}</span></div>
                        <div className="pc-spec-row">
                          <span className="pc-k">依赖接口</span>
                          <span className="pc-v pc-iface-chips">
                            {details.map((id) => <span key={id} className="pc-iface-chip">{id}</span>)}
                          </span>
                        </div>
                        <div className="pc-spec-row"><span className="pc-k">配置项</span><span className="pc-v">{spec.config_items.join('、')}</span></div>
                        <div className="pc-spec-row"><span className="pc-k">幂等规则</span><span className="pc-v">{spec.idempotency}</span></div>
                        <div className="pc-spec-row"><span className="pc-k">验收场景</span><span className="pc-v">{spec.acceptance}</span></div>
                        <div className="pc-spec-row"><span className="pc-k">假设/边界</span><span className="pc-v">{spec.assumptions}</span></div>
                        {spec.llm_used === false && (
                          <div className="pc-spec-row"><span className="pc-k">说明</span><span className="pc-v">LLM 未返回结果，规格按接口目录检索生成（回退）</span></div>
                        )}
                      </div>
                      <div className="pc-spec-actions">
                        <button type="button" className="pc-btn pc-btn--primary" disabled={msg.confirmed} onClick={() => void develop(msg)}>
                          {msg.confirmed ? '开发中…' : '确认开发'}
                        </button>
                        <button type="button" className="pc-btn pc-btn--ghost" disabled={msg.confirmed} onClick={() => handleEditSpec(msg.requirement)}>修改需求</button>
                      </div>
                    </div>
                  </div>
                );
              }
              if (msg.kind === 'delivery') {
                const r = msg.result;
                const ifaces = (r.interfaces || []).map((i) => i.id).filter(Boolean);
                const pkg = r.package || {};
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-delivery-card">
                      <div className="pc-delivery-head">
                        <span className="pc-ok-badge"><IconCheck /></span>
                        <div>
                          <b>{r.plugin_id} {r.version ? `v${r.version}` : ''} 开发完成</b>
                          <span>校验 + MCP 冒烟通过，可下载插件包</span>
                        </div>
                      </div>
                      <div className="pc-delivery-body">
                        <div className="pc-kv-line">
                          <span className={`pc-tag ${r.validation?.ok ? 'pc-tag--green' : 'pc-tag--rose'}`}>{r.validation?.ok ? '✓' : '✗'} check_plugin</span>
                          <span className={`pc-tag ${r.smoke?.ok ? 'pc-tag--green' : 'pc-tag--rose'}`}>{r.smoke?.ok ? '✓' : '✗'} MCP 冒烟</span>
                          <span className="pc-tag">{ifaces.length} 个接口</span>
                          {r.skill_version && <span className="pc-tag">Skill v{r.skill_version}</span>}
                        </div>
                        {ifaces.length > 0 && (
                          <div className="pc-iface-chips">{ifaces.map((id) => <span key={id} className="pc-iface-chip">{id}</span>)}</div>
                        )}
                        <div className="pc-kv-line">
                          交付物：<b>{pkg.filename || '插件包'}</b>
                          {pkg.bytes ? `（${Math.max(1, Math.round(pkg.bytes / 1024))} KB）` : ''}
                          {r.steps ? ` · ${r.steps} 步生成` : ''}
                        </div>
                        <div className="pc-spec-actions pc-spec-actions--inline">
                          <button type="button" className="pc-btn pc-btn--primary" onClick={() => void handleDownloadJob({ id: msg.jobId, status: 'succeeded', requirement: '', created_at: '', updated_at: '', package: pkg, plugin_id: r.plugin_id })}>
                            下载插件包
                          </button>
                          <button type="button" className="pc-btn pc-btn--ghost" onClick={() => downloadJobReport(msg.jobId, `${r.plugin_id}-delivery_report.json`).catch((e) => toast(String(e?.message || e)))}>
                            交付报告
                          </button>
                          <button type="button" className="pc-btn pc-btn--ghost" onClick={() => toast('演示环境未接现场插件中心，请下载插件包后导入')}>
                            安装到当前环境
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              }
              return null;
            })}
          </div>
        </main>

        {/* 输入栏（仅在线插件开发） */}
        <div className="pc-composer" hidden={tab !== 'dev'}>
          <div className="pc-composer__inner">
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              placeholder="描述你想做的插件需求，或点上方「引用工单开发」"
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); }
              }}
            />
            <button type="button" className="pc-send-btn" aria-label="发送" disabled={running} onClick={handleSend}>
              <IconSend />
            </button>
          </div>
        </div>

        {/* ================= Tab 2：插件中心（市场） ================= */}
        <main className="pc-content" hidden={tab !== 'market'}>
          <div className="pc-search-box">
            <IconSearch />
            <input value={marketQuery} placeholder="搜索插件、能力或接口" onChange={(e) => setMarketQuery(e.target.value)} />
          </div>
          <div className="pc-chips-row">
            {(['全部', '编排', '适配', '只读'] as MarketCat[]).map((cat) => (
              <button key={cat} type="button" className={`pc-filter-chip${marketCat === cat ? ' is-on' : ''}`} onClick={() => setMarketCat(cat)}>
                {cat}
              </button>
            ))}
          </div>
          <button type="button" className="pc-ai-banner" onClick={() => setTab('dev')}>
            <span className="pc-ai-ico"><IconSpread /></span>
            <span className="pc-ai-text"><b>没找到合适的插件？</b><span>用 AI 生成一个，校验通过后可下载插件包</span></span>
            <span className="pc-ai-arrow">去生成 →</span>
          </button>
          <div className="pc-plugin-list">
            {catalogLoading && plugins.length === 0 && <div className="pc-empty-hint">正在加载插件目录…</div>}
            {catalogError && plugins.length === 0 && (
              <div className="pc-empty-hint">
                加载插件目录失败：{catalogError}
                <div style={{ marginTop: 8 }}>
                  <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => void loadCatalog()}>重试</button>
                </div>
              </div>
            )}
            {!catalogLoading && !catalogError && filteredPlugins.length === 0 && (
              <div className="pc-empty-hint">没有找到匹配的插件，试试上方「用 AI 生成一个」</div>
            )}
            {filteredPlugins.map((p) => (
              <div key={p.id} className="pc-plugin-card">
                <div className="pc-plugin-top">
                  <span className={`pc-plugin-ico pc-color-${p.color}`}>{PLUGIN_ICONS[p.icon] || <IconTransfer />}</span>
                  <div className="pc-plugin-info">
                    <div className="pc-plugin-name-row">
                      <b>{p.name}</b>
                      <span className="pc-plugin-id">{p.id}</span>
                      <span className="pc-tag pc-tag--gray">v{p.version}</span>
                      {p.destructive && <span className="pc-tag pc-tag--rose">破坏性</span>}
                    </div>
                    <div className="pc-plugin-desc">{p.desc}</div>
                  </div>
                </div>
                <div className="pc-plugin-foot">
                  {p.tags.map((t) => <span key={t} className="pc-tag">{t}</span>)}
                  <span className="pc-spacer" />
                  {p.installed ? (
                    <>
                      <span className="pc-tag pc-tag--green">已安装</span>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('演示环境未接现场插件中心工作台')}>工作台</button>
                    </>
                  ) : (
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--primary" onClick={() => handleInstall(p.id)}>安装</button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </main>

        {/* ================= Tab 3：我的插件 ================= */}
        <main className="pc-content" hidden={tab !== 'mine'}>
          <div className="pc-segmented">
            <button type="button" className={mineSeg === 'dev' ? 'is-on' : ''} onClick={() => setMineSeg('dev')}>我开发的</button>
            <button type="button" className={mineSeg === 'installed' ? 'is-on' : ''} onClick={() => setMineSeg('installed')}>已安装</button>
          </div>
          <div className="pc-mine-list">
            {mineSeg === 'dev' && (
              <>
                {jobsLoading && jobs.length === 0 && <div className="pc-empty-hint">正在加载开发记录…</div>}
                {jobsError && jobs.length === 0 && (
                  <div className="pc-empty-hint">
                    加载开发记录失败：{jobsError}
                    <div style={{ marginTop: 8 }}>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => void loadJobs()}>重试</button>
                    </div>
                  </div>
                )}
                {!jobsLoading && !jobsError && jobs.length === 0 && (
                  <div className="pc-empty-hint">还没有开发记录，去「在线插件开发」描述一个需求试试吧</div>
                )}
                {jobs.map((job) => {
                  const ok = job.status === 'succeeded';
                  const failed = job.status === 'failed';
                  return (
                    <div key={job.id} className="pc-mine-card">
                      <div className="pc-mine-top">
                        <span className={`pc-plugin-ico ${failed ? 'pc-color-rose' : ok ? 'pc-color-blue' : 'pc-color-sky'}`}><IconTransfer /></span>
                        <div className="pc-mine-title">
                          <div className="pc-row">
                            <b>{job.name || job.plugin_id || '插件开发任务'}</b>
                            {job.plugin_id && <span className="pc-plugin-id">{job.plugin_id}</span>}
                            <span className={`pc-tag ${failed ? 'pc-tag--rose' : ok ? 'pc-tag--green' : 'pc-tag--amber'}`}>
                              {failed ? '失败' : ok ? '已完成' : '开发中'}
                            </span>
                            {job.example && <span className="pc-tag pc-tag--gray">内置示例</span>}
                          </div>
                          <div className="pc-mine-meta">
                            {job.version ? `v${job.version} · ` : ''}{job.example ? 'plugin_agent/examples' : '在线插件开发'} · {fmtTime(job.created_at)}
                          </div>
                        </div>
                      </div>
                      {job.requirement && <div className="pc-mine-note">{job.requirement}</div>}
                      {failed && job.error && <div className="pc-mine-note">{job.error}</div>}
                      <div className="pc-mine-actions">
                        {ok && (
                          <button type="button" className="pc-btn pc-btn--sm pc-btn--primary" onClick={() => void handleDownloadJob(job)}>
                            下载插件包
                          </button>
                        )}
                        {ok && !job.example && (
                          <button
                            type="button"
                            className="pc-btn pc-btn--sm pc-btn--ghost"
                            onClick={() => downloadJobReport(job.id, `${job.plugin_id || 'plugin'}-delivery_report.json`).catch((e) => toast(String(e?.message || e)))}
                          >
                            交付报告
                          </button>
                        )}
                        {!ok && !failed && (
                          <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => void loadJobs()}>刷新进度</button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </>
            )}
            {mineSeg === 'installed' && (
              <>
                {installedPlugins.length === 0 && (
                  <div className="pc-empty-hint">暂无已安装插件（演示：可在「插件中心」点安装）</div>
                )}
                {installedPlugins.map((p) => (
                  <div key={p.id} className="pc-mine-card">
                    <div className="pc-mine-top">
                      <span className={`pc-plugin-ico pc-color-${p.color}`}>{PLUGIN_ICONS[p.icon] || <IconTransfer />}</span>
                      <div className="pc-mine-title">
                        <div className="pc-row"><b>{p.name}</b><span className="pc-plugin-id">{p.id}</span><span className="pc-tag pc-tag--green">运行中</span></div>
                        <div className="pc-mine-meta">v{p.version} · 项目 YHJFWQ82</div>
                      </div>
                    </div>
                    <div className="pc-mine-actions">
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('演示环境未接现场插件中心日志')}>日志</button>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('演示环境未接现场插件中心停启')}>停止</button>
                    </div>
                  </div>
                ))}
              </>
            )}
          </div>
        </main>

        {/* 底部三 Tab */}
        <nav className="pc-bottom-nav">
          <div className="pc-bottom-nav__items">
            <button type="button" className={`pc-bottom-nav__item${tab === 'dev' ? ' is-active' : ''}`} onClick={() => setTab('dev')}>
              <span className="pc-bottom-nav__icon"><IconChatTab /></span>
              <span className="pc-bottom-nav__label">在线插件开发</span>
            </button>
            <button type="button" className={`pc-bottom-nav__item${tab === 'market' ? ' is-active' : ''}`} onClick={() => setTab('market')}>
              <span className="pc-bottom-nav__icon"><IconStoreTab /></span>
              <span className="pc-bottom-nav__label">插件中心</span>
            </button>
            <button type="button" className={`pc-bottom-nav__item${tab === 'mine' ? ' is-active' : ''}`} onClick={() => setTab('mine')}>
              <span className="pc-bottom-nav__icon"><IconBoxTab /></span>
              <span className="pc-bottom-nav__label">我的插件</span>
            </button>
          </div>
        </nav>

        {/* 会话记录弹层 */}
        {sheetOpen && (
          <div className="pc-sheet-mask" onClick={() => setSheetOpen(false)}>
            <div className="pc-sheet" onClick={(e) => e.stopPropagation()}>
              <div className="pc-sheet-head">
                <b>会话记录</b>
                <button type="button" className="pc-icon-btn" aria-label="关闭" onClick={() => setSheetOpen(false)}><IconX /></button>
              </div>
              <div className="pc-empty-hint">演示版暂未保存历史会话；开发完成的任务可在「我的插件」查看</div>
            </div>
          </div>
        )}

        {/* 引用工单选择器 */}
        {ticketPickerOpen && (
          <div className="pc-sheet-mask" onClick={() => setTicketPickerOpen(false)}>
            <div className="pc-sheet pc-ticket-sheet" onClick={(e) => e.stopPropagation()}>
              <div className="pc-sheet-head">
                <b>引用工单开发</b>
                <button type="button" className="pc-icon-btn" aria-label="关闭工单选择器" onClick={() => setTicketPickerOpen(false)}><IconX /></button>
              </div>
              <div className="pc-ticket-sheet__sub">选择我提过或负责的工单，带上工单标题、描述和最近讨论生成需求规格</div>
              <div className="pc-search-box pc-ticket-sheet__search">
                <IconSearch />
                <input
                  value={ticketQuery}
                  placeholder="搜索工单号或标题"
                  aria-label="搜索工单"
                  onChange={(e) => setTicketQuery(e.target.value)}
                />
              </div>
              <div className="pc-ticket-list">
                {ticketLoading && ticketItems.length === 0 ? (
                  <div className="pc-empty-hint">正在加载工单…</div>
                ) : ticketError && ticketItems.length === 0 ? (
                  <div className="pc-empty-hint">
                    工单加载失败：{ticketError}
                    <div style={{ marginTop: 8 }}>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => setTicketReload((n) => n + 1)}>重试</button>
                    </div>
                  </div>
                ) : ticketItems.length === 0 ? (
                  <div className="pc-empty-hint">{ticketQuery.trim() ? '没有匹配的工单' : '还没有我提过或负责的工单'}</div>
                ) : (
                  ticketItems.map((ticket) => (
                    <button
                      key={ticket.id}
                      type="button"
                      className="pc-ticket-item"
                      disabled={running}
                      onClick={() => void handlePickTicket(ticket)}
                    >
                      <div className="pc-ticket-item__head">
                        <span className="pc-ticket-item__id">#{ticket.id}</span>
                        <span className="pc-ticket-item__title">{ticket.title || '（无标题）'}</span>
                      </div>
                      <div className="pc-ticket-item__meta">
                        <span>{STATUS_DISPLAY_MAP[ticket.status] || ticket.status || '—'}</span>
                        {ticket.type && <span>{TICKET_TYPE_DISPLAY_MAP[ticket.type] || ticket.type}</span>}
                        {ticket.project && <span>{ticket.project}</span>}
                        {ticket.assigned_to_name && <span>处理人：{ticket.assigned_to_name}</span>}
                      </div>
                    </button>
                  ))
                )}
              </div>
              <div className="pc-ticket-sheet__foot">只显示我提过或负责的工单 · 选中后自动读取工单详情并进入需求分析</div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
