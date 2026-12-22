// ChatPanel 消息流居中时间节点（ORS-1551）
//
// 需求：类似讨论区，不在每条消息下方显示时间，而是在消息前居中插入时间节点；
// 首条消息显示，此后相邻消息间隔 ≥ 1 分钟才再次显示；格式当天 HH:mm、非当天 M月D日 HH:mm。
import { useSyncExternalStore } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, cleanup } from '@testing-library/react';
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

vi.mock('@/stores/workbench', () => ({
  useWorkbenchStore: Object.assign(
    (sel?: (s: WbState) => unknown) =>
      useSyncExternalStore(
        (l) => { listeners.add(l); return () => { listeners.delete(l); }; },
        () => (typeof sel === 'function' ? sel(wbState) : wbState),
      ),
    {
      getState: () => wbState,
      setState: (patch: Partial<WbState>) => {
        wbState = { ...wbState, ...patch };
        listeners.forEach((l) => l());
      },
    },
  ),
}));

const mockGetConversation = vi.fn();

vi.mock('@/api/conversation', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/conversation')>();
  return {
    ...actual,
    getConversation: (id: number) => mockGetConversation(id),
    updateMessageContent: vi.fn().mockResolvedValue(undefined),
    updateConversationMeta: vi.fn().mockResolvedValue(undefined),
  };
});

import ChatPanel from '../ChatPanel';

/** 与实现同口径的时间节点文案（本地时区） */
function expectedDivider(iso: string): string {
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}月${d.getDate()}日 ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

describe('ChatPanel 消息流居中时间节点（ORS-1551）', () => {
  beforeEach(() => {
    cleanup();
    document.body.innerHTML = '';
    listeners.clear();
    mockGetConversation.mockReset();
    wbState = {
      chatContext: null,
      consumeChatContext: vi.fn(() => null),
      refreshTasks: vi.fn(),
      tasksRefreshKey: 0,
      conversationId: 7,
      setConversationId: vi.fn(),
      setConversationTitle: vi.fn(),
      renameConversation: vi.fn(),
      refreshConversations: vi.fn().mockResolvedValue(undefined),
      requestNewConversation: vi.fn(),
      vehicleContext: null,
      consumeVehicleContext: vi.fn(() => null),
      conversations: [],
      pendingNewConversation: false,
    };
  });

  it('首条显示时间节点；间隔 < 1min 不显示；间隔 ≥ 1min 再次显示', async () => {
    const base = Date.parse('2025-01-02T02:30:00Z');
    const ts = (sec: number) => new Date(base + sec * 1000).toISOString();
    const m1 = ts(0);
    const m2 = ts(30); // 与 m1 间隔 30s → 不显示
    const m3 = ts(90); // 与 m2 间隔 60s → 显示
    const m4 = ts(149); // 与 m3 间隔 59s → 不显示

    mockGetConversation.mockResolvedValue({
      id: 7,
      title: '历史会话',
      metadata_: null,
      messages: [
        { id: 1, role: 'user', content: '第一条', created_at: m1, metadata_: null },
        { id: 2, role: 'assistant', content: '第二条', created_at: m2, metadata_: null },
        { id: 3, role: 'user', content: '第三条', created_at: m3, metadata_: null },
        { id: 4, role: 'assistant', content: '第四条', created_at: m4, metadata_: null },
      ],
    });

    render(
      <MemoryRouter>
        <ChatPanel scene="call" />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('第一条')).toBeTruthy());
    await waitFor(() => expect(screen.getByText('第四条')).toBeTruthy());

    const dividers = screen.getAllByRole('separator', { name: /^时间节点 / });
    expect(dividers).toHaveLength(2);
    expect(dividers[0].textContent).toBe(expectedDivider(m1));
    expect(dividers[1].textContent).toBe(expectedDivider(m3));
  });
});
