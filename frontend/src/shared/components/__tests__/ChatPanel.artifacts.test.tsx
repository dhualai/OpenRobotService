// ChatPanel Skill 文件产物：result.artifacts 渲染、鉴权下载、历史恢复。
import { useSyncExternalStore } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, act, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const listeners = new Set<() => void>();
const authState = { token: 'tok', name: '测试', username: 'tester' };

vi.mock('@/stores/auth', () => ({
  useAuthStore: Object.assign(
    (sel?: (s: typeof authState) => unknown) => (typeof sel === 'function' ? sel(authState) : authState),
    { getState: () => authState },
  ),
}));

interface WbState {
  chatContext: unknown;
  consumeChatContext: () => unknown;
  refreshTasks: () => void;
  tasksRefreshKey: number;
  conversationId: number | null;
  setConversationId: (id: number | null) => void;
  setConversationTitle: (t: string) => void;
  renameConversation: (id: number, t: string) => void;
  refreshConversations: () => Promise<void>;
  requestNewConversation: () => void;
  vehicleContext: unknown;
  consumeVehicleContext: () => unknown;
  conversations: unknown[];
  pendingNewConversation: boolean;
}

let wbState: WbState;
let storeRef: { getState: () => WbState; setState: (patch: Partial<WbState>) => void };

vi.mock('@/stores/workbench', () => ({
  useWorkbenchStore: Object.assign(
    (sel?: (s: WbState) => unknown) =>
      useSyncExternalStore(
        (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
        () => (typeof sel === 'function' ? sel(wbState) : wbState),
      ),
    {
      getState: () => wbState,
      setState: (patch: Partial<WbState>) => {
        wbState = { ...wbState, ...patch };
        listeners.forEach((listener) => listener());
      },
    },
  ),
}));

import ChatPanel from '../ChatPanel';
import { useWorkbenchStore } from '@/stores/workbench';

const mockAskStream = vi.fn();
const mockGetConversation = vi.fn();
const mockCreateConversation = vi.fn();
const mockAppendMessage = vi.fn();
const mockDownloadArtifact = vi.fn();

vi.mock('@/api/ai', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/ai')>();
  return {
    ...actual,
    fetchWithAuth: (path: string, init: RequestInit) => mockAskStream(path, init),
  };
});

vi.mock('@/api/conversation', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/conversation')>();
  return {
    ...actual,
    getConversation: (id: number) => mockGetConversation(id),
    createConversation: (payload: { title: string; scene: string; aiSessionId?: string }) => mockCreateConversation(payload),
    appendMessage: (cid: number, role: string, content: string, opts?: unknown) => mockAppendMessage(cid, role, content, opts),
    updateMessageContent: vi.fn().mockResolvedValue(undefined),
    updateConversationMeta: vi.fn().mockResolvedValue(undefined),
  };
});

vi.mock('@/api/callArtifacts', () => ({
  downloadCallArtifact: (messageId: string, artifact: unknown) => mockDownloadArtifact(messageId, artifact),
  parseChatArtifacts: (value: unknown) => Array.isArray(value) && value.length ? value : null,
}));

const ARTIFACT = {
  id: 'a'.repeat(32),
  name: 'landmark.json',
  content_type: 'application/json',
  size: 2048,
  sha256: 'b'.repeat(64),
  skill: 'usp_to_keti_landmark',
  landmark_count: 87,
};

function sseResponse(events: Array<[string, unknown]>) {
  const parts: string[] = [];
  for (const [event, data] of events) {
    if (event === 'token') parts.push(`data: ${JSON.stringify({ token: data })}\n\n`);
    else parts.push(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
  }
  const bytes = new TextEncoder().encode(parts.join(''));
  let done = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => {
          if (done) return { done: true, value: undefined };
          done = true;
          return { done: false, value: bytes };
        },
        releaseLock: () => {},
      }),
    },
  };
}

const renderPanel = () => render(
  <MemoryRouter>
    <ChatPanel scene="call" />
  </MemoryRouter>,
);

const flush = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };

async function sendMessage(text: string) {
  const input = screen.getByTestId('chat-input');
  await act(async () => { fireEvent.change(input, { target: { value: text } }); });
  await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
}

describe('ChatPanel Skill 生成文件', () => {
  beforeEach(() => {
    cleanup();
    document.body.innerHTML = '';
    listeners.clear();
    mockAskStream.mockReset();
    mockGetConversation.mockReset();
    mockCreateConversation.mockReset();
    mockAppendMessage.mockReset();
    mockDownloadArtifact.mockReset();

    wbState = {
      chatContext: null,
      consumeChatContext: vi.fn(() => null),
      refreshTasks: vi.fn(),
      tasksRefreshKey: 0,
      conversationId: 7,
      setConversationId: (id) => storeRef.setState({ conversationId: id }),
      setConversationTitle: vi.fn(),
      renameConversation: vi.fn(),
      refreshConversations: vi.fn().mockResolvedValue(undefined),
      requestNewConversation: vi.fn(),
      vehicleContext: null,
      consumeVehicleContext: vi.fn(() => null),
      conversations: [],
      pendingNewConversation: false,
    };
    mockGetConversation.mockResolvedValue({ id: 7, title: '会话', messages: [], metadata_: null });
    mockCreateConversation.mockResolvedValue({ id: 99, title: '新会话', metadata_: null });
    mockAppendMessage.mockResolvedValue({ id: 1 });
  });

  it('result.artifacts → 渲染下载卡片并按消息 ID 鉴权下载', async () => {
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 55 }],
      ['token', '已转换为科钛车端二维码地图。'],
      ['result', { action: 'answer', message: '已转换为科钛车端二维码地图。', artifacts: [ARTIFACT] }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('帮我把地图转换为科钛二维码地图');

    await waitFor(() => expect(within(view.container).getByText('生成文件')).toBeTruthy());
    await waitFor(() => expect(within(view.container).getByRole('button', { name: '下载 landmark.json' })).toBeEnabled());
    mockDownloadArtifact.mockClear();
    await act(async () => { fireEvent.click(within(view.container).getByRole('button', { name: '下载 landmark.json' })); });
    expect(mockDownloadArtifact).toHaveBeenCalledWith('55', ARTIFACT);
    await flush();
  });

  it('文本问答首帧不先闪「思考中…」，依次显示「检索知识库中…」→「思考中…」', async () => {
    const gates: Array<(() => void) | undefined> = [];
    const waitGate = (index: number) => new Promise<void>((resolve) => { gates[index] = resolve; });
    const chunks = [
      `event: message_created
data: {"message_id":59}

`,
      `event: status
data: {"stage":"retrieving"}

`,
      `event: status
data: {"stage":"analyzing"}

`,
      `data: {"token":"最终答案"}

`,
      `event: result
data: {"action":"answer","message":"最终答案"}

`,
      `event: done
data: {}

`,
    ];
    const encoder = new TextEncoder();
    let step = 0;
    mockAskStream.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (step === 0) await waitGate(0);
            if (step === 2) await waitGate(2);
            if (step === 3) await waitGate(3);
            if (step >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[step]);
            step += 1;
            return { done: false, value };
          },
          releaseLock: () => {},
        }),
      },
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('机器人报错 4201 怎么处理');

    // 首帧（规划器阶段）：只转圈，不先显示「思考中…」
    await waitFor(() => expect(within(view.container).getByLabelText('AI 正在处理')).toBeTruthy());
    expect(within(view.container).queryByLabelText('AI 思考中…')).toBeNull();

    await act(async () => { gates[0]?.(); await Promise.resolve(); });
    await waitFor(() => expect(within(view.container).getByLabelText('AI 检索知识库中…')).toBeTruthy());
    expect(within(view.container).queryByLabelText('AI 思考中…')).toBeNull();

    await act(async () => { gates[2]?.(); await Promise.resolve(); });
    await waitFor(() => expect(within(view.container).getByLabelText('AI 思考中…')).toBeTruthy());
    await act(async () => { gates[3]?.(); await Promise.resolve(); });
    await waitFor(() => expect(within(view.container).getByText('最终答案')).toBeTruthy());
    await flush();
  });

  it('status 事件 → 依次显示「联网搜索中…」「思考中…」再出答案', async () => {
    let release: (() => void) | null = null;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const chunks = [
      `event: message_created
data: {"message_id":55}

`,
      `event: status
data: {"stage":"web_searching","tool":"web_search","label":"联网搜索中…"}

`,
      `event: status
data: {"stage":"analyzing"}

`,
      `data: {"token":"最终答案"}

`,
      `event: result
data: {"action":"answer","message":"最终答案"}

`,
      `event: done
data: {}

`,
    ];
    const encoder = new TextEncoder();
    let step = 0;
    mockAskStream.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (step === 2) await gate;
            if (step >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[step]);
            step += 1;
            return { done: false, value };
          },
          releaseLock: () => {},
        }),
      },
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('帮我查一下最新的行业标准');

    await waitFor(() => expect(within(view.container).getByLabelText('AI 联网搜索中…')).toBeTruthy());
    await act(async () => { release?.(); await Promise.resolve(); });
    await waitFor(() => expect(within(view.container).getByText('最终答案')).toBeTruthy());
    await flush();
  });

  it('提单意图轮被项目题接管：generating_ticket 占位要撤掉，不能一直停在「思考中…」', async () => {
    // 生产实锤（1211 张会丽）：intent=ticket 先发 generating_ticket，气泡切「正在生成工单」占位；
    // 随后项目闸门把 action=submit 改成 ask 直接出题，没有 review 事件来清占位。
    // 若 token 到达后不清 phase，题面和按钮会被「思考中…」占位永久挡住（DB/接口其实都正常）。
    const chunks = [
      `event: message_created
data: {"message_id":56}

`,
      `event: status
data: {"stage":"tool_running","label":"工具执行中…"}

`,
      `event: status
data: {"stage":"generating_ticket","label":"正在整理工单信息…"}

`,
      `event: status
data: {"stage":"analyzing"}

`,
      `data: {"token":"出单前确认一下关联项目——这次要关联哪个项目？"}

`,
      `event: result
data: {"action":"ask","project_ask":true,"project_choices":[{"index":1,"name":"USP产品","code":"000"}]}

`,
      `event: done
data: {}

`,
    ];
    const encoder = new TextEncoder();
    let step = 0;
    mockAskStream.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (step >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[step]);
            step += 1;
            return { done: false, value };
          },
          releaseLock: () => {},
        }),
      },
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('项目管理添加人员时输入全拼没有匹配，提单给张文星');

    await waitFor(() => expect(within(view.container).getByText(/出单前确认一下关联项目/)).toBeTruthy());
    expect(within(view.container).queryByLabelText('AI 思考中…')).toBeNull();
    expect(within(view.container).queryByLabelText('AI 正在整理工单信息…')).toBeNull();
    expect(within(view.container).getByText('USP产品')).toBeTruthy();
    await flush();
  });

  it('零 token 正常结束：气泡定稿，不永久停在「思考中」', async () => {
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 58 }],
      ['result', { action: 'answer', message: '' }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('帮我查一下行业标准');
    // 无 token 的流也要走定稿：占位消失 + 空回复兜底文案上屏
    await waitFor(() => expect(within(view.container).queryByLabelText('AI 思考中…')).toBeNull());
    expect(await within(view.container).findByText('[未收到 AI 回复，请重试]')).toBeTruthy();
    await flush();
  });

  it('代码工具 status：start 显示真实阶段（含版本对比），end 保持，正文开始后清除', async () => {
    Object.defineProperty(window.navigator, 'language', { value: 'zh-CN', configurable: true });
    const gates: Record<number, Promise<void>> = {};
    const resolvers: Record<number, (() => void)> = {};
    for (const idx of [2, 4, 6]) {
      gates[idx] = new Promise<void>((resolve) => { resolvers[idx] = resolve; });
    }
    const chunks = [
      `event: message_created\ndata: {"message_id":77}\n\n`,
      `event: status\ndata: {"stage":"tool","phase":"start","tool":"search_code","label_key":"status_searching_code","label":"查找代码中…"}\n\n`,
      `event: status\ndata: {"stage":"tool","phase":"end","tool":"search_code","status":"ok","elapsed_ms":120}\n\n`,
      `event: status\ndata: {"stage":"tool","phase":"start","tool":"search_version_diff","label_key":"status_comparing_versions","label":"对比版本差异中…","detail":{"from_version":"2.5.3","to_version":"2.7.3"}}\n\n`,
      `event: status\ndata: {"stage":"tool","phase":"end","tool":"search_version_diff","status":"ok","elapsed_ms":800}\n\n`,
      `event: status\ndata: {"stage":"organizing","label_key":"status_organizing","label":"正在整理结论…"}\n\n`,
      `data: {"token":"最终结论：升级后需检查该配置项。"}\n\n`,
      `event: result\ndata: {"action":"answer","message":"最终结论：升级后需检查该配置项。"}\n\n`,
      `event: done\ndata: {}\n\n`,
    ];
    const encoder = new TextEncoder();
    let step = 0;
    mockAskStream.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (step === 2) await gates[2];
            if (step === 4) await gates[4];
            if (step === 6) await gates[6];
            if (step >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[step]);
            step += 1;
            return { done: false, value };
          },
          releaseLock: () => {},
        }),
      },
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('升级后有什么变化');

    // 第一个工具 start 立即显示
    await waitFor(() => expect(within(view.container).getByLabelText('AI 查找代码中…')).toBeTruthy());

    // 等待最小展示时长后放行 end + 版本对比 start
    await act(async () => { await new Promise((r) => setTimeout(r, 660)); resolvers[2](); });
    await waitFor(() => expect(
      within(view.container).getByLabelText('AI 对比版本差异中（v2.5.3 → v2.7.3）…')).toBeTruthy(),
      { timeout: 2000 });
    // 长文案必须放在可换行文本容器内（否则逐字 flex 项会横向撑出屏幕）
    const versionTyping = within(view.container).getByLabelText('AI 对比版本差异中（v2.5.3 → v2.7.3）…');
    expect(versionTyping.querySelector('.chat-bubble__typing-text')?.textContent)
      .toBe('对比版本差异中（v2.5.3 → v2.7.3）…');

    // 等待最小展示时长后放行 organizing
    await act(async () => { await new Promise((r) => setTimeout(r, 660)); resolvers[4](); });
    await waitFor(() => expect(within(view.container).getByLabelText('AI 正在整理结论…')).toBeTruthy(), { timeout: 2000 });

    // 正文开始：清除进度，正常显示结论，且不残留 pending 状态
    await act(async () => { resolvers[6](); });
    await waitFor(() => expect(within(view.container).getByText('最终结论：升级后需检查该配置项。')).toBeTruthy());
    expect(within(view.container).queryByLabelText('AI 正在整理结论…')).toBeNull();
    expect(within(view.container).queryByLabelText('AI 查找代码中…')).toBeNull();
    await flush();
  });

  it('tool 状态 label_key 映射：核对字段与配置中…', async () => {
    Object.defineProperty(window.navigator, 'language', { value: 'zh-CN', configurable: true });
    const gate = new Promise<void>((resolve) => {
      (globalThis as unknown as { __resolveFactGate?: () => void }).__resolveFactGate = resolve;
    });
    const chunks = [
      `event: message_created\ndata: {"message_id":78}\n\n`,
      `event: status\ndata: {"stage":"tool","phase":"start","tool":"lookup_fact","label_key":"status_checking_facts","label":"核对字段与配置中…"}\n\n`,
      `data: {"token":"答案"}\n\n`,
      `event: result\ndata: {"action":"answer","message":"答案"}\n\n`,
      `event: done\ndata: {}\n\n`,
    ];
    const encoder = new TextEncoder();
    let step = 0;
    mockAskStream.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (step === 2) await gate;
            if (step >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[step]);
            step += 1;
            return { done: false, value };
          },
          releaseLock: () => {},
        }),
      },
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await flush();
    await sendMessage('20050 是什么错误');
    await waitFor(() => expect(within(view.container).getByLabelText('AI 核对字段与配置中…')).toBeTruthy());
    await act(async () => {
      (globalThis as unknown as { __resolveFactGate?: () => void }).__resolveFactGate?.();
    });
    await waitFor(() => expect(within(view.container).getByText('答案')).toBeTruthy());
    await flush();
  });

});
