// 谷歌登录按钮（ORS-1521）：GIS 加载/渲染/失败降级行为
// 只认行为：按钮宿主出现（data-testid="google-login"）或整块消失；不断言实现细节。
// clientId 走 prop 注入，不 mock 模块。
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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

  it('脚本加载失败时保留按钮并提示不可用', async () => {
    const { default: GoogleLoginButton } = await import('@/shared/components/GoogleLoginButton');
    render(<GoogleLoginButton onCredential={() => {}} clientId="cid-123" />);
    const script = document.querySelector('script[src*="accounts.google.com"]');
    expect(script).not.toBeNull();
    script?.dispatchEvent(new Event('error'));
    await waitFor(() => {
      expect(document.querySelector('[data-testid="google-login"]')).not.toBeNull();
      expect(screen.getByText('Google 登录暂不可用，点击重试')).not.toBeNull();
    });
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
    const first = document.querySelector('script[src*="accounts.google.com"]');
    expect(first).not.toBeNull();
    first?.dispatchEvent(new Event('error'));
    await waitFor(() => {
      expect(screen.getByText('Google 登录暂不可用，点击重试')).not.toBeNull();
    });
    // 重试：移除旧脚本并插入新脚本
    fireEvent.click(container.querySelector('.google-login__gis') as Element);
    await waitFor(() => {
      const scripts = document.querySelectorAll('script[src*="accounts.google.com"]');
      expect(scripts.length).toBeGreaterThan(0);
    });
    const retried = document.querySelectorAll('script[src*="accounts.google.com"]');
    expect(retried.length).toBe(1);
    installGoogleApi();
    retried[0].dispatchEvent(new Event('load'));
    await waitFor(() => {
      expect(gisState.renderCalls).toBe(1);
      expect(screen.getByText('使用 Google 账号登录')).not.toBeNull();
    });
  });
});
