// 401 分类与凭证失效跳转分流（网页版登录修复）
//
// 背景：client.ts 旧逻辑把所有 401 都当「token 过期」进刷新链——登录接口自己的
// 401（密码错误）也会触发刷新，无存量 refresh token 的网页版用户输错密码后
// 刷新必败，被整页带去微信 OAuth，真实错误被吞成「请求过程中发生未知错误」。
// 这里固定口径：
//   1) skipAuth（登录/注册）的 401 = 业务失败，直抛后端 detail，不刷新不跳转；
//   2) 已登录请求 401 + 刷新成功 → 自动重试（原刷新链回归不受影响）；
//   3) 刷新失败：微信 UA 跳 OAuth（原行为保留），网页版回账密登录页；
//   4) 已在登录页（含 ?debug 表单）时不整页跳转，保住输入现场；
//      刷新失败文案统一「登录状态已过期，请重新登录」，不再兜底成「未知错误」。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { setToken, clearToken, createRequest, clearCache } from '../client';

let mockClientMode: 'wechat' | 'web' = 'web';
let mockLoginEnabled = false;
vi.mock('../../config/wechat', () => ({
  WECHAT_CONFIG: {
    get loginEnabled() {
      return mockLoginEnabled;
    },
  },
}));
vi.mock('../../shared/utils/clientMode', () => ({
  getClientMode: () => mockClientMode,
}));
vi.mock('../../shared/utils/url', () => ({
  buildWechatAuthUrl: vi.fn(
    () => 'https://open.weixin.qq.com/connect/oauth2/authorize?appid=test',
  ),
  buildStateFromPath: vi.fn(() => 'STATE'),
}));

const unauthorized = (): Response =>
  ({ ok: false, status: 401, json: async () => ({ detail: '无效的认证凭据' }) }) as Response;

beforeEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  clearToken();
  clearCache();
  localStorage.clear();
  mockClientMode = 'web';
  mockLoginEnabled = false;
});

describe('登录/注册（skipAuth）的 401 不进 token 刷新链', () => {
  it('登录密码错误 → 直抛后端文案「用户名或密码错误」，不刷新、不跳转', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: '用户名或密码错误' }),
    } as Response);
    vi.stubGlobal('location', { href: 'http://localhost/login', pathname: '/login' });

    const request = createRequest('/api/auth', '认证服务');
    await expect(
      request('/login', { method: 'POST', body: '{}', skipAuth: true }),
    ).rejects.toMatchObject({ statusCode: 401, message: '用户名或密码错误' });

    // 只有登录请求本身，没有 /refresh 重试
    expect(spy).toHaveBeenCalledTimes(1);
    // 没有被整页带去微信 OAuth
    expect(window.location.href).toBe('http://localhost/login');
  });
});

describe('已登录请求 401 的刷新链与跳转分流', () => {
  it('刷新成功 → 自动重试并携带新 token（原刷新链回归）', async () => {
    localStorage.setItem('refresh_token', 'old-refresh');
    const spy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(unauthorized())
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ access_token: 'new-access', refresh_token: 'new-refresh', expires_in: 1800 }),
      } as Response)
      .mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true }) } as Response);
    setToken('old-access');

    const request = createRequest('/api/test', 'TEST');
    await expect(request('/endpoint')).resolves.toEqual({ ok: true });
    expect(spy).toHaveBeenCalledTimes(3); // 业务 401 + /refresh + 重试
    const retryInit = spy.mock.calls[2]?.[1] as RequestInit;
    expect((retryInit.headers as Record<string, string>)['Authorization']).toBe('Bearer new-access');
  });

  it('无 refresh token + 网页版 → 文案明确 + 整页回 /login，不去微信', async () => {
    mockLoginEnabled = true;
    mockClientMode = 'web';
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(unauthorized());
    vi.stubGlobal('location', { href: 'http://localhost/call', pathname: '/call' });
    setToken('expired-token');

    const request = createRequest('/api/admin', '用户中心');
    await expect(request('/users/a/detail')).rejects.toMatchObject({
      statusCode: 401,
      message: '登录状态已过期，请重新登录',
    });
    expect(spy).toHaveBeenCalledTimes(1); // 刷新因无 token 直接短路
    expect(window.location.href).toBe('/login');
  });

  it('同场景微信 UA → 仍整页跳微信 OAuth（原行为保留）', async () => {
    mockLoginEnabled = true;
    mockClientMode = 'wechat';
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(unauthorized());
    vi.stubGlobal('location', { href: 'http://localhost/call', pathname: '/call' });
    setToken('expired-token');

    const request = createRequest('/api/admin', '用户中心');
    await expect(request('/users/a/detail')).rejects.toMatchObject({
      statusCode: 401,
      message: '登录状态已过期，请重新登录',
    });
    expect(window.location.href).toContain('open.weixin.qq.com');
  });

  it('已在登录页（?debug 表单）时刷新失败 → 不整页跳转，保住输入现场', async () => {
    mockLoginEnabled = true;
    mockClientMode = 'wechat';
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(unauthorized());
    vi.stubGlobal('location', { href: 'http://localhost/login?debug=true', pathname: '/login' });
    setToken('expired-token');

    const request = createRequest('/api/admin', '用户中心');
    await expect(request('/users/a/detail')).rejects.toMatchObject({
      statusCode: 401,
      message: '登录状态已过期，请重新登录',
    });
    // 页面原地不动，?debug 表单不被打断
    expect(window.location.href).toBe('http://localhost/login?debug=true');
  });
});
