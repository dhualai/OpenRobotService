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
});
