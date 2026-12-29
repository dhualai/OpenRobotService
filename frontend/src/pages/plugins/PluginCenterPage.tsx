import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { Toast } from 'tdesign-mobile-react';
import { useAuthStore } from '@/stores/auth';
import { PERM_PLUGIN_CENTER, canAccessPluginCenter } from '@/shared/constants/pluginCenter';
import './PluginCenterPage.css';

type Tab = 'dev' | 'market' | 'mine';
type MineSeg = 'dev' | 'installed';
type MarketCat = '全部' | '编排' | '适配' | '只读';

interface MarketPlugin {
  id: string;
  name: string;
  version: string;
  cat: Exclude<MarketCat, '全部'>;
  tags: string[];
  color: 'blue' | 'sky' | 'lilac' | 'mint' | 'rose';
  icon: 'log' | 'power' | 'wave' | 'move' | 'lift' | 'transfer';
  desc: string;
  installed: boolean;
  destructive?: boolean;
}

const INITIAL_PLUGINS: MarketPlugin[] = [
  {
    id: 'usp.log_viewer', name: '日志望远镜', version: '0.4.0', cat: '只读', tags: ['运维', '只读'], color: 'sky', icon: 'log',
    desc: 'supervisor 与各子平台业务日志实时查看、跨文件关键词搜索、上下文回放。纯只读。', installed: true,
  },
  {
    id: 'usp.robot_park', name: '一键停机', version: '0.2.0', cat: '编排', tags: ['编排', '设备控制'], color: 'rose', icon: 'power', destructive: true,
    desc: '把 base 的三个原子动作编排成场景动作：断接单 → 结束任务 → 机器人停止 → 轮询确认。', installed: false,
  },
  {
    id: 'usp.mqtt_scope', name: '报文望远镜', version: '0.2.0', cat: '只读', tags: ['MQTT', '只读'], color: 'sky', icon: 'wave',
    desc: '直连 broker 订阅适配器 topic，把 VDA5050 报文翻成可读字段：位置、电量、任务、动作状态。', installed: false,
  },
  {
    id: 'usp.order_sim', name: '方向下发器', version: '0.2.0', cat: '适配', tags: ['仿真', 'MQTT'], color: 'lilac', icon: 'move', destructive: true,
    desc: '选一台仿真车，模拟 base 下发 VDA5050 order 让车真的走一段；默认 dryRun，须显式确认。', installed: false,
  },
  {
    id: 'usp.elevator_access', name: '提升机接入', version: '0.2.0', cat: '适配', tags: ['设备', '外设'], color: 'mint', icon: 'lift', destructive: true,
    desc: '调外设平台接提升机：查状态、下发移层/开关门/复位，下发后轮询到位确认；超时只报 PARTIAL。', installed: false,
  },
];

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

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

const PLUGIN_ICONS: Record<MarketPlugin['icon'], ReactNode> = {
  log: <IconLog />, power: <IconPower />, wave: <IconWave />,
  move: <IconMove />, lift: <IconLift />, transfer: <IconTransfer />,
};

/* ---------- 对话消息模型 ---------- */
interface WorkStep { text: ReactNode; done: boolean }
type ChatMsg =
  | { id: number; kind: 'user'; text: string }
  | { id: number; kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { id: number; kind: 'spec'; confirmed: boolean }
  | { id: number; kind: 'delivery' };

type ChatMsgInput =
  | { kind: 'user'; text: string }
  | { kind: 'work'; title: string; done: boolean; steps: WorkStep[] }
  | { kind: 'spec'; confirmed: boolean }
  | { kind: 'delivery' };

const SPEC_INTERFACES = ['flow.storage.query', 'flow.task.query', 'flow.task.create'];

const QUICK_PROMPTS: { kind: 'ticket' | 'tos' | 'clone'; label: string }[] = [
  { kind: 'ticket', label: '引用工单开发' },
  { kind: 'tos', label: '空满触发搬运（TOS）' },
  { kind: 'clone', label: '从已有插件改版' },
];

function requirementFor(kind: 'ticket' | 'tos' | 'clone' | 'custom', input?: string): string {
  if (kind === 'custom') return input || '';
  if (kind === 'ticket') return '引用工单 #1234：牵引车完成送货后需要弹窗 + 滴滴声提醒，方便人工及时处理。';
  if (kind === 'clone') return '基于 usp.log_viewer 改一版：只看 ERROR/WARN，并支持按机器人编号过滤。';
  return '韩国 TOS 项目：两个起点两个终点，光电检测空满，任一起点有货且终点有空位时自动创建 pick→drop 搬运任务，不要重复下单。';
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
  const [hasDelivery, setHasDelivery] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const msgSeq = useRef(0);
  const runningRef = useRef(false);
  const confirmingRef = useRef(false);
  const aliveRef = useRef(true);
  const chatRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // ---------- 插件市场 / 我的插件 ----------
  const [plugins, setPlugins] = useState<MarketPlugin[]>(INITIAL_PLUGINS);
  const [marketQuery, setMarketQuery] = useState('');
  const [marketCat, setMarketCat] = useState<MarketCat>('全部');
  const [mineSeg, setMineSeg] = useState<MineSeg>('dev');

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

  const startDemo = useCallback(async (kind: 'ticket' | 'tos' | 'clone' | 'custom', customText?: string) => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning(true);
    setDemoStarted(true);
    try {
      setTab('dev');
      pushMsg({ kind: 'user', text: requirementFor(kind, customText) });

      const workId = pushMsg({ kind: 'work', title: '正在处理…', done: false, steps: [] });
      await sleep(450);
      if (!aliveRef.current) return;

      const steps: ReactNode[] = [
        <span key="s1">检索接口目录：命中 <code className="pc-mono">flow.storage.query</code> → <code className="pc-mono">flow.task.query</code> → <code className="pc-mono">flow.task.create</code></span>,
        <span key="s2">读取 Skill v0.2.0 与 UspPlugins 模板（MCP 插件进程契约）</span>,
        <span key="s3">生成需求规格（3 个接口 · 幂等策略 · 验收场景）</span>,
      ];
      for (const text of steps) {
        updateMsg(workId, (m) => m.kind === 'work' ? { ...m, steps: [...m.steps, { text, done: false }] } : m);
        await sleep(520);
        if (!aliveRef.current) return;
        updateMsg(workId, (m) => {
          if (m.kind !== 'work') return m;
          const next = m.steps.map((s, i) => (i === m.steps.length - 1 ? { ...s, done: true } : s));
          return { ...m, steps: next };
        });
      }
      updateMsg(workId, (m) => m.kind === 'work' ? { ...m, done: true, title: '处理完成 · 需要你确认' } : m);
      pushMsg({ kind: 'spec', confirmed: false });
    } finally {
      runningRef.current = false;
      if (aliveRef.current) setRunning(false);
    }
  }, [pushMsg, updateMsg]);

  const develop = useCallback(async (specId: number) => {
    if (confirmingRef.current) return;
    confirmingRef.current = true;
    updateMsg(specId, (m) => m.kind === 'spec' ? { ...m, confirmed: true } : m);
    try {
      const workId = pushMsg({ kind: 'work', title: '开发中…', done: false, steps: [] });
      const steps: ReactNode[] = [
        <span key="d1">生成脚手架：<code className="pc-mono">main.py</code> / <code className="pc-mono">manifest.json</code> / <code className="pc-mono">base_client.py</code> / <code className="pc-mono">tests/</code></span>,
        <span key="d2">静态校验：<code className="pc-mono">check_plugin.py</code>（manifest / PREFIX+TOOLS / 端口 / destructive）</span>,
        <span key="d3">MCP 冒烟：<code className="pc-mono">GET /health</code> → <code className="pc-mono">tools/list</code> → <code className="pc-mono">tools/call tos_sync</code></span>,
        <span key="d4">打包：<code className="pc-mono">usp.tos_transfer-0.1.0.usp-plugin</code></span>,
      ];
      await sleep(350);
      for (const text of steps) {
        updateMsg(workId, (m) => m.kind === 'work' ? { ...m, steps: [...m.steps, { text, done: false }] } : m);
        await sleep(620);
        if (!aliveRef.current) return;
        updateMsg(workId, (m) => {
          if (m.kind !== 'work') return m;
          const next = m.steps.map((s, i) => (i === m.steps.length - 1 ? { ...s, done: true } : s));
          return { ...m, steps: next };
        });
      }
      updateMsg(workId, (m) => m.kind === 'work' ? { ...m, done: true, title: '开发完成' } : m);
      pushMsg({ kind: 'delivery' });
      setHasDelivery(true);
    } finally {
      confirmingRef.current = false;
    }
  }, [pushMsg, updateMsg]);

  const handleSend = useCallback(() => {
    const text = input.trim();
    if (!text) { toast('先输入需求描述'); return; }
    setInput('');
    void startDemo('custom', text);
  }, [input, startDemo, toast]);

  const handleConfirm = useCallback((specId: number) => {
    void develop(specId);
  }, [develop]);

  const handleEditSpec = useCallback(() => {
    setInput('再补充一点：');
    inputRef.current?.focus();
    toast('可以继续补充需求（演示）');
  }, [toast]);

  const handleInstall = useCallback((id: string) => {
    setPlugins((prev) => prev.map((p) => (p.id === id ? { ...p, installed: true } : p)));
    const target = plugins.find((p) => p.id === id);
    toast(`已安装 ${target?.name || id}（演示）`);
  }, [plugins, toast]);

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
                <button type="button" className="pc-icon-btn" title="新会话" aria-label="新会话" onClick={() => { setTab('dev'); toast('新会话已创建（演示）'); }}>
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
                    <span className="pc-avatar pc-avatar--user">胡</span>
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
              if (msg.kind === 'spec') {
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-spec-card">
                      <div className="pc-spec-head">
                        <b>需求规格卡 · 待确认</b>
                        <span className={`pc-spec-status${msg.confirmed ? ' is-ok' : ''}`}>{msg.confirmed ? '已确认' : '待确认'}</span>
                      </div>
                      <div className="pc-spec-body">
                        <div className="pc-spec-row"><span className="pc-k">插件 ID</span><span className="pc-v"><code>usp.tos_transfer</code> · 空满触发搬运</span></div>
                        <div className="pc-spec-row"><span className="pc-k">项目绑定</span><span className="pc-v"><code>YHJFWQ82</code>（可留空）</span></div>
                        <div className="pc-spec-row"><span className="pc-k">插件形态</span><span className="pc-v">MCP 插件进程 · <code>PREFIX = tos</code> · 能力 <code>tos_status</code>（只读）/ <code>tos_sync</code>（destructive）</span></div>
                        <div className="pc-spec-row">
                          <span className="pc-k">依赖接口</span>
                          <span className="pc-v pc-iface-chips">
                            {SPEC_INTERFACES.map((id) => <span key={id} className="pc-iface-chip">{id}</span>)}
                          </span>
                        </div>
                        <div className="pc-spec-row"><span className="pc-k">配置项</span><span className="pc-v">起点库位、终点库位、轮询间隔、业务单号前缀（写入 <code>config.schema.json</code>）</span></div>
                        <div className="pc-spec-row"><span className="pc-k">幂等规则</span><span className="pc-v">确定性业务单号 id + 查询在途任务；同一源库位在途时跳过</span></div>
                        <div className="pc-spec-row"><span className="pc-k">验收场景</span><span className="pc-v">连续 2 轮恰好创建 1 条 <code>pick(FULL) → drop(EMPTY)</code> 任务；仅调用已登记接口</span></div>
                        <div className="pc-spec-row"><span className="pc-k">假设/边界</span><span className="pc-v">库位空满状态由 USP 外设平台维护，插件只读 <code>occupyState</code></span></div>
                      </div>
                      <div className="pc-spec-actions">
                        <button type="button" className="pc-btn pc-btn--primary" disabled={msg.confirmed || running} onClick={() => handleConfirm(msg.id)}>
                          {msg.confirmed ? '开发中…' : '确认开发'}
                        </button>
                        <button type="button" className="pc-btn pc-btn--ghost" disabled={msg.confirmed} onClick={handleEditSpec}>修改需求</button>
                      </div>
                    </div>
                  </div>
                );
              }
              if (msg.kind === 'delivery') {
                return (
                  <div key={msg.id} className="pc-msg pc-msg--agent">
                    <span className="pc-avatar pc-avatar--agent">✦</span>
                    <div className="pc-delivery-card">
                      <div className="pc-delivery-head">
                        <span className="pc-ok-badge"><IconCheck /></span>
                        <div>
                          <b>usp.tos_transfer v0.1.0 开发完成</b>
                          <span>校验 + MCP 冒烟通过，可安装到当前环境</span>
                        </div>
                      </div>
                      <div className="pc-delivery-body">
                        <div className="pc-kv-line">
                          <span className="pc-tag pc-tag--green">✓ check_plugin</span>
                          <span className="pc-tag pc-tag--green">✓ MCP 冒烟</span>
                          <span className="pc-tag">3 个接口</span>
                          <span className="pc-tag">Skill v0.2.0</span>
                        </div>
                        <div className="pc-kv-line">交付物：<b>usp.tos_transfer-0.1.0.usp-plugin</b>（约 15 KB）+ 交付报告</div>
                        <div className="pc-kv-line">
                          验收：连续 2 轮恰好创建 1 条任务
                          <span className="pc-pill pc-mono">pick storage-01 → drop storage-02</span>
                        </div>
                        <div className="pc-spec-actions pc-spec-actions--inline">
                          <button type="button" className="pc-btn pc-btn--primary" onClick={() => toast('已安装并启动 usp.tos_transfer（演示）')}>安装到当前环境</button>
                          <button type="button" className="pc-btn pc-btn--ghost" onClick={() => toast('打开交付报告：接口 / 校验 / 冒烟 / sha256（演示）')}>交付报告</button>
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
              placeholder="描述需求，或输入 / 引用工单"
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
            <span className="pc-ai-text"><b>没找到合适的插件？</b><span>用 AI 生成一个，校验通过后可发布到插件库</span></span>
            <span className="pc-ai-arrow">去生成 →</span>
          </button>
          <div className="pc-plugin-list">
            {filteredPlugins.length === 0 && (
              <div className="pc-empty-hint">没有找到匹配的插件，试试上方「用 AI 生成一个」</div>
            )}
            {filteredPlugins.map((p) => (
              <div key={p.id} className="pc-plugin-card">
                <div className="pc-plugin-top">
                  <span className={`pc-plugin-ico pc-color-${p.color}`}>{PLUGIN_ICONS[p.icon]}</span>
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
                      <span className="pc-tag pc-tag--green">已安装 · 运行中</span>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('打开插件工作台（演示）')}>工作台</button>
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
                <div className="pc-mine-card">
                  <div className="pc-mine-top">
                    <span className="pc-plugin-ico pc-color-blue"><IconTransfer /></span>
                    <div className="pc-mine-title">
                      <div className="pc-row"><b>空满触发搬运</b><span className="pc-plugin-id">usp.tos_transfer</span><span className="pc-tag pc-tag--amber">待发布</span></div>
                      <div className="pc-mine-meta">在线插件开发 · v0.1.0 · 刚刚</div>
                    </div>
                  </div>
                  <div className="pc-iface-chips">{SPEC_INTERFACES.map((id) => <span key={id} className="pc-iface-chip">{id}</span>)}</div>
                  <div className="pc-mine-note">校验通过（check_plugin）· MCP 冒烟通过（2 轮恰好 1 条 pick(FULL)→drop(EMPTY)）· 包 usp.tos_transfer-0.1.0.usp-plugin</div>
                  <div className="pc-mine-actions">
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--primary" onClick={() => toast('已发布到插件库（演示）')}>发布到插件库</button>
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('打开交付报告（演示）')}>交付报告</button>
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => { setTab('dev'); toast('继续会话（演示）'); }}>继续会话</button>
                  </div>
                </div>
                <div className="pc-mine-card">
                  <div className="pc-mine-top">
                    <span className="pc-plugin-ico pc-color-rose"><IconPower /></span>
                    <div className="pc-mine-title">
                      <div className="pc-row"><b>牵引车完成弹窗提醒</b><span className="pc-plugin-id">usp.car_popup_alert</span><span className="pc-tag pc-tag--amber">规格待确认</span></div>
                      <div className="pc-mine-meta">引用工单 #1234 · 2 轮对话 · 昨天</div>
                    </div>
                  </div>
                  <div className="pc-mine-note">待确认：弹窗触发时机（节点完成 / 整单完成）与提示音时长；确认后开始生成代码。</div>
                  <div className="pc-mine-actions">
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--primary" onClick={() => { setTab('dev'); toast('继续对话（演示）'); }}>继续对话</button>
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('跳转工单 #1234（演示）')}>查看工单 #1234</button>
                  </div>
                </div>
                <div className="pc-mine-card">
                  <div className="pc-mine-top">
                    <span className="pc-plugin-ico pc-color-mint"><IconLift /></span>
                    <div className="pc-mine-title">
                      <div className="pc-row"><b>车辆状态上报</b><span className="pc-plugin-id">usp.agv_status_report</span><span className="pc-tag pc-tag--gray">本地 Agent 上传</span></div>
                      <div className="pc-mine-meta">v0.1.0 · Skill v0.2.0 · 12-27</div>
                    </div>
                  </div>
                  <div className="pc-mine-note">由本地 IDE Agent 开发并上传元信息，等待云端编译签名。</div>
                  <div className="pc-mine-actions">
                    <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('查看详情（演示）')}>查看详情</button>
                  </div>
                </div>
              </>
            )}
            {mineSeg === 'installed' && (
              <>
                {installedPlugins.map((p) => (
                  <div key={p.id} className="pc-mine-card">
                    <div className="pc-mine-top">
                      <span className={`pc-plugin-ico pc-color-${p.color}`}>{PLUGIN_ICONS[p.icon]}</span>
                      <div className="pc-mine-title">
                        <div className="pc-row"><b>{p.name}</b><span className="pc-plugin-id">{p.id}</span><span className="pc-tag pc-tag--green">运行中</span></div>
                        <div className="pc-mine-meta">v{p.version} · 端口已分配 · 项目 YHJFWQ82</div>
                      </div>
                    </div>
                    <div className="pc-mine-actions">
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('日志（演示）')}>日志</button>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('停止（演示）')}>停止</button>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('升级（演示）')}>升级</button>
                    </div>
                  </div>
                ))}
                {hasDelivery && (
                  <div className="pc-mine-card">
                    <div className="pc-mine-top">
                      <span className="pc-plugin-ico pc-color-blue"><IconTransfer /></span>
                      <div className="pc-mine-title">
                        <div className="pc-row"><b>空满触发搬运</b><span className="pc-plugin-id">usp.tos_transfer</span><span className="pc-tag pc-tag--green">运行中</span></div>
                        <div className="pc-mine-meta">v0.1.0 · 刚安装 · 来自在线插件开发</div>
                      </div>
                    </div>
                    <div className="pc-mine-actions">
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('日志（演示）')}>日志</button>
                      <button type="button" className="pc-btn pc-btn--sm pc-btn--ghost" onClick={() => toast('停止（演示）')}>停止</button>
                    </div>
                  </div>
                )}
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
              {[
                { key: 'tos', title: 'TOS 空满触发搬运', sub: 'usp.tos_transfer · 开发完成 · 待发布', time: '10 分钟前' },
                { key: 'truck', title: '牵引车完成弹窗提醒', sub: '引用工单 #1234 · 规格待确认', time: '昨天' },
                { key: 'report', title: '车辆状态上报插件', sub: '本地 Agent 上传 · v0.1.0', time: '12-27' },
              ].map((s) => (
                <button key={s.key} type="button" className="pc-session-item" onClick={() => { setSheetOpen(false); setTab('dev'); toast('打开历史会话（演示）'); }}>
                  <span className="pc-session-main">
                    <span className="pc-session-title">{s.title}</span>
                    <span className="pc-session-sub">{s.sub}</span>
                  </span>
                  <span className="pc-session-time">{s.time}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
