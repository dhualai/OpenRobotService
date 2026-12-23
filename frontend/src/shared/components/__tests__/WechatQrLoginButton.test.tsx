// 微信扫码登录按钮（ORS-1521 二期）：弹窗流程行为用例。
// 只认行为：enabled 控制显隐、点击同步开弹窗并跳 qrconnect、同源 postMessage 透传 ticket、
// 跨源/错误类型忽略、回调 error 展示、弹窗被拦截与手动关闭提示。
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const { mockRequest } = vi.hoisted(() => ({ mockRequest: vi.fn() }));

vi.mock('@/api/client', () => ({
  createRequest: vi.fn(() => mockRequest),
}));

interface FakePopup {
  closed: boolean;
  location: { href: string };
  document: { title: string; body: { textContent: string; style: { cssText: string } } };
  close: () => void;
}

function makePopup(): FakePopup {
  const popup: FakePopup = {
    closed: false,
    location: { href: '' },
    document: { title: '', body: { textContent: '', style: { cssText: '' } } },
    close: () => { popup.closed = true; },
  };
  return popup;
}

const AUTH_URL = 'https://open.weixin.qq.com/connect/qrconnect?appid=wx-open&scope=snsapi_login&state=s1#wechat_redirect';

function mockEndpoints(enabled: boolean, url = AUTH_URL) {
  mockRequest.mockImplementation((path: string) => {
    if (path === '/wechat/qr/status') return Promise.resolve({ enabled });
    if (path === '/wechat/qr/authorize') return Promise.resolve({ url });
    return Promise.resolve({});
  });
}

function postResult(data: Record<string, unknown>, origin = window.location.origin) {
  act(() => {
    window.dispatchEvent(new MessageEvent('message', { origin, data }));
  });
}

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
  vi.restoreAllMocks();
  mockRequest.mockReset();
});

describe('WechatQrLoginButton', () => {
  it('后端未启用时整块不渲染', async () => {
    mockEndpoints(false);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    const { container } = render(<WechatQrLoginButton onTicket={() => {}} />);
    await waitFor(() => expect(mockRequest).toHaveBeenCalledWith('/wechat/qr/status', { skipAuth: true }));
    expect(container.querySelector('[data-testid="wechat-qr-login"]')).toBeNull();
  });

  it('启用后渲染按钮，点击同步开弹窗并跳转 qrconnect 地址', async () => {
    mockEndpoints(true);
    const popup = makePopup();
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    render(<WechatQrLoginButton onTicket={() => {}} />);
    const btn = await screen.findByRole('button', { name: '微信扫码登录' });
    fireEvent.click(btn);
    expect(openSpy).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(popup.location.href).toBe(AUTH_URL));
    expect(mockRequest).toHaveBeenCalledWith('/wechat/qr/authorize', { method: 'POST', skipAuth: true });
    expect(screen.getByText('正在等待微信扫码…')).not.toBeNull();
  });

  it('同源回调 postMessage 透传一次性 ticket', async () => {
    mockEndpoints(true);
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    const onTicket = vi.fn().mockResolvedValue(undefined);
    render(<WechatQrLoginButton onTicket={onTicket} />);
    fireEvent.click(await screen.findByRole('button', { name: '微信扫码登录' }));
    await waitFor(() => expect(popup.location.href).toBe(AUTH_URL));
    postResult({ type: 'ors-wechat-qr-result', ticket: 'ticket-123', error: '' });
    await waitFor(() => expect(onTicket).toHaveBeenCalledWith('ticket-123'));
    await waitFor(() => expect(screen.getByRole('button', { name: '微信扫码登录' })).not.toBeNull());
  });

  it('忽略跨源或类型不匹配的消息', async () => {
    mockEndpoints(true);
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    const onTicket = vi.fn();
    render(<WechatQrLoginButton onTicket={onTicket} />);
    fireEvent.click(await screen.findByRole('button', { name: '微信扫码登录' }));
    await waitFor(() => expect(popup.location.href).toBe(AUTH_URL));
    postResult({ type: 'ors-wechat-qr-result', ticket: 'evil' }, 'https://evil.example');
    postResult({ type: 'other-type', ticket: 'evil' });
    expect(onTicket).not.toHaveBeenCalled();
    expect(screen.getByText('正在等待微信扫码…')).not.toBeNull();
  });

  it('回调带回错误文案时展示并复位可重试', async () => {
    mockEndpoints(true);
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    const onTicket = vi.fn();
    render(<WechatQrLoginButton onTicket={onTicket} />);
    fireEvent.click(await screen.findByRole('button', { name: '微信扫码登录' }));
    await waitFor(() => expect(popup.location.href).toBe(AUTH_URL));
    postResult({ type: 'ors-wechat-qr-result', ticket: '', error: '登录会话已失效，请重新扫码' });
    await waitFor(() => expect(screen.getByText('登录会话已失效，请重新扫码')).not.toBeNull());
    expect(onTicket).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '微信扫码登录' })).not.toBeNull();
  });

  it('弹窗被浏览器拦截时给出提示且不进入等待态', async () => {
    mockEndpoints(true);
    vi.spyOn(window, 'open').mockReturnValue(null);
    const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
    render(<WechatQrLoginButton onTicket={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: '微信扫码登录' }));
    await waitFor(() => expect(screen.getByText('登录窗口被浏览器拦截，请允许本站弹出窗口后重试')).not.toBeNull());
    expect(screen.getByRole('button', { name: '微信扫码登录' })).not.toBeNull();
  });

  it('用户手动关闭弹窗未走回调时提示已取消', async () => {
    vi.useFakeTimers();
    try {
      mockEndpoints(true);
      const popup = makePopup();
      vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
      const { default: WechatQrLoginButton } = await import('@/shared/components/WechatQrLoginButton');
      render(<WechatQrLoginButton onTicket={() => {}} />);
      // 等待状态请求（flush microtasks）
      await act(async () => { await Promise.resolve(); });
      const btn = screen.queryByRole('button', { name: '微信扫码登录' });
      expect(btn).not.toBeNull();
      fireEvent.click(btn!);
      await act(async () => { await Promise.resolve(); });
      popup.closed = true;
      act(() => { vi.advanceTimersByTime(600); });
      act(() => { vi.advanceTimersByTime(400); });
      expect(screen.getByText('已取消微信扫码登录')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
