// 历史工单列表「返回恢复滚动位置」（ORS-1447）行为测试：
//   ① 点进详情前捕获 scrollTop + 已加载深度（两个入口：行点击 / 参与人头像）
//   ② 返回列表：先补拉到原深度（触底加载列表不补拉撑不起旧位置），再写回 scrollTop，存档一次性消费
//   ③ 顶部（scrollTop=0）存档不引发无谓补拉，直接消费
//   ④ 无存档：正常首拉，零开销
// 打桩边界：网络层（@/api/ai、@/api/taskFollow）打桩不触网；tdesign 只留最小替身
//（真实 tdesign 会让本文件收集阶段卡住，与 HistoryTickets.favorite.test.tsx 同因同解）；
// jsdom 无布局，滚动容器 .history-tickets__viewport 的高度用 defineProperty 桩。
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';

const mockQaListTickets = vi.fn();
const mockToggleTaskFollow = vi.fn();
const mockNavigateInWechat = vi.fn();

vi.mock('@/api/ai', () => ({
  qaListTickets: (...args: unknown[]) => mockQaListTickets(...args),
}));

vi.mock('@/api/taskFollow', () => ({
  toggleTaskFollow: (...args: unknown[]) => mockToggleTaskFollow(...args),
}));

vi.mock('@/shared/utils/wechatJsSdk', () => ({
  navigateInWechat: (...args: unknown[]) => mockNavigateInWechat(...args),
}));

vi.mock('tdesign-mobile-react', () => ({
  Loading: ({ text }: { text?: string }) => <div>{text}</div>,
  Toast: vi.fn(),
  Button: ({ children }: { children?: ReactNode }) => <button type="button">{children}</button>,
  Popup: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  DialogPlugin: { confirm: vi.fn() },
}));

import HistoryTickets from '../call/HistoryTickets';
import { CALL_HISTORY_SCROLL_KEY } from '../call/callHistoryScroll';
import type { AiTicketBrief } from '@/api/ai';
import { useAuthStore } from '@/stores/auth';

const makeTicket = (id: number, over: Partial<AiTicketBrief> = {}): AiTicketBrief => ({
  id,
  // session_id 必填（缺了会放宽推导类型，tsc -b 报 TS2322），见 favorite 测试同款注释
  session_id: `sess-${id}`,
  title: `工单标题-${id}`,
  status: 'new',
  type: 'problem',
  created_at: '2026-10-01 08:00:00',
  is_followed: false,
  ...over,
});

const PAGE = 20;
const TOTAL = 100;
// 第 n 页（skip 起始）的 20 条；断言补拉次数/游标用
const pageOf = (skip: number) => ({
  data: {
    items: Array.from({ length: PAGE }, (_, i) => makeTicket(skip + i + 1)),
    total: TOTAL,
    by_status: { new: TOTAL },
    active_total: TOTAL,
  },
});

const renderPage = () =>
  render(
    <MemoryRouter>
      <HistoryTickets />
    </MemoryRouter>,
  );

/** 给渲染出的滚动容器打高度/scrollTop 桩（jsdom 无布局） */
const stubViewport = (opts: { scrollTop?: number } = {}) => {
  const el = document.querySelector<HTMLElement>('.history-tickets__viewport');
  if (!el) throw new Error('viewport 未渲染');
  let top = opts.scrollTop ?? 0;
  Object.defineProperty(el, 'scrollTop', {
    get: () => top,
    set: (v: number) => { top = v; },
    configurable: true,
  });
  Object.defineProperty(el, 'scrollHeight', { value: 20000, configurable: true });
  Object.defineProperty(el, 'clientHeight', { value: 600, configurable: true });
  return el;
};

const readStore = () => sessionStorage.getItem(CALL_HISTORY_SCROLL_KEY);
const skipsOfCalls = () => mockQaListTickets.mock.calls.map((c) => c[0] as number);

beforeEach(() => {
  sessionStorage.clear();
  document.body.innerHTML = '';
  useAuthStore.setState({ username: 'zhangsan', isAdmin: false, isLoggedIn: true });
  mockQaListTickets.mockReset();
  mockToggleTaskFollow.mockReset();
  mockNavigateInWechat.mockReset();
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
});

describe('历史工单列表 · 进详情前捕获滚动（ORS-1447）', () => {
  it('点工单卡片：写存档 {top, loadedCount} 并跳详情', async () => {
    const user = userEvent.setup();
    mockQaListTickets.mockResolvedValue(pageOf(0));
    renderPage();
    stubViewport({ scrollTop: 350 });

    await user.click(await screen.findByText('工单标题-1'));

    expect(mockNavigateInWechat).toHaveBeenCalledWith(expect.any(Function), '/call/ticket/db_1');
    expect(JSON.parse(readStore() || '{}')).toEqual({ top: 350, extra: { loadedCount: PAGE } });
  });

  it('点参与人头像（浮层名单项）：同样先捕获再跳详情（带讨论区定位参数）', async () => {
    const user = userEvent.setup();
    mockQaListTickets.mockResolvedValue({
      data: {
        items: [makeTicket(5, { participants: [{ username: 'zhangsan', name: '张三', comment_count: 1 }] })],
        total: 1,
        by_status: { new: 1 },
        active_total: 1,
      },
    });
    renderPage();
    stubViewport({ scrollTop: 120 });

    await screen.findByText('工单标题-5');
    // 真实链路两步：点头像按钮开浮层（stopPropagation 不进详情）→ 点浮层名单项触发 onLocate
    await user.click(screen.getByRole('button', { name: /参与人：张三/ }));
    await user.click(screen.getByText('张三'));

    expect(mockNavigateInWechat).toHaveBeenCalledWith(
      expect.any(Function),
      expect.stringMatching(/^\/call\/ticket\/db_5\?focus=discussion/),
    );
    expect(JSON.parse(readStore() || '{}')).toMatchObject({ top: 120, extra: { loadedCount: 1 } });
  });
});

describe('历史工单列表 · 返回列表恢复滚动（ORS-1447）', () => {
  it('存档深度 60：首拉后补拉两页，写回 scrollTop 并消费存档', async () => {
    mockQaListTickets.mockImplementation((skip: number) => Promise.resolve(pageOf(skip)));
    sessionStorage.setItem(CALL_HISTORY_SCROLL_KEY, JSON.stringify({ top: 300, extra: { loadedCount: 60 } }));

    renderPage();
    stubViewport({ scrollTop: 0 });

    await screen.findByText('工单标题-1'); // 首拉完成
    // 恢复完成：scrollTop 写回 + 存档一次性消费
    const el = document.querySelector<HTMLElement>('.history-tickets__viewport')!;
    await waitFor(() => expect(el.scrollTop).toBe(300), { timeout: 3000 });
    expect(readStore()).toBeNull();
    // 请求游标：首拉 0 + 补拉 20/40（到 60 条即停，不贪拉）
    expect(skipsOfCalls()).toEqual([0, 20, 40]);
  });

  it('scrollTop=0 的存档：不引发补拉，直接消费', async () => {
    mockQaListTickets.mockImplementation((skip: number) => Promise.resolve(pageOf(skip)));
    sessionStorage.setItem(CALL_HISTORY_SCROLL_KEY, JSON.stringify({ top: 0, extra: { loadedCount: 60 } }));

    renderPage();

    await screen.findByText('工单标题-1');
    await waitFor(() => expect(readStore()).toBeNull(), { timeout: 3000 });
    // 只有首拉，无补拉
    expect(skipsOfCalls()).toEqual([0]);
  });

  it('无存档：正常首拉一次，不写存档 key', async () => {
    mockQaListTickets.mockImplementation((skip: number) => Promise.resolve(pageOf(skip)));
    renderPage();

    await screen.findByText('工单标题-1');
    await waitFor(() => expect(skipsOfCalls()).toEqual([0]));
    expect(readStore()).toBeNull();
  });
});
