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
  fetchPluginVersions,
  listPluginTickets,
  startPluginDevelop,
  type DevJobEvent,
  type DevJobResult,
  type DevJobSummary,
  type PluginCatalogItem,
  type PluginSpec,
  type PluginTicket,
  type PluginVersionInfo,
  type VerificationEnvInfo,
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
const IconTicket = () => <SvgIcon size={16}><path d="M3 9V7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2a2 2 0 0 0 0-4Z" /><path d="M9 5v14" /></SvgIcon>;
const IconChevronDown = () => <SvgIcon size={15}><path d="m6 9 6 6 6-6" /></SvgIcon>;
const IconChevronRight = () => <SvgIcon size={15}><path d="m9 6 6 6-6 6" /></SvgIcon>;
const IconShield = () => <SvgIcon size={14}><path d="M12 3 5 6v5c0 4.4 2.9 8.4 7 10 4.1-1.6 7-5.6 7-10V6l-7-3Z" /><path d="m9 12 2 2 4-4" /></SvgIcon>;

const PLUGIN_ICONS: Record<PluginCatalogItem['icon'], ReactNode> = {
  log: <IconLog />, power: <IconPower />, wave: <IconWave />,
  move: <IconMove />, lift: <IconLift />, transfer: <IconTransfer />,
};

/* ---------- 对话消息模型 ---------- */
interface WorkStep { text: ReactNode; done: boolean }
type ChatMsg =
  | { id: number; kind: 'user'; text: string }
  | { id: number; kind: 'ticket_ref'; ticket: PluginTicket; supplement?: string }
  | { id: number; kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { id: number; kind: 'spec'; spec: PluginSpec; requirement: string; confirmed: boolean }
  | { id: number; kind: 'delivery'; jobId: string; result: DevJobResult }
  | { id: number; kind: 'error'; text: string };

type ChatMsgInput =
  | { kind: 'user'; text: string }
  | { kind: 'ticket_ref'; ticket: PluginTicket; supplement?: string }
  | { kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { kind: 'spec'; spec: PluginSpec; requirement: string; confirmed: boolean }
  | { kind: 'delivery'; jobId: string; result: DevJobResult }
  | { kind: 'error'; text: string };

const QUICK_PROMPTS: { kind: 'tos' | 'clone'; label: string }[] = [
  { kind: 'tos', label: '空满触发搬运（示例）' },
  { kind: 'clone', label: '从已有插件改版（示例）' },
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
  const [attachedTicket, setAttachedTicket] = useState<PluginTicket | null>(null);
  const [versions, setVersions] = useState<PluginVersionInfo[]>([]);
  const [defaultVersion, setDefaultVersion] = useState('');
  const [verificationEnv, setVerificationEnv] = useState<VerificationEnvInfo | null>(null);
  const [uspVersion, setUspVersion] = useState('');
  const [versionSheetOpen, setVersionSheetOpen] = useState(false);
  const ticketReqSeq = useRef(0);
  const supplementBaseRef = useRef<string | null>(null);
  const supplementVersionRef = useRef<string | null>(null);
  const msgSeq = useRef(0);
  const runningRef = useRef(false);
  const confirmingRef = useRef(false);
  const aliveRef = useRef(true);
  const chatRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLElement | null>(null);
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
    const scroller = contentRef.current || chatRef.current;
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }, [messages, messages.length]);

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
    let cancelled = false;
    fetchPluginVersions()
      .then((data) => {
        if (cancelled || !aliveRef.current) return;
        const items = data.items || [];
        setVersions(items);
        const def = data.default_version || items.find((item) => item.is_default)?.version || items[0]?.version || '';
        setDefaultVersion(def);
        setVerificationEnv(data.verification_env || null);
        setUspVersion((prev) => prev || def);
      })
      .catch(() => {
        if (cancelled || !aliveRef.current) return;
        const fallback: PluginVersionInfo[] = [{
          version: '2.11.4', label: '验证环境版本', is_verification_env: true, is_default: true,
          interfaces: 588, modules: [],
        }];
        setVersions(fallback);
        setDefaultVersion('2.11.4');
        setUspVersion((prev) => prev || '2.11.4');
      });
    return () => { cancelled = true; };
  }, []);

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
    userMessage: ChatMsgInput;
    initialStep: string;
    postLoadStep?: string;
    version: string;
    loadRequirement: () => Promise<string>;
  }) => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning(true);
    setDemoStarted(true);
    try {
      setTab('dev');
      pushMsg(source.userMessage);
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
        const spec = await analyzeRequirement(req, source.version);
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

  const startDemo = useCallback(async (kind: 'tos' | 'clone' | 'custom', customText?: string, displayText?: string, versionOverride?: string) => {
    supplementBaseRef.current = null;
    supplementVersionRef.current = null;
    const req = requirementFor(kind, customText);
    await runSpecFlow({
      userMessage: { kind: 'user', text: displayText ?? req },
      initialStep: '调用 LLM 检索接口目录并生成需求规格…',
      version: versionOverride || uspVersion,
      loadRequirement: async () => req,
    });
  }, [runSpecFlow, uspVersion]);

  const handlePickTicket = useCallback((ticket: PluginTicket) => {
    if (runningRef.current) return;
    setAttachedTicket(ticket);
    setTicketPickerOpen(false);
    setInput('');
    supplementBaseRef.current = null;
    supplementVersionRef.current = null;
    inputRef.current?.focus();
    toast(`已引用工单 #${ticket.id}，可补充说明后发送`);
  }, [toast]);

  const develop = useCallback(async (specMsg: { id: number; requirement: string; spec: PluginSpec }) => {
    if (confirmingRef.current) return;
    confirmingRef.current = true;
    updateMsg(specMsg.id, (m) => (m.kind === 'spec' ? { ...m, confirmed: true } : m));
    const workId = pushMsg({ kind: 'work', title: '正在开发…', done: false, steps: [{ text: '启动插件开发 Agent…', done: false }] });
    try {
      const version = specMsg.spec.usp_version || uspVersion;
      const { job_id } = await startPluginDevelop(specMsg.requirement, specMsg.spec, version);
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
          const result: DevJobResult = job.result || {
            plugin_id: job.plugin_id || specMsg.spec.plugin_id,
            usp_version: specMsg.spec.usp_version || version,
          };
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
  }, [pushMsg, updateMsg, toast, loadJobs, uspVersion]);

  const handleSend = useCallback(() => {
    const trimmed = input.trim();
    const ticket = attachedTicket;
    const base = supplementBaseRef.current;
    if (!ticket && !trimmed && !base) { toast('描述插件需求，或点「引用工单」选择一张工单'); return; }
    const supplement = trimmed.replace(/^再补充一点[:：]\s*/, '').trim();
    if (base) {
      if (!supplement) { toast('请补充修改内容'); return; }
      const baseVersion = supplementVersionRef.current || uspVersion;
      supplementBaseRef.current = null;
      supplementVersionRef.current = null;
      setInput('');
      const combined = `${base}\n\n补充要求：${supplement}`;
      void startDemo('custom', combined, `补充要求：${supplement}`, baseVersion);
      return;
    }
    if (ticket) {
      setAttachedTicket(null);
      setInput('');
      supplementBaseRef.current = null;
      supplementVersionRef.current = null;
      void runSpecFlow({
        userMessage: { kind: 'ticket_ref', ticket, supplement: supplement || undefined },
        initialStep: `读取工单 #${ticket.id} 详情…`,
        postLoadStep: '调用 LLM 检索接口目录并生成需求规格…',
        version: uspVersion,
        loadRequirement: async () => {
          const detail = await fetchPluginTicketDetail(ticket.id);
          const baseReq = buildTicketRequirement(detail, ticket.title);
          return supplement ? `${baseReq}\n\n补充要求：${supplement}` : baseReq;
        },
      });
      return;
    }
    supplementBaseRef.current = null;
    supplementVersionRef.current = null;
    setInput('');
    void startDemo('custom', trimmed);
  }, [input, attachedTicket, startDemo, runSpecFlow, toast, uspVersion]);

  const handleEditSpec = useCallback((requirement: string, version?: string) => {
    supplementBaseRef.current = requirement;
    supplementVersionRef.current = version || uspVersion;
    setInput('再补充一点：');
    inputRef.current?.focus();
    toast('可以继续补充需求');
  }, [toast, uspVersion]);

  const openTicketPicker = useCallback(() => {
    if (runningRef.current) return;
    setTicketPickerOpen(true);
  }, []);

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
  const selectedVersionInfo = useMemo(
    () => versions.find((item) => item.version === uspVersion) || null,
    [versions, uspVersion],
  );
  const envVersion = verificationEnv?.usp_version || (selectedVersionInfo?.is_verification_env ? uspVersion : '') || defaultVersion || '2.11.4';
  const isEnvVersion = Boolean(uspVersion) && (uspVersion === envVersion || Boolean(selectedVersionInfo?.is_verification_env));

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
                <button type="button" className="pc-icon-btn" title="新会话" aria-label="新会话" onClick={() => {
                  setTab('dev'); setMessages([]); setInput(''); setAttachedTicket(null);
                  supplementBaseRef.current = null; supplementVersionRef.current = null;
                  setDemoStarted(false); toast('新会话已创建');
                }}>
                  <IconPlus />
                </button>
              </>
            )}
          </div>
        </header>

        {/* ================= Tab 1：在线插件开发 ================= */}
        <main className="pc-content" hidden={tab !== 'dev'} ref={contentRef}>
          <div className="pc-context-card">
            <button
              type="button"
              className="pc-version-trigger"
              disabled={running}
              aria-label="切换目标 USP 版本"
              onClick={() => setVersionSheetOpen(true)}
            >
              <span className={`pc-env-dot${isEnvVersion ? ' is-env' : ' is-site'}`} />
              <span className="pc-version-trigger__main">
                <span className="pc-version-trigger__kicker">目标 USP 版本</span>
                <b>USP {uspVersion || '…'}</b>
              </span>
              <span className={`pc-version-trigger__label${isEnvVersion ? ' is-env' : ''}`}>
                {selectedVersionInfo?.label || (isEnvVersion ? '验证环境版本' : '现场版本')}
              </span>
              <IconChevronDown />
            </button>
            <div className="pc-context-meta">
              <span>接口目录 {selectedVersionInfo?.interfaces ?? '—'} 个 · {selectedVersionInfo?.modules.length || '—'} 个模块</span>
              <span className={`pc-env-state${verificationEnv?.configured === false ? ' is-warn' : ''}`}>
                <IconShield /> 验证环境 {envVersion}{verificationEnv?.configured === false ? ' · 待配置' : ''}
              </span>
              <span>Skill v0.4.0</span>
            </div>
            {!isEnvVersion && (
              <div className="pc-version-note">
                按现场版本 USP {uspVersion} 的接口目录生成；交付前会用 USP {envVersion} 验证环境做连通/版本校验，并在报告中标注版本差异。
              </div>
            )}
          </div>
          <div className="pc-chat" ref={chatRef}>
            <div className="pc-msg pc-msg--agent">
              <span className="pc-avatar pc-avatar--agent">✦</span>
              <div className="pc-bubble">
                <p>你好，我是<b>插件开发 Agent</b>。告诉我你想做的插件，我会按所选 USP 版本查接口、生成代码、跑 Mock 冒烟，并到验证环境完成验证。</p>
                <button type="button" className="pc-ticket-cta" disabled={running} onClick={openTicketPicker}>
                  <span className="pc-ticket-cta__icon"><IconTicket /></span>
                  <span className="pc-ticket-cta__body">
                    <b>引用工单开发</b>
                    <span>从工单列表选择一张单，自动带入标题、描述和讨论，还可补充要求</span>
                  </span>
                  <span className="pc-ticket-cta__arrow"><IconChevronRight /></span>
                </button>
                <div className="pc-quick-row">
                  <span className="pc-quick-row__label">没有工单？试试示例：</span>
                  {QUICK_PROMPTS.map((q) => (
                    <button key={q.kind} type="button" className="pc-quick-chip" disabled={running || demoStarted}
                      onClick={() => void startDemo(q.kind)}>
                      {q.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {messages.map((msg) => {
              if (msg.kind === 'ticket_ref') {
                const ticket = msg.ticket;
                return (
                  <div key={msg.id} className="pc-msg pc-msg--user">
                    <span className="pc-avatar pc-avatar--user">我</span>
                    <div className="pc-ticket-bubble">
                      <div className="pc-ticket-bubble__head">
                        <span className="pc-ticket-bubble__icon"><IconTicket /></span>
                        <div className="pc-ticket-bubble__title">
                          <span className="pc-ticket-bubble__kicker">引用工单</span>
                          <b>#{ticket.id} {ticket.title || '（无标题）'}</b>
                        </div>
                      </div>
                      <div className="pc-ticket-bubble__meta">
                        <span className="pc-ticket-bubble__status">{STATUS_DISPLAY_MAP[ticket.status] || ticket.status || '—'}</span>
                        {ticket.type && <span>{TICKET_TYPE_DISPLAY_MAP[ticket.type] || ticket.type}</span>}
                        {ticket.project && <span>{ticket.project}</span>}
                      </div>
                      {msg.supplement && (
                        <div className="pc-ticket-bubble__supplement">补充要求：{msg.supplement}</div>
                      )}
                    </div>
                  </div>
                );
              }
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
                          <span className="pc-k">目标版本</span>
                          <span className="pc-v"><span className="pc-iface-chip">USP {spec.usp_version || uspVersion}</span>{spec.catalog_version ? <span className="pc-muted"> · 接口目录 v{spec.catalog_version}</span> : null}</span>
                        </div>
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
                        <button type="button" className="pc-btn pc-btn--ghost" disabled={msg.confirmed} onClick={() => handleEditSpec(msg.requirement, spec.usp_version || uspVersion)}>修改需求</button>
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
                          <span>{r.verification_env?.ok ? '校验 + Mock 冒烟 + 环境验证通过，可下载插件包' : '校验 + Mock 冒烟通过，可下载插件包'}</span>
                        </div>
                      </div>
                      <div className="pc-delivery-body">
                        <div className="pc-kv-line">
                          <span className={`pc-tag ${r.validation?.ok ? 'pc-tag--green' : 'pc-tag--rose'}`}>{r.validation?.ok ? '✓' : '✗'} check_plugin</span>
                          <span className={`pc-tag ${r.smoke?.ok ? 'pc-tag--green' : 'pc-tag--rose'}`}>{r.smoke?.ok ? '✓' : '✗'} Mock 冒烟</span>
                          {r.verification_env && (
                            <span className={`pc-tag ${r.verification_env.ok ? (r.verification_env.version_match === false ? 'pc-tag--amber' : 'pc-tag--green') : 'pc-tag--rose'}`}>
                              {r.verification_env.ok ? '✓' : '✗'} 环境验证 {r.verification_env.env_version || ''}{r.verification_env.version_match === false ? '（版本差异）' : ''}
                            </span>
                          )}
                          <span className="pc-tag">{ifaces.length} 个接口</span>
                          {r.usp_version && <span className="pc-tag">USP {r.usp_version}</span>}
                          {r.skill_version && <span className="pc-tag">Skill v{r.skill_version}</span>}
                        </div>
                        {r.verification_env?.version_match === false && (
                          <div className="pc-kv-line">
                            验证环境 USP {r.verification_env.env_version} 与目标版本 USP {r.verification_env.target_version || r.usp_version} 不一致，已记录版本差异
                          </div>
                        )}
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
          {attachedTicket && (
            <div className="pc-attached-ticket">
              <span className="pc-attached-ticket__icon"><IconTicket /></span>
              <div className="pc-attached-ticket__body">
                <span className="pc-attached-ticket__kicker">已引用工单</span>
                <b>#{attachedTicket.id} {attachedTicket.title || '（无标题）'}</b>
              </div>
              <button
                type="button"
                className="pc-attached-ticket__remove"
                aria-label="取消引用工单"
                onClick={() => setAttachedTicket(null)}
              >
                <IconX />
              </button>
            </div>
          )}
          <div className="pc-composer__inner">
            <button
              type="button"
              className={`pc-composer-ticket-btn${attachedTicket ? ' is-on' : ''}`}
              aria-label="引用工单"
              disabled={running}
              onClick={openTicketPicker}
            >
              <IconTicket />
              <span>{attachedTicket ? `#${attachedTicket.id}` : '引用工单'}</span>
            </button>
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              placeholder={attachedTicket ? '补充说明（可选）；直接发送将按工单内容生成插件' : '描述你想做的插件需求，或点左侧「引用工单」'}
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

        {/* USP 版本选择器 */}
        {versionSheetOpen && (
          <div className="pc-sheet-mask" onClick={() => setVersionSheetOpen(false)}>
            <div className="pc-sheet pc-version-sheet" onClick={(e) => e.stopPropagation()}>
              <div className="pc-sheet-head">
                <b>选择目标 USP 版本</b>
                <button type="button" className="pc-icon-btn" aria-label="关闭版本选择器" onClick={() => setVersionSheetOpen(false)}><IconX /></button>
              </div>
              <div className="pc-version-sheet__sub">默认使用验证环境版本；如果项目现场是其他 USP 版本，可切换到现场版本生成插件。</div>
              <div className="pc-version-list">
                {versions.length === 0 ? (
                  <div className="pc-empty-hint">正在加载 USP 版本目录…</div>
                ) : versions.map((item) => {
                  const selected = item.version === uspVersion;
                  return (
                    <button
                      key={item.version}
                      type="button"
                      className={`pc-version-option${selected ? ' is-selected' : ''}`}
                      onClick={() => {
                        setUspVersion(item.version);
                        setVersionSheetOpen(false);
                        toast(`已切换目标版本 USP ${item.version}`);
                      }}
                    >
                      <div className="pc-version-option__top">
                        <b>USP {item.version}</b>
                        {item.is_verification_env && <span className="pc-tag pc-tag--green">验证环境版本</span>}
                        {item.is_default && !item.is_verification_env && <span className="pc-tag">默认</span>}
                        {selected && <span className="pc-tag pc-tag--blue">当前</span>}
                      </div>
                      <div className="pc-version-option__meta">
                        {item.interfaces} 个接口 · {item.modules.length} 个模块
                        {item.modules.length > 0 ? ` · ${item.modules.slice(0, 3).map((m) => m.name).join('、')}${item.modules.length > 3 ? '…' : ''}` : ''}
                      </div>
                      {item.note && <div className="pc-version-option__note">{item.note}</div>}
                      <span className="pc-version-option__check">{selected && <IconCheck />}</span>
                    </button>
                  );
                })}
              </div>
              <div className="pc-version-sheet__foot">
                验证环境：USP {envVersion} · {verificationEnv?.base_url || '—'}
              </div>
            </div>
          </div>
        )}

        {/* 引用工单选择器 */}
        {ticketPickerOpen && (
          <div className="pc-sheet-mask" onClick={() => setTicketPickerOpen(false)}>
            <div className="pc-sheet pc-ticket-sheet" onClick={(e) => e.stopPropagation()}>
              <div className="pc-sheet-head">
                <b><IconTicket /> 引用工单</b>
                <button type="button" className="pc-icon-btn" aria-label="关闭工单选择器" onClick={() => setTicketPickerOpen(false)}><IconX /></button>
              </div>
              <div className="pc-ticket-sheet__sub">选择我提过或负责的工单，自动带入标题、描述和最近讨论；选中后可在输入框继续补充要求</div>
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
                      onClick={() => handlePickTicket(ticket)}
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
              <div className="pc-ticket-sheet__foot">仅展示我提过或负责的工单 · 点选即附加到输入框</div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
