// 谷歌登录按钮（ORS-1521）：直接 OAuth 弹窗流程（不再加载 GIS 脚本）
// 只认行为：点击立即开弹窗、回调同源 postMessage 透传凭据、state/来源校验、弹窗被拦截与取消提示。
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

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

const REDIRECT_URI = 'https://usp.ep-zl.com/t/app/google-oauth-callback.html';

function clickGoogleButton() {
  fireEvent.click(screen.getByRole('button', { name: '使用 Google 账号登录' }));
}

function getStateFromUrl(href: string): string {
  const url = new URL(href);
  return url.searchParams.get('state') || '';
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
});

describe('GoogleLoginButton', () => {
  it('clientId 未配置时整块不渲染', async () => {
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const { container } = render(<GoogleLoginButton onCredential={() => {}} clientId="" />);
    expect(container.querySelector('[data-testid="google-login"]')).toBeNull();
  });

  it('点击立即打开 Google 授权弹窗，不加载任何 Google 脚本', async () => {
    const popup = makePopup();
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" redirectUri={REDIRECT_URI} />);
    // 不再依赖 GIS 脚本：页面无 accounts.google.com 脚本节点
    expect(document.querySelectorAll('script[src*="accounts.google.com"]').length).toBe(0);
    clickGoogleButton();
    expect(openSpy).toHaveBeenCalledTimes(1);
    const url = new URL(popup.location.href);
    expect(url.origin + url.pathname).toBe('https://accounts.google.com/o/oauth2/v2/auth');
    expect(url.searchParams.get('client_id')).toBe('cid-123');
    expect(url.searchParams.get('redirect_uri')).toBe(REDIRECT_URI);
    expect(url.searchParams.get('response_type')).toBe('id_token');
    expect(url.searchParams.get('scope')).toBe('openid email profile');
    expect(url.searchParams.get('state')).toBeTruthy();
    expect(screen.getByText('正在等待 Google 登录…')).not.toBeNull();
  });

  it('同源回调 postMessage 校验 state 后透传 id_token', async () => {
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const onCredential = vi.fn().mockResolvedValue(undefined);
    render(<GoogleLoginButton onCredential={onCredential} clientId="cid-123" redirectUri={REDIRECT_URI} />);
    clickGoogleButton();
    const state = getStateFromUrl(popup.location.href);
    postResult({ type: 'ors-google-oauth-result', idToken: 'jwt-token', state, error: '' });
    await waitFor(() => expect(onCredential).toHaveBeenCalledWith('jwt-token'));
    await waitFor(() => expect(screen.getByRole('button', { name: '使用 Google 账号登录' })).not.toBeNull());
  });

  it('忽略跨源或 state 不匹配的回调消息', async () => {
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const onCredential = vi.fn();
    render(<GoogleLoginButton onCredential={onCredential} clientId="cid-123" redirectUri={REDIRECT_URI} />);
    clickGoogleButton();
    const state = getStateFromUrl(popup.location.href);
    // 来源不是本站
    postResult({ type: 'ors-google-oauth-result', idToken: 'evil', state, error: '' }, 'https://evil.example');
    // state 不匹配
    postResult({ type: 'ors-google-oauth-result', idToken: 'evil', state: 'wrong-state', error: '' });
    expect(onCredential).not.toHaveBeenCalled();
    expect(screen.getByText('正在等待 Google 登录…')).not.toBeNull();
  });

  it('用户拒绝授权回调 error=access_denied 时提示已取消并可重试', async () => {
    const popup = makePopup();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const onCredential = vi.fn();
    render(<GoogleLoginButton onCredential={onCredential} clientId="cid-123" redirectUri={REDIRECT_URI} />);
    clickGoogleButton();
    const state = getStateFromUrl(popup.location.href);
    postResult({ type: 'ors-google-oauth-result', idToken: '', state, error: 'access_denied' });
    await waitFor(() => expect(screen.getByText('已取消 Google 登录')).not.toBeNull());
    expect(onCredential).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '使用 Google 账号登录' })).not.toBeNull();
  });

  it('弹窗被浏览器拦截时给出提示且不进入等待态', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null);
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" redirectUri={REDIRECT_URI} />);
    clickGoogleButton();
    await waitFor(() => expect(screen.getByText('登录窗口被浏览器拦截，请允许本站弹出窗口后重试')).not.toBeNull());
    expect(screen.getByRole('button', { name: '使用 Google 账号登录' })).not.toBeNull();
  });

  it('用户手动关闭弹窗未走回调时提示已取消', async () => {
    vi.useFakeTimers();
    try {
      const popup = makePopup();
      vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
      const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
      render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" redirectUri={REDIRECT_URI} />);
      clickGoogleButton();
      popup.closed = true;
      act(() => { vi.advanceTimersByTime(600); });
      act(() => { vi.advanceTimersByTime(400); });
      expect(screen.getByText('已取消 Google 登录')).not.toBeNull();
      expect(screen.getByRole('button', { name: '使用 Google 账号登录' })).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
