// 谷歌登录按钮（ORS-1521）：GIS 加载/渲染/失败降级行为
// 只认行为：按钮宿主出现（data-testid="google-login"）或整块消失；不断言实现细节。
// clientId 走 prop 注入，不 mock 模块。
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

type InitConfig = { client_id: string; callback: (r: { credential?: string }) => void };

const gisState = { initConfig: null as InitConfig | null, renderCalls: 0 };

function installGoogleApi() {
  gisState.initConfig = null;
  gisState.renderCalls = 0;
  (window as unknown as { google?: unknown }).google = {
    accounts: {
      id: {
        initialize: (config: InitConfig) => { gisState.initConfig = config; },
        renderButton: () => { gisState.renderCalls += 1; },
      },
    },
  };
}

const ERR_TEXT = 'Google 登录暂不可用，点击重试';
const DETAIL_TEXT = '无法连接 Google 服务，请检查网络或代理后点击上方按钮重试，也可以使用账号密码登录。';

function currentScript(): HTMLScriptElement {
  const scripts = document.querySelectorAll<HTMLScriptElement>('script[src*="accounts.google.com"]');
  return scripts[scripts.length - 1];
}

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
  delete (window as unknown as { google?: unknown }).google;
  document.querySelectorAll('script[src*="accounts.google.com"]').forEach((s) => s.remove());
});

describe('GoogleLoginButton', () => {
  it('clientId 未配置时整块不渲染', async () => {
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const { container } = render(<GoogleLoginButton onCredential={() => {}} clientId="" />);
    expect(container.querySelector('[data-testid="google-login"]')).toBeNull();
  });

  it('GIS 已就绪时渲染按钮并透传回调凭据', async () => {
    installGoogleApi();
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const onCredential = vi.fn();
    render(<GoogleLoginButton onCredential={onCredential} clientId="cid-123" />);
    await waitFor(() => expect(gisState.renderCalls).toBe(1));
    expect(gisState.initConfig?.client_id).toBe('cid-123');
    expect(document.querySelector('[data-testid="google-login"]')).not.toBeNull();
    // 自绘视觉层文案可见（样式与登录页同款；点击由透明 GIS iframe 承接）
    expect(screen.getByText('使用 Google 账号登录')).not.toBeNull();
    // GIS 回调携带 credential → onCredential 透传
    gisState.initConfig?.callback({ credential: 'jwt-token' });
    expect(onCredential).toHaveBeenCalledWith('jwt-token');
    // GIS 已就绪时不再插入加载脚本
    expect(document.querySelectorAll('script[src*="accounts.google.com"]').length).toBe(0);
  });

  it('脚本加载超过 10 秒超时后自动重试一次，重试成功后恢复可用', async () => {
    vi.useFakeTimers();
    try {
      const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
      render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
      const first = currentScript();
      expect(first).not.toBeNull();
      // 9.9 秒仍未超时（旧 8 秒阈值已放宽到 10 秒）
      act(() => { vi.advanceTimersByTime(9900); });
      expect(document.querySelectorAll('script[src*="accounts.google.com"]').length).toBe(1);
      expect(screen.queryByText(ERR_TEXT)).toBeNull();
      // 10 秒超时 → 不立即进入失败态，而是等待自动重试
      act(() => { vi.advanceTimersByTime(100); });
      expect(screen.queryByText(ERR_TEXT)).toBeNull();
      act(() => { vi.advanceTimersByTime(1500); });
      // 自动重试重建了脚本（旧节点已移除，仅剩新节点 1 个）
      const scripts = document.querySelectorAll('script[src*="accounts.google.com"]');
      expect(scripts.length).toBe(1);
      const retried = scripts[0] as HTMLScriptElement;
      expect(retried).not.toBe(first);
      // 重试的脚本加载成功 → 恢复可用，不显示失败提示
      installGoogleApi();
      act(() => { retried.dispatchEvent(new Event('load')); });
      expect(gisState.renderCalls).toBe(1);
      expect(screen.getByText('使用 Google 账号登录')).not.toBeNull();
      expect(screen.queryByText(ERR_TEXT)).toBeNull();
      expect(screen.queryByText(DETAIL_TEXT)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('自动重试仍失败后保留按钮并给出具体失败说明，不无限重试', async () => {
    vi.useFakeTimers();
    try {
      const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
      render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
      act(() => { currentScript().dispatchEvent(new Event('error')); });
      act(() => { vi.advanceTimersByTime(1500); });
      // 第二次（自动重试）仍失败 → 进入失败态
      act(() => { currentScript().dispatchEvent(new Event('error')); });
      expect(document.querySelector('[data-testid="google-login"]')).not.toBeNull();
      expect(screen.getByText(ERR_TEXT)).not.toBeNull();
      // 具体原因与可操作建议（检查网络/代理 + 改用账密登录）
      expect(screen.getByText(DETAIL_TEXT)).not.toBeNull();
      // 再等待也不会继续自动重试（封顶 1 次），脚本仍是失败前那一个
      const scriptAfterFail = currentScript();
      act(() => { vi.advanceTimersByTime(60000); });
      expect(currentScript()).toBe(scriptAfterFail);
      expect(document.querySelectorAll('script[src*="accounts.google.com"]').length).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('失败后再次点击会开启新一轮自动重试，重试成功后恢复可用', async () => {
    vi.useFakeTimers();
    try {
      const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
      const { container } = render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
      act(() => { currentScript().dispatchEvent(new Event('error')); });
      act(() => { vi.advanceTimersByTime(1500); });
      act(() => { currentScript().dispatchEvent(new Event('error')); });
      expect(screen.getByText(ERR_TEXT)).not.toBeNull();
      // 手动点击 → 新建脚本并恢复连接中
      fireEvent.click(container.querySelector('.google-login__gis') as Element);
      expect(screen.getByText('正在连接 Google…')).not.toBeNull();
      expect(screen.queryByText(ERR_TEXT)).toBeNull();
      const manual = currentScript();
      // 手动这轮首次失败 → 再自动重试一次
      act(() => { manual.dispatchEvent(new Event('error')); });
      expect(screen.queryByText(ERR_TEXT)).toBeNull();
      act(() => { vi.advanceTimersByTime(1500); });
      const retried = currentScript();
      expect(retried).not.toBe(manual);
      installGoogleApi();
      act(() => { retried.dispatchEvent(new Event('load')); });
      expect(gisState.renderCalls).toBe(1);
      expect(screen.getByText('使用 Google 账号登录')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('GIS 就绪前点击按钮给出连接中反馈', async () => {
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const { container } = render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
    // 脚本尚未加载、iframe 尚未插入：此时点击应展示连接中占位而非静默无反应
    const host = container.querySelector('.google-login__gis');
    expect(host).not.toBeNull();
    fireEvent.click(host as Element);
    await waitFor(() => {
      expect(screen.getByText('正在连接 Google…')).not.toBeNull();
    });
  });

  it('失败后再次点击重试，脚本重新加载成功后恢复可用', async () => {
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    const { container } = render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
    const first = currentScript();
    expect(first).not.toBeNull();
    // 首次失败 → 自动重试一次（约 1.5 秒后重建脚本）；重试脚本再次失败才展示「点击重试」
    first?.dispatchEvent(new Event('error'));
    // 等自动重试定时器（1.5 秒）触发，拿到重建后的新脚本节点
    const autoRetried = await waitFor(
      () => {
        const script = currentScript();
        if (script === first) throw new Error('尚未自动重试');
        return script;
      },
      { timeout: 3000 },
    );
    autoRetried.dispatchEvent(new Event('error'));
    await waitFor(() => {
      expect(screen.getByText(ERR_TEXT)).not.toBeNull();
    });
    // 手动重试：移除旧脚本并插入新脚本
    fireEvent.click(container.querySelector('.google-login__gis') as Element);
    await waitFor(() => {
      const scripts = document.querySelectorAll('script[src*="accounts.google.com"]');
      expect(scripts.length).toBe(1);
    });
    const manual = currentScript();
    installGoogleApi();
    manual.dispatchEvent(new Event('load'));
    await waitFor(() => {
      expect(gisState.renderCalls).toBe(1);
      expect(screen.getByText('使用 Google 账号登录')).not.toBeNull();
    });
  });
});
