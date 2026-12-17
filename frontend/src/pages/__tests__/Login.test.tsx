import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

// Mock react-router-dom 的 useNavigate
const mockNavigate = vi.fn();
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

// 仅用到 Toast
vi.mock('tdesign-mobile-react', () => ({
  Toast: vi.fn(),
}));

// Mock API
vi.mock('@/api/client', () => ({
  createRequest: vi.fn(() =>
    vi.fn().mockResolvedValue({
      access_token: 'test-access',
      refresh_token: 'test-refresh',
      expires_in: 3600,
    }),
  ),
}));

// Mock auth store
const mockLogin = vi.fn();
// 可切换的登录态：模拟 checkLoginStatus 用 localStorage 旧 token 乐观恢复出的「已登录」
let mockIsLoggedIn = false;
vi.mock('@/stores/auth', () => ({
  // 登录页会用它判断「刚登出」场景，不导出会在渲染时直接抛错
  isManualLogout: () => false,
  useAuthStore: (selector?: (s: Record<string, unknown>) => unknown) => {
    const state = { login: mockLogin, isLoggedIn: mockIsLoggedIn };
    if (selector) return selector(state);
    return state;
  },
}));

import Login from '../../pages/Login';

describe('Login', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockNavigate.mockClear();
    mockLogin.mockClear();
  });

  it('渲染品牌标题与副标题', () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );
    expect(screen.getByText('OpenRobotService')).toBeInTheDocument();
    expect(screen.getByText(/机器人开源平台/)).toBeInTheDocument();
  });

  it('隐私政策与服务条款链接指向部署前缀下的静态页（ORS-1521）', () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );
    const link = screen.getByRole('link', { name: '隐私政策与服务条款' });
    expect(link.getAttribute('href')).toBe(`${import.meta.env.BASE_URL}privacy.html`);
    expect(link.getAttribute('target')).toBe('_blank');
  });

  it('包含账号与密码输入框', () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );
    const inputs = document.querySelectorAll('input');
    expect(inputs.length).toBeGreaterThanOrEqual(2);
  });

  it('密码默认掩码，点击眼睛可切换显隐', () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );
    expect(document.querySelector('input[type="password"]')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '显示密码' }));
    expect(document.querySelector('input[type="text"]')).toBeTruthy();
    expect(screen.getByRole('button', { name: '隐藏密码' })).toBeInTheDocument();
  });

  it('空表单提交给出提示且不导航', () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );
    fireEvent.submit(document.querySelector('form') as HTMLFormElement);
    expect(mockNavigate).not.toHaveBeenCalled();
  });
});

describe('邀请码注册（ORS-1250）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockNavigate.mockClear();
    mockLogin.mockClear();
  });

  const renderLogin = () =>
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );

  const fill = (testid: string, value: string) => {
    fireEvent.change(document.querySelector(`[data-testid="${testid}"]`) as HTMLInputElement, {
      target: { value },
    });
  };

  it('网页版显示注册切换入口，切换后展示注册表单与必填项', () => {
    renderLogin();
    fireEvent.click(screen.getByTestId('login-mode-toggle'));
    // 注册视图：账号/密码/确认/邀请码（邮箱选填）
    expect(screen.getByTestId('register-username')).toBeInTheDocument();
    expect(screen.getByTestId('register-password')).toBeInTheDocument();
    expect(screen.getByTestId('register-confirm')).toBeInTheDocument();
    expect(screen.getByTestId('register-invite')).toBeInTheDocument();
    expect(screen.getByTestId('register-email')).toBeInTheDocument();
    // 可切回登录
    fireEvent.click(screen.getByTestId('login-mode-toggle'));
    expect(screen.getByTestId('login-username')).toBeInTheDocument();
  });

  it('两次密码不一致提示且不提交', () => {
    renderLogin();
    fireEvent.click(screen.getByTestId('login-mode-toggle'));
    fill('register-username', 'alice');
    fill('register-password', 'password123');
    fill('register-confirm', 'password456');
    fill('register-invite', 'ORS-TEST-CODE');
    fireEvent.submit(document.querySelector('form') as HTMLFormElement);
    expect(mockLogin).not.toHaveBeenCalled();
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('填写完整提交后调 /register 并直接登录跳转', async () => {
    renderLogin();
    fireEvent.click(screen.getByTestId('login-mode-toggle'));
    fill('register-username', 'alice');
    fill('register-name', 'Alice');
    fill('register-email', 'alice@example.com');
    fill('register-password', 'password123');
    fill('register-confirm', 'password123');
    fill('register-invite', 'ORS-TEST-CODE');
    fireEvent.submit(document.querySelector('form') as HTMLFormElement);
    // login(data, username)：注册成功即写入登录态（后端注册接口直接返回 Token）
    await waitFor(() => expect(mockLogin).toHaveBeenCalledWith(expect.anything(), 'alice'));
    expect(mockNavigate).toHaveBeenCalled();
  });
});

describe('?debug 账密通道（网页版登录修复）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockNavigate.mockClear();
    mockLogin.mockClear();
    mockIsLoggedIn = false;
  });

  const renderAt = (url: string) =>
    render(
      <MemoryRouter initialEntries={[url]}>
        <Login />
      </MemoryRouter>,
    );

  it('已登录脏态 + ?debug=true：停留账密表单，不被 navigate 带走', () => {
    // 模拟 checkLoginStatus 用 localStorage 里过期/串环境的旧 token 乐观恢复出 isLoggedIn=true
    mockIsLoggedIn = true;
    renderAt('/login?debug=true');
    // 表单可见，且没有被自动 navigate 到来源页（否则用户永远见不到 debug 表单，
    // 业务请求 401 → 刷新失败 → 被兜底整页带走）
    expect(screen.getByTestId('login-username')).toBeInTheDocument();
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('已登录且无 ?debug：保持原回跳行为（自动回来源页）', async () => {
    mockIsLoggedIn = true;
    renderAt('/login');
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/call', { replace: true }));
  });
});
