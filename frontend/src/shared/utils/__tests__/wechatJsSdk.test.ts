// wechatJsSdk.ts 单元测试：wx.config 串行队列、失败自动重试、同 URL 复用与接口合并。
//
// 测试环境要点：
// - VITE_WECHAT_JSSDK_ENABLED 需在模块加载前 stub 为 true（WECHAT_CONFIG 模块顶层求值），
//   因此用 vi.resetModules + 动态 import 在每个用例前重新加载模块、重置模块级状态；
// - window.wx 用 mock 对象承载 config/ready/error 回调，测试手动触发 ready/error 模拟微信行为；
// - fetch 被 stub 成恒返回签名配置（fetchJsSdkConfig 链路）；
// - 重试延迟 800ms 与 config 8s 超时用 fake timers 推进。
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.stubEnv('VITE_WECHAT_JSSDK_ENABLED', 'true');

type ReadyCb = () => void;
type ErrorCb = (err: unknown) => void;

const readyCbs: ReadyCb[] = [];
const errorCbs: ErrorCb[] = [];
const wxMock = {
  config: vi.fn(),
  ready: vi.fn((cb: ReadyCb) => readyCbs.push(cb)),
  error: vi.fn((cb: ErrorCb) => errorCbs.push(cb)),
};

let initWechatJsSdk: (apiList?: string[]) => Promise<boolean>;

beforeEach(async () => {
  vi.resetModules();
  readyCbs.length = 0;
  errorCbs.length = 0;
  wxMock.config.mockClear();
  wxMock.ready.mockClear();
  wxMock.error.mockClear();
  (window as unknown as { wx?: unknown }).wx = wxMock;
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: true,
      json: async () => ({ appId: 'wx-test', timestamp: 1700000000, nonceStr: 'abc', signature: 'sig123' }),
    })),
  );
  ({ initWechatJsSdk } = await import('@/shared/utils/wechatJsSdk'));
});

describe('initWechatJsSdk · config 链路', () => {
  it('首次 config 即成功：只 config 一次，返回 true', async () => {
    vi.useFakeTimers();
    const p = initWechatJsSdk(['scanQRCode']);
    await vi.advanceTimersByTimeAsync(0);
    expect(wxMock.config).toHaveBeenCalledTimes(1);
    readyCbs[0]();
    await expect(p).resolves.toBe(true);
    expect(wxMock.config).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it('首次 config 失败：自动重试一次，第二次 ready 后返回 true', async () => {
    vi.useFakeTimers();
    const p = initWechatJsSdk(['scanQRCode']);
    await vi.advanceTimersByTimeAsync(0);
    expect(wxMock.config).toHaveBeenCalledTimes(1);

    // 模拟 iOS 微信首次 config 报错（invalid signature / ready 不触发）
    errorCbs[0]({ errMsg: 'config:invalid signature' });
    // 等待重试延迟并执行第二次 config
    await vi.advanceTimersByTimeAsync(800);
    expect(wxMock.config).toHaveBeenCalledTimes(2);
    readyCbs[1]();
    await expect(p).resolves.toBe(true);
    vi.useRealTimers();
  });

  it('重试仍失败：返回 false，不无限重试', async () => {
    vi.useFakeTimers();
    const p = initWechatJsSdk(['scanQRCode']);
    await vi.advanceTimersByTimeAsync(0);
    errorCbs[0]({ errMsg: 'config:invalid signature' });
    await vi.advanceTimersByTimeAsync(800);
    errorCbs[1]({ errMsg: 'config:invalid signature' });
    await expect(p).resolves.toBe(false);
    expect(wxMock.config).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it('同 URL 且已注入接口覆盖本次所需：直接复用，不重复 config', async () => {
    vi.useFakeTimers();
    const p1 = initWechatJsSdk(['scanQRCode']);
    await vi.advanceTimersByTimeAsync(0);
    readyCbs[0]();
    await p1;

    const p2 = initWechatJsSdk(['scanQRCode']);
    await expect(p2).resolves.toBe(true);
    expect(wxMock.config).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it('同 URL 但缺少本次所需接口：重签并合并历史接口', async () => {
    vi.useFakeTimers();
    const p1 = initWechatJsSdk(['updateAppMessageShareData']);
    await vi.advanceTimersByTimeAsync(0);
    readyCbs[0]();
    await p1;

    const p2 = initWechatJsSdk(['scanQRCode']);
    await vi.advanceTimersByTimeAsync(0);
    expect(wxMock.config).toHaveBeenCalledTimes(2);
    // 重签时带上前次已注入的接口，避免旧接口失效
    expect(wxMock.config.mock.calls[1][0].jsApiList).toEqual(['updateAppMessageShareData', 'scanQRCode']);
    readyCbs[1]();
    await expect(p2).resolves.toBe(true);
    vi.useRealTimers();
  });
});
