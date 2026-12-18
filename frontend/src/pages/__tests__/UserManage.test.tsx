// 用户管理列表排序：默认按微信关注时间倒序（最新在前），可切「用户名」A→Z。
// 规则持久化到本机 —— 后台改用户信息（列表重拉）、切走再回来顺序都不变，直到手动改。
// 断言都从渲染结果出发（卡片标题的 DOM 顺序、localStorage），不直接测内部函数。
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import globalStyles from '@/shared/styles/global.css?raw';

// 必须 hoisted：@/api/profile 在 import 期就会调一次 createRequest()，而 vi.mock 工厂
// 会在那个时刻求值，普通顶层 const 还处在 TDZ
const mockRequest = vi.hoisted(() => vi.fn());

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  createRequest: () => mockRequest,
}));

// 编辑弹层才用到的选项接口：用例不打开弹层，给最小桩（头像 URL 等真实实现照用）
vi.mock('@/api/profile', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/profile')>()),
  getProfileOptions: () => Promise.resolve({}),
}));

// Popup/Dialog 只在 visible 时渲染子树（与 tdesign 一致）
vi.mock('tdesign-mobile-react', () => ({
  Toast: vi.fn(),
  Loading: ({ text }: { text?: ReactNode }) => <div data-testid="loading">{text}</div>,
  Popup: ({ children, visible }: { children?: ReactNode; visible?: boolean }) =>
    visible ? <div data-testid="popup">{children}</div> : null,
  Dialog: ({ children, visible }: { children?: ReactNode; visible?: boolean }) =>
    visible ? <div data-testid="dialog">{children}</div> : null,
  BackTop: () => null,
}));

import UserManage from '../admin/UserManage';
import { useAuthStore } from '@/stores/auth';

interface UserRow {
  id: string;
  username: string;
  name?: string | null;
  status?: string;
  department?: string | null;
  job_level?: number;
  subscribe_time?: number | null;
  responsibility_modules?: Record<string, Record<string, string[]>>;
  usp_product_visible?: boolean | null;
}

const mkUser = (over: Partial<UserRow> & { id: string; username: string }): UserRow => ({
  status: 'active',
  job_level: 1,
  ...over,
});

// 三人：李四关注最晚、张三次之、王五无关注时间（手工账号/未关注/无快照）→ 默认应为 李四 > 张三 > 王五
const USERS: UserRow[] = [
  mkUser({ id: 'u1', username: 'zhang_san', name: '张三', subscribe_time: 111 }),
  mkUser({ id: 'u2', username: 'li_si', name: '李四', subscribe_time: 333 }),
  mkUser({ id: 'u3', username: 'wang_wu', name: '王五', subscribe_time: null }),
];

interface ProjectRow {
  id: string;
  project_code: string;
  name: string;
}

const setup = (users: UserRow[] = USERS, projects: ProjectRow[] = []) => {
  mockRequest.mockImplementation((url: string, options?: { method?: string }) => {
    if (url.startsWith('/users/?')) return Promise.resolve(users);
    if (url.endsWith('/detail')) return Promise.resolve(users.find((user) => url.includes(user.username)));
    if (url === '/users/invites') {
      if (options?.method === 'POST') return Promise.resolve({ code: 0, codes: ['ORS-AAAA-BBBB'] });
      return Promise.resolve([]);
    }
    // 角色 / 项目 / 权限名称查找表
    if (url === '/roles/' || url === '/permissions/') return Promise.resolve([]);
    if (url.startsWith('/projects/')) return Promise.resolve(projects);
    return Promise.resolve(null);
  });
  return render(
    <MemoryRouter>
      <UserManage />
    </MemoryRouter>
  );
};

// 列表按 DOM 顺序取卡片标题（姓名）：按组件声明的 testid 取，不认样式类名
const renderedNames = () =>
  screen.getAllByTestId('user-card-title').map((el) => el.textContent ?? '');

describe('用户管理列表排序', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    // 真 auth store：admin 权限码直通，判断逻辑与线上一致
    useAuthStore.setState({ username: 'admin', permissions: ['admin'] });
  });

  it('责任模块允许标签和长文本换行，且不影响其他标签', async () => {
    const product = 'ProductName'.repeat(12);
    const modules = ['用户管理', '权限配置', 'ResponsibilityModule'.repeat(12)];
    const styleElement = document.createElement('style');
    styleElement.textContent = globalStyles.match(/\.mac-chip\s*\{[^}]+\}|\.mac-user-card__module[^{}]*\{[^}]+\}/g)?.join('\n') ?? '';
    document.head.appendChild(styleElement);

    try {
      setup([mkUser({
        id: 'u1', username: 'zhang_san', name: '张三',
        responsibility_modules: { [product]: { 后台管理: modules } },
      })]);

      const productChip = await screen.findByText(product);
      expect(productChip).toHaveClass('mac-user-card__module');
      expect(getComputedStyle(productChip).flexWrap).toBe('wrap');
      for (const chip of [productChip, ...modules.map((module) => screen.getByText(module))]) {
        const style = getComputedStyle(chip);
        expect(style.minWidth).toBe('0');
        expect(style.maxWidth).toBe('100%');
        expect(style.boxSizing).toBe('border-box');
        expect(style.whiteSpace).toBe('normal');
        expect(style.overflowWrap).toBe('anywhere');
      }
      expect(getComputedStyle(screen.getByText('一线')).whiteSpace).toBe('nowrap');
    } finally {
      styleElement.remove();
    }
  });

  it('默认按关注时间倒序：最新关注在前，无关注时间的排最后', async () => {
    setup();
    await waitFor(() => expect(renderedNames()).toEqual(['李四', '张三', '王五']));

    // 默认选中「关注时间」；有数据的卡片上带日期 chip（无数据的王五没有）
    expect(screen.getByRole('button', { name: '关注时间' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getAllByText(/^关注 \d{4}\/\d{2}\/\d{2}$/)).toHaveLength(2);
  });

  it('切到「用户名」按账号名 A→Z，并持久化到本机', async () => {
    setup();
    await waitFor(() => expect(renderedNames()).toEqual(['李四', '张三', '王五']));

    fireEvent.click(screen.getByRole('button', { name: '用户名' }));
    // li_si < wang_wu < zhang_san
    expect(renderedNames()).toEqual(['李四', '王五', '张三']);
    expect(screen.getByRole('button', { name: '用户名' }).getAttribute('aria-pressed')).toBe('true');
    expect(localStorage.getItem('admin_user_manage_sort')).toBe('username');
  });

  it.each([
    [true, 'show', 'default', null],
    [null, 'default', 'hide', false],
    [false, 'hide', 'show', true],
  ])('编辑 USP 三态覆盖 %s 并提交 %s → %s', async (override, initial, selected, expected) => {
    setup([mkUser({ id: 'u1', username: 'viewer', name: '查看者', usp_product_visible: override })]);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    const select = await screen.findByRole('combobox', { name: 'USP 产品可见性' });
    expect(screen.getByText(/同时控制 USP 调度产品与 ORS 服务号/)).toBeInTheDocument();
    expect(select).toHaveValue(initial);
    fireEvent.change(select, { target: { value: selected } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mockRequest).toHaveBeenCalledWith('/users/viewer', expect.objectContaining({
      method: 'PUT', body: expect.any(String),
    })));
    const call = mockRequest.mock.calls.find(([, options]) => options?.method === 'PUT');
    expect(JSON.parse(call?.[1].body)).toHaveProperty('usp_product_visible', expected);
  });

  it('新建用户默认遵循部门策略，也可显式显示 USP', async () => {
    setup([]);
    const createButton = await screen.findByRole('button', { name: '新建用户' });
    await act(async () => { fireEvent.click(createButton); });
    const select = screen.getByRole('combobox', { name: 'USP 产品可见性' });
    expect(select).toHaveValue('default');
    expect(screen.getByRole('option', { name: '显示（仅在职用户）' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: '隐藏' })).toBeInTheDocument();
  });

  it('邀请码绑定项目支持按名称/编码模糊搜索下拉，提交项目 id 并可清空', async () => {
    setup([], [
      { id: 'p-xqe', project_code: 'xqe', name: 'XQE 产线' },
      { id: 'p-mes', project_code: 'mes', name: 'MES 项目' },
    ]);
    fireEvent.click(await screen.findByRole('button', { name: '邀请码' }));
    const trigger = await screen.findByRole('button', { name: /搜索项目名称\/编码/ });
    fireEvent.click(trigger);

    // 下拉面板按名称/编码模糊过滤
    const search = screen.getByPlaceholderText('搜索项目名称或编码…');
    fireEvent.change(search, { target: { value: 'xqe' } });
    expect(screen.getByText('XQE 产线（xqe）')).toBeInTheDocument();
    expect(screen.queryByText('MES 项目（mes）')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('XQE 产线（xqe）'));
    // 选中后触发器显示名称（编码）
    expect(screen.getByRole('button', { name: /XQE 产线（xqe）/ })).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('invite-generate'));
    await waitFor(() => expect(mockRequest.mock.calls.some(([url, opts]) => url === '/users/invites' && opts?.method === 'POST')).toBe(true));
    const call = mockRequest.mock.calls.find(([url, opts]) => url === '/users/invites' && opts?.method === 'POST');
    expect(JSON.parse((call?.[1] as { body: string }).body)).toHaveProperty('project_id', 'p-xqe');

    // 选填字段可清空：重新打开下拉点「清空选择」后回到 placeholder
    fireEvent.click(screen.getByRole('button', { name: /XQE 产线（xqe）/ }));
    fireEvent.click(screen.getByText('清空选择'));
    expect(screen.getByRole('button', { name: /搜索项目名称\/编码/ })).toBeInTheDocument();
  });

  it('无用户管理写权限时不提供可见性覆盖，也不随资料编辑提交覆盖', async () => {
    useAuthStore.setState({ username: 'viewer', permissions: [] });
    setup([mkUser({ id: 'u1', username: 'viewer', usp_product_visible: true })]);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    await screen.findByRole('button', { name: '保存' });
    expect(screen.queryByRole('combobox', { name: 'USP 产品可见性' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mockRequest.mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(true));
    const call = mockRequest.mock.calls.find(([, options]) => options?.method === 'PUT');
    expect(JSON.parse(call?.[1].body)).not.toHaveProperty('usp_product_visible');
  });

  it('切走再回来、期间后台改过用户资料：排序规则与顺序都不变', async () => {
    localStorage.setItem('admin_user_manage_sort', 'username');
    const { unmount } = setup();
    await waitFor(() => expect(renderedNames()).toEqual(['李四', '王五', '张三']));

    unmount(); // 离开页面

    // 回来时列表已重拉：王五改过姓名/部门（排序键 username 未变）→ 顺序不跳、仍按用户名排
    setup(USERS.map((u) => (u.id === 'u3' ? { ...u, name: '王小五', department: '交付部' } : u)));
    await waitFor(() => expect(renderedNames()).toEqual(['李四', '王小五', '张三']));
    expect(screen.getByRole('button', { name: '用户名' }).getAttribute('aria-pressed')).toBe('true');
  });
});
