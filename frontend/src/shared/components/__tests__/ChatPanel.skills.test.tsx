// ChatPanel Skill 选择器：能力列表、显式 skill_id 调用与无 JSON 源引导。
import { useSyncExternalStore } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, act, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const listeners = new Set<() => void>();
const authState = {
  token: 'tok', name: '测试', username: 'tester', userId: '',
  departmentId: '34555bff-3321-4628-9a21-31d3beb5a0d0',
  uspProductAccess: true,
};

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
const mockListSkills = vi.fn();
const mockListRefTickets = vi.fn();
const mockFetchUspVersions = vi.fn();
const mockFetchUspMembers = vi.fn();
const mockPrepareQuick = vi.fn();

vi.mock('@/api/usp', () => ({
  fetchUspVersions: () => mockFetchUspVersions(),
  fetchUspManagedVersions: () => mockFetchUspVersions(),
  fetchUspMembers: (...args: unknown[]) => mockFetchUspMembers(...args),
  fetchUspMemberOptions: () => Promise.resolve({
    department_id: 'dept-1', department_name: '智能规划研究院', items: [],
  }),
}));

vi.mock('@/api/ai', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/ai')>();
  return {
    ...actual,
    fetchWithAuth: (path: string, init: RequestInit) => mockAskStream(path, init),
    listAiSkills: () => mockListSkills(),
    listAiReferenceTickets: (keyword?: string) => mockListRefTickets(keyword),
    qaPrepareQuickTicket: (body: Record<string, unknown>) => mockPrepareQuick(body),
    qaGetTicketSteps: vi.fn().mockResolvedValue({ data: { steps: [] } }),
    qaProjectMatch: vi.fn().mockResolvedValue([]),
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

const SKILL = {
  id: 'usp_to_keti_landmark',
  title: 'USP 地图转科钛二维码地图',
  description: '上传 USP 地图 JSON，生成 landmark.json',
  scene: 'call',
  icon: 'map',
  enabled: true,
  requires_attachment: true,
  accepted_extensions: ['.json'],
  max_file_size: 10 * 1024 * 1024,
  prompt_example: '帮我把这个地图转换为科钛车端的二维码地图',
  version: '1',
};

const VERSION_SKILL = {
  id: 'usp_version_lookup',
  title: 'USP 版本查询',
  description: '查询功能首次支持版本与 Bug 修复版本',
  scene: 'call',
  icon: 'history',
  enabled: true,
  requires_attachment: false,
  accepted_extensions: [],
  max_file_size: 10 * 1024 * 1024,
  prompt_example: '跨楼层自动休息是哪个版本开始支持的？',
  version: '1',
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

/** tdesign Popup 即使 visible=false 也可能保留 DOM，分流断言要看可见性而非存在性 */
const expectHidden = (testId: string) => {
  const el = screen.queryByTestId(testId);
  if (el) expect(el).not.toBeVisible();
};

describe('ChatPanel Skill 选择器', () => {
  beforeEach(() => {
    cleanup();
    document.body.innerHTML = '';
    listeners.clear();
    mockAskStream.mockReset();
    mockGetConversation.mockReset();
    mockCreateConversation.mockReset();
    mockAppendMessage.mockReset();
    mockListSkills.mockReset();
    mockListRefTickets.mockReset();
    mockListRefTickets.mockResolvedValue([]);
    mockPrepareQuick.mockReset();
    authState.userId = '';
    mockFetchUspMembers.mockReset();
    mockFetchUspVersions.mockReset();
    mockFetchUspVersions.mockResolvedValue({
      items: [{ version_id: '2.10.1' }, { version_id: '2.10.2' }, { version_id: '2.10.3' }],
      current_version_id: '2.10.3',
      can_edit: true,
    });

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
    mockGetConversation.mockResolvedValue({
      id: 7,
      title: '会话',
      metadata_: null,
      messages: [{
        id: 8,
        role: 'user',
        content: '',
        metadata_: null,
        created_at: new Date().toISOString(),
        file_urls: JSON.stringify([{ filename: '1.json', object_path: 'helpdesk/s/1.json', size: 100, isImage: false }]),
      }],
    });
    mockCreateConversation.mockResolvedValue({ id: 99, title: '新会话', metadata_: null });
    mockAppendMessage.mockResolvedValue({ id: 1 });
    mockListSkills.mockResolvedValue([SKILL]);
  });

  it('点击工具展示能力列表，选中后发送显式 skill_id', async () => {
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '已开始转换。'],
      ['result', { action: 'answer', message: '已开始转换。' }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    expect(within(panel).getByText('USP 地图转科钛二维码地图')).toBeTruthy();

    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-usp_to_keti_landmark')); });
    expect(screen.getByTestId('selected-skill')).toBeTruthy();

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '转换当前地图' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });

    await waitFor(() => expect(mockAskStream).toHaveBeenCalled());
    const [path, init] = mockAskStream.mock.calls[0];
    expect(path).toContain('/qa/ask/stream');
    const body = JSON.parse(String(init.body));
    expect(body.skill_id).toBe('usp_to_keti_landmark');
    // 产物型工具（地图转换）发送后选中态应清除
    expect(screen.queryByTestId('selected-skill')).toBeNull();
    expect(view).toBeTruthy();
    await flush();
  });

  it('工具与联网搜索互斥', async () => {
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    const web = screen.getByLabelText('联网搜索');
    await act(async () => { fireEvent.click(web); });
    expect(web.className).toContain('is-on');

    // 打开工具面板 → 自动关闭联网搜索
    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    expect(web.className).not.toContain('is-on');

    // 选中工具 → 开联网搜索 → 工具选中态清除
    await act(async () => { fireEvent.click(screen.getByTestId('skill-usp_to_keti_landmark')); });
    expect(screen.getByTestId('selected-skill')).toBeTruthy();
    await act(async () => { fireEvent.click(web); });
    expect(screen.queryByTestId('selected-skill')).toBeNull();
    expect(web.className).toContain('is-on');
  });

  it('未上传 JSON 时地图工具置灰且不可选中', async () => {
    // 用新的会话 id，避开模块级 convMessagesCache 里上一用例带 JSON 的历史消息
    mockGetConversation.mockResolvedValue({
      id: 8,
      title: '空会话',
      metadata_: null,
      messages: [],
    });
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    storeRef.setState({ conversationId: 8 });
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    const item = within(panel).getByTestId('skill-usp_to_keti_landmark');
    expect(item.className).toContain('is-disabled');
    await act(async () => { fireEvent.click(item); });
    expect(screen.queryByTestId('selected-skill')).toBeNull();
  });

  it('点面板外部或按 Esc 关闭工具面板', async () => {
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    expect(await screen.findByTestId('skills-panel')).toBeTruthy();
    await act(async () => { fireEvent.pointerDown(document.body); });
    await waitFor(() => expect(screen.queryByTestId('skills-panel')).toBeNull());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    expect(await screen.findByTestId('skills-panel')).toBeTruthy();
    await act(async () => { fireEvent.keyDown(document, { key: 'Escape' }); });
    await waitFor(() => expect(screen.queryByTestId('skills-panel')).toBeNull());
  });

  it('版本查询工具保持选中，可连续追问，且不自动填充输入框', async () => {
    mockListSkills.mockResolvedValue([VERSION_SKILL]);
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '这个版本不支持。'],
      ['result', { action: 'answer', message: '这个版本不支持。' }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-usp_version_lookup')); });

    const input = screen.getByTestId('chat-input') as HTMLInputElement;
    // 查询型工具不自动填示例句
    expect(input.value).toBe('');
    expect(screen.getByTestId('selected-skill')).toBeTruthy();

    await act(async () => { fireEvent.change(input, { target: { value: '2.10.0支持跨楼层休息吗' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(1));
    expect(JSON.parse(String(mockAskStream.mock.calls[0][1].body)).skill_id).toBe('usp_version_lookup');
    expect(screen.getByTestId('selected-skill')).toBeTruthy();
    await flush();

    await act(async () => { fireEvent.change(input, { target: { value: '好的' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(2));
    expect(JSON.parse(String(mockAskStream.mock.calls[1][1].body)).skill_id).toBe('usp_version_lookup');
    expect(screen.getByTestId('selected-skill')).toBeTruthy();
    await flush();
  });

  it('工具面板支持按名称/描述搜索，关闭后清空', async () => {
    mockListSkills.mockResolvedValue([SKILL, VERSION_SKILL]);
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    expect(within(panel).getByText('USP 版本查询')).toBeTruthy();
    const search = within(panel).getByTestId('skills-search') as HTMLInputElement;

    await act(async () => { fireEvent.change(search, { target: { value: '版本' } }); });
    expect(within(panel).getByText('USP 版本查询')).toBeTruthy();
    expect(within(panel).queryByText('USP 地图转科钛二维码地图')).toBeNull();

    await act(async () => { fireEvent.change(search, { target: { value: '不存在' } }); });
    expect(within(panel).getByText('没有匹配的工具')).toBeTruthy();

    // 关闭再打开，搜索词应清空
    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const reopened = await screen.findByTestId('skills-panel');
    expect((within(reopened).getByTestId('skills-search') as HTMLInputElement).value).toBe('');
  });

  it('工具面板关闭按钮可收起面板', async () => {
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    expect(await screen.findByTestId('skills-panel')).toBeTruthy();
    await act(async () => { fireEvent.click(screen.getByTestId('skills-close')); });
    await waitFor(() => expect(screen.queryByTestId('skills-panel')).toBeNull());
  });

  it('能力列表加载失败时仍展示本地「引用历史工单」工具，不阻塞聊天', async () => {
    mockListSkills.mockRejectedValue(new Error('network down'));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    const view = renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await waitFor(() => expect(within(panel).getByText('引用历史工单')).toBeTruthy());
    expect(within(panel).queryByText('暂无可用工具')).toBeNull();
    expect(view).toBeTruthy();
  });

  /** 发一条消息并让后端回一个 status:review 草稿 */
  const sendReviewDraft = async (draft: Record<string, unknown>) => {
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['status', { stage: 'review', draft, missing_fields: [] }],
      ['result', { action: 'answer', message: '工单草稿已生成，请在弹窗中核对。' }],
      ['done', {}],
    ]));
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());
    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '帮我转工单' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
  };

  it('项目题「没有我的项目」按钮发送该文本（1329）', async () => {
    mockAskStream
      .mockResolvedValueOnce(sseResponse([
        ['message_created', { message_id: 66 }],
        ['token', '这次要关联哪个项目？'],
        ['result', {
          action: 'ask', message: '这次要关联哪个项目？',
          project_ask: true,
          project_choices: [{ index: 1, name: '客户A', code: '1' }],
        }],
        ['done', {}],
      ]))
      .mockResolvedValueOnce(sseResponse([
        ['message_created', { message_id: 67 }],
        ['token', '好的'],
        ['result', { action: 'answer', message: '好的' }],
        ['done', {}],
      ]));
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());
    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '提单' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });

    const noneBtn = await screen.findByTestId('chat-proj-none');
    await act(async () => { fireEvent.click(noneBtn); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(2));
    const body = JSON.parse(String(mockAskStream.mock.calls[1][1].body));
    expect(body.query).toBe('没有我的项目');
  });

  it('普通提单草稿 → 走现有完整弹窗，不误用快速弹窗', async () => {
    await sendReviewDraft({
      type: 'problem', title: '普通提单', project: '客户A', project_id: '1',
    });
    const modal = await screen.findByTestId('chat-ticket-draft-modal');
    expect(modal).toBeVisible();
    expectHidden('quick-ticket-confirm-modal');
    await act(async () => {
      fireEvent.click(within(modal).getByText('取消'));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
  });

  it('非 USP 快速单（无版本）→ 走现有完整弹窗（带协商阶段）', async () => {
    await sendReviewDraft({
      type: 'bug', title: '客户现场 bug', project: '客户A', project_id: '1',
      quick_intake: true,
    });
    const modal = await screen.findByTestId('chat-ticket-draft-modal');
    expect(modal).toBeVisible();
    expectHidden('quick-ticket-confirm-modal');
    await act(async () => {
      fireEvent.click(within(modal).getByText('取消'));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
  });

  it('USP 快速单（版本待定）→ 走简化弹窗并展示版本：待定', async () => {
    await sendReviewDraft({
      type: 'bug', title: 'USP bug', project: 'USP产品', project_id: '000',
      quick_intake: true, usp_version: null, usp_version_pending: true,
    });
    const modal = await screen.findByTestId('quick-ticket-confirm-modal');
    expect(modal).toBeVisible();
    expect(within(modal).getByText('版本：待定')).toBeVisible();
    expectHidden('chat-ticket-draft-modal');
    await act(async () => {
      fireEvent.click(within(modal).getByLabelText('关闭'));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
  });

  it('弹窗打开时收到不同草稿 → 替换为最新草稿（1224）', async () => {
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['status', { stage: 'review', missing_fields: [], draft: {
        ticket_id: 'AI-old', title: '旧草稿', type: 'problem',
        project: '客户A', project_id: '1',
      } }],
      ['status', { stage: 'review', missing_fields: [], draft: {
        ticket_id: 'AI-new', title: '新草稿', type: 'bug',
        project: 'USP产品', project_id: '000',
      } }],
      ['result', { action: 'answer', message: '工单草稿已生成' }],
      ['done', {}],
    ]));
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());
    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '提单' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });

    const modal = await screen.findByTestId('chat-ticket-draft-modal');
    await waitFor(() => expect(within(modal).getByDisplayValue('新草稿')).toBeTruthy());
    expect(within(modal).queryByDisplayValue('旧草稿')).toBeNull();
    await act(async () => {
      fireEvent.click(within(modal).getByText('取消'));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
  });

  it.each([
    { label: '测试账号的 Bug 单默认上周', role: '测试', type: 'bug', expected: '2.10.2', automatic: true },
    { label: '非测试账号的 Bug 单沿用手选', role: '前端', type: 'bug', expected: '2.10.3', automatic: false },
    { label: '测试账号的需求单沿用手选', role: '测试', type: 'feature', expected: '2.10.3', automatic: false },
  ])('快速提单 USP 版本题：$label', async ({ role, type, expected, automatic }) => {
    authState.userId = 'usr-qa';
    mockFetchUspVersions.mockResolvedValue({
      items: [
        { version_id: '2.10.3', status: '当前', development_start: '2026-11-23T09:00:00+08:00' },
        { version_id: '2.10.2', status: '历史', development_start: '2026-11-16T09:00:00+08:00' },
      ],
      versions: [{ id: 'release-current', semver: '2.10.3' }],
      current_version_id: '2.10.3', next_refresh_at: '2026-11-30T09:00:00+08:00', can_edit: true,
    });
    mockFetchUspMembers.mockResolvedValue({ items: [{ user_id: 'usr-qa', role }] });
    mockPrepareQuick.mockResolvedValue({
      code: 0,
      data: {
        stage: 'draft_ready',
        missing_fields: [],
        draft: {
          type, title: '车在二楼不动', description: '车在二楼不动',
          project: 'USP产品', project_id: '000', quick_intake: true,
          usp_version: { id: expected, semver: expected },
        },
      },
    });
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '请选择对应的 USP 版本。'],
      ['result', {
        action: 'ask', message: '请选择对应的 USP 版本。',
        version_ask: true,
        quick_ticket: {
          ticket_type: type, summary: '车在二楼不动',
          project: 'USP产品', project_id: '000', stage: 'version',
        },
      }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '提bug：车在二楼不动' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });

    if (!automatic) {
      const sheet = await screen.findByTestId('quick-version-sheet');
      const current = await within(sheet).findByText('v2.10.3');
      expect(mockPrepareQuick).not.toHaveBeenCalled();
      await act(async () => { fireEvent.click(current); });
    }
    await waitFor(() => expect(mockPrepareQuick).toHaveBeenCalled());
    expect(mockPrepareQuick.mock.calls[0][0]).toMatchObject({
      project: 'USP产品',
      project_id: '000',
      usp_version: { id: expected, semver: expected },
    });
    const modal = await screen.findByTestId('quick-ticket-confirm-modal');
    expect(modal).toBeVisible();
    const versionSelect = within(modal).getByRole('option', { name: new RegExp(`v${expected}`) }).closest('select');
    expect(versionSelect).toHaveValue(expected);
    if (automatic && versionSelect) {
      fireEvent.change(versionSelect, { target: { value: '2.10.3' } });
      expect(versionSelect).toHaveValue('2.10.3');
    }
    if (type === 'bug') expect(mockFetchUspMembers).toHaveBeenCalledWith('2.10.3', 'release-current');
    else expect(mockFetchUspMembers).not.toHaveBeenCalled();
    // 关闭弹窗并等 Popup 过渡结束，避免 react-transition-group 定时器在测试环境销毁后触发
    await act(async () => {
      fireEvent.click(within(modal).getByLabelText('关闭'));
      await new Promise((resolve) => setTimeout(resolve, 400));
    });
  });

  it('切到未缓存会话：整体替换，不把上一会话消息并进来', async () => {
    mockGetConversation.mockImplementation((id: number) => Promise.resolve({
      id,
      title: `会话${id}`,
      metadata_: null,
      messages: [{
        id: id * 10,
        role: 'user',
        content: id === 907 ? '上一会话消息' : '新会话消息',
        metadata_: null,
        created_at: new Date().toISOString(),
        file_urls: null,
      }],
    }));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    storeRef.setState({ conversationId: 907 });
    const view = renderPanel();
    await waitFor(() => expect(within(view.container).getByText('上一会话消息')).toBeTruthy());

    // 切到从未打开过的 908（无缓存）→ 不能保留 907 的消息
    await act(async () => { storeRef.setState({ conversationId: 908 }); });
    await waitFor(() => expect(within(view.container).getByText('新会话消息')).toBeTruthy());
    expect(within(view.container).queryByText('上一会话消息')).toBeNull();
  });
  // ── 引用历史工单（工具面板本地工具） ──
  const REF_TICKETS = [
    {
      id: 123, title: '二楼车不动', status: 'in_progress', type: 'bug',
      project: '客户A', created_at: '2026-12-20T08:00:00', updated_at: '2026-12-21T08:00:00',
      created_by_name: '测试', assigned_to_name: '李工',
    },
    {
      id: 124, title: '希望支持导出', status: 'closed', type: 'feature',
      project: 'USP产品', created_at: '2026-12-18T08:00:00', updated_at: '2026-12-19T08:00:00',
      created_by_name: '测试', assigned_to_name: '',
    },
    {
      id: 125, title: '三号楼车离线', status: 'in_progress', type: 'problem',
      project: '客户B', created_at: '2026-12-17T08:00:00', updated_at: '2026-12-18T08:00:00',
      created_by_name: '测试', assigned_to_name: '王工',
    },
    {
      id: 126, title: '第四张测试单', status: 'pending', type: 'problem',
      project: '客户B', created_at: '2026-12-16T08:00:00', updated_at: '2026-12-17T08:00:00',
      created_by_name: '测试', assigned_to_name: '',
    },
  ];

  it('选择历史工单后发送携带 reference_ticket_id，后续轮保持引用', async () => {
    mockListSkills.mockResolvedValue([VERSION_SKILL]);
    mockListRefTickets.mockResolvedValue(REF_TICKETS);
    const okBody = sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '好的。'],
      ['result', { action: 'answer', message: '好的。' }],
      ['done', {}],
    ]);
    mockAskStream.mockResolvedValue(okBody);
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    expect(within(panel).getByText('引用历史工单')).toBeTruthy();
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });

    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());
    expect(within(picker).getByText('二楼车不动')).toBeTruthy();
    expect(within(picker).getByText('希望支持导出')).toBeTruthy();
    expect(mockListRefTickets).toHaveBeenCalledWith('');

    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-item-123')); });
    // 多选选择器保持打开，点「完成」收起
    expect(within(picker).getByTestId('ticket-ref-item-123').getAttribute('aria-pressed')).toBe('true');
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-done')); });
    const chip = screen.getByTestId('selected-ticket-ref-123');
    expect(chip.textContent).toContain('#123');
    expect(chip.textContent).toContain('二楼车不动');

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '这个单后来怎么样了' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(1));
    const body1 = JSON.parse(String(mockAskStream.mock.calls[0][1].body));
    expect(body1.reference_ticket_id).toBe(123);
    expect(body1.reference_ticket_ids).toEqual([123]);
    await flush();

    // 引用持续生效，支持多轮追问
    await act(async () => { fireEvent.change(input, { target: { value: '能基于它提个扩展需求吗' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(2));
    const body2 = JSON.parse(String(mockAskStream.mock.calls[1][1].body));
    expect(body2.reference_ticket_id).toBe(123);
    expect(body2.reference_ticket_ids).toEqual([123]);
    expect(body2.skill_id).toBeUndefined();
    await flush();
  });

  it('移除引用后下一轮发送 reference_ticket_id=0 清除，再下一轮不再携带', async () => {
    mockListSkills.mockResolvedValue([]);
    mockListRefTickets.mockResolvedValue(REF_TICKETS);
    mockAskStream.mockImplementation(() => Promise.resolve(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '好。'],
      ['result', { action: 'answer', message: '好。' }],
      ['done', {}],
    ])));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });
    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-item-123')); });
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-done')); });

    await act(async () => { fireEvent.click(screen.getByTestId('selected-ticket-ref-123')); });
    expect(screen.queryByTestId('selected-ticket-ref-123')).toBeNull();

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '不引用那张单了' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(1));
    const clearBody = JSON.parse(String(mockAskStream.mock.calls[0][1].body));
    expect(clearBody.reference_ticket_id).toBe(0);
    expect(clearBody.reference_ticket_ids).toEqual([]);
    await flush();

    await act(async () => { fireEvent.change(input, { target: { value: '再问一个普通问题' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(2));
    expect(JSON.parse(String(mockAskStream.mock.calls[1][1].body)).reference_ticket_id).toBeUndefined();
    expect(JSON.parse(String(mockAskStream.mock.calls[1][1].body)).reference_ticket_ids).toBeUndefined();
    await flush();
  });

  it('历史工单选择器支持关键词搜索', async () => {
    mockListRefTickets.mockImplementation((kw?: string) => Promise.resolve(
      kw && kw.trim() ? REF_TICKETS.filter((t) => t.title.includes(kw.trim())) : REF_TICKETS,
    ));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });
    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());

    const search = within(picker).getByTestId('ticket-ref-search');
    await act(async () => { fireEvent.change(search, { target: { value: '导出' } }); });
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-124')).toBeTruthy());
    await waitFor(() => expect(within(picker).queryByTestId('ticket-ref-item-123')).toBeNull());
    expect(mockListRefTickets).toHaveBeenLastCalledWith('导出');

    await act(async () => { fireEvent.change(search, { target: { value: '不存在' } }); });
    await waitFor(() => expect(within(picker).getByText('没有匹配的历史工单')).toBeTruthy());
  });

  it('引用历史工单与普通工具互斥：选普通工具后清除引用并在发送时带 0', async () => {
    mockListSkills.mockResolvedValue([VERSION_SKILL]);
    mockListRefTickets.mockResolvedValue(REF_TICKETS);
    mockAskStream.mockResolvedValue(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '查到了。'],
      ['result', { action: 'answer', message: '查到了。' }],
      ['done', {}],
    ]));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    let panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });
    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-item-123')); });
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-done')); });
    expect(screen.getByTestId('selected-ticket-ref-123')).toBeTruthy();

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-usp_version_lookup')); });
    expect(screen.queryByTestId('selected-ticket-ref-123')).toBeNull();
    expect(screen.getByTestId('selected-skill')).toBeTruthy();

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '2.10.3支持吗' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(1));
    const body = JSON.parse(String(mockAskStream.mock.calls[0][1].body));
    expect(body.skill_id).toBe('usp_version_lookup');
    expect(body.reference_ticket_id).toBe(0);
    expect(body.reference_ticket_ids).toEqual([]);
    await flush();
  });


  it('可同时引用多张工单（最多 3 张），发送携带 reference_ticket_ids，移除单张只更新剩余列表', async () => {
    mockListSkills.mockResolvedValue([]);
    mockListRefTickets.mockResolvedValue(REF_TICKETS);
    mockAskStream.mockImplementation(() => Promise.resolve(sseResponse([
      ['message_created', { message_id: 66 }],
      ['token', '好。'],
      ['result', { action: 'answer', message: '好。' }],
      ['done', {}],
    ])));
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });
    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());

    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-item-123')); });
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-item-124')); });
    // 选择器仍打开，可继续多选；两张都已选中
    expect(within(picker).getByTestId('ticket-ref-item-123').getAttribute('aria-pressed')).toBe('true');
    expect(within(picker).getByTestId('ticket-ref-item-124').getAttribute('aria-pressed')).toBe('true');
    expect(within(picker).getByTestId('ticket-ref-hint').textContent).toContain('已选 2/3');
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-done')); });

    expect(screen.getByTestId('selected-ticket-ref-123')).toBeTruthy();
    expect(screen.getByTestId('selected-ticket-ref-124')).toBeTruthy();

    const input = screen.getByTestId('chat-input');
    await act(async () => { fireEvent.change(input, { target: { value: '对比这两张单的进展' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(1));
    const body1 = JSON.parse(String(mockAskStream.mock.calls[0][1].body));
    expect(body1.reference_ticket_ids).toEqual([123, 124]);
    expect(body1.reference_ticket_id).toBe(123); // 旧字段取首张兼容
    await flush();

    // 移除其中一张：只更新剩余列表（不发清除标记）
    await act(async () => { fireEvent.click(screen.getByTestId('selected-ticket-ref-123')); });
    expect(screen.queryByTestId('selected-ticket-ref-123')).toBeNull();
    expect(screen.getByTestId('selected-ticket-ref-124')).toBeTruthy();
    await act(async () => { fireEvent.change(input, { target: { value: '只看第二张' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(2));
    const body2 = JSON.parse(String(mockAskStream.mock.calls[1][1].body));
    expect(body2.reference_ticket_ids).toEqual([124]);
    expect(body2.reference_ticket_id).toBe(124);
    await flush();

    // 移除最后一张：下一轮显式清除
    await act(async () => { fireEvent.click(screen.getByTestId('selected-ticket-ref-124')); });
    await act(async () => { fireEvent.change(input, { target: { value: '不引用了' } }); });
    await act(async () => { fireEvent.click(screen.getByTestId('chat-send')); });
    await waitFor(() => expect(mockAskStream).toHaveBeenCalledTimes(3));
    const body3 = JSON.parse(String(mockAskStream.mock.calls[2][1].body));
    expect(body3.reference_ticket_ids).toEqual([]);
    expect(body3.reference_ticket_id).toBe(0);
    await flush();
  });

  it('最多引用 3 张：达到上限后第 4 张不可再选', async () => {
    mockListSkills.mockResolvedValue([]);
    mockListRefTickets.mockResolvedValue(REF_TICKETS);
    storeRef = useWorkbenchStore as unknown as typeof storeRef;
    renderPanel();
    await waitFor(() => expect(mockListSkills).toHaveBeenCalled());

    await act(async () => { fireEvent.click(screen.getByTestId('skills-entry')); });
    const panel = await screen.findByTestId('skills-panel');
    await act(async () => { fireEvent.click(within(panel).getByTestId('skill-reference_ticket')); });
    const picker = await screen.findByTestId('ticket-ref-picker');
    await waitFor(() => expect(within(picker).getByTestId('ticket-ref-item-123')).toBeTruthy());

    for (const id of [123, 124, 125]) {
      await act(async () => { fireEvent.click(within(picker).getByTestId(`ticket-ref-item-${id}`)); });
    }
    expect(within(picker).getByTestId('ticket-ref-hint').textContent).toContain('已选 3/3');
    const fourth = within(picker).getByTestId('ticket-ref-item-126');
    expect(fourth.className).toContain('is-disabled');
    await act(async () => { fireEvent.click(fourth); });
    await act(async () => { fireEvent.click(within(picker).getByTestId('ticket-ref-done')); });

    expect(screen.getByTestId('selected-ticket-ref-123')).toBeTruthy();
    expect(screen.getByTestId('selected-ticket-ref-124')).toBeTruthy();
    expect(screen.getByTestId('selected-ticket-ref-125')).toBeTruthy();
    expect(screen.queryByTestId('selected-ticket-ref-126')).toBeNull();
  });
});
