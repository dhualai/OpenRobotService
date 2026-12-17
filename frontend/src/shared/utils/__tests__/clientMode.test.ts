// 客户端形态检测（ORS-1250 网页版）单测
//
// 只认行为：UA 命中 / 未命中 / PC 微信 / 移动 Safari；语言判定按 BCP-47 主码。
import { afterEach, describe, expect, it, vi } from 'vitest';
import { isWechatUA, getClientMode, detectLanguage } from '../clientMode';

/** 替换全局 navigator（jsdom 的 navigator 属性不可直接赋值，用 stubGlobal 最稳） */
const stubNavigator = (ua: string, language = 'zh-CN') => {
  vi.stubGlobal('navigator', {
    ...(typeof navigator !== 'undefined' ? navigator : {}),
    userAgent: ua,
    language,
  });
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('isWechatUA / getClientMode（ORS-1250 双端分流）', () => {
  it('手机微信 UA → wechat', () => {
    stubNavigator(
      'Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.49',
    );
    expect(isWechatUA()).toBe(true);
    expect(getClientMode()).toBe('wechat');
  });

  it('PC 微信 UA → wechat', () => {
    stubNavigator(
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36 MicroMessenger/8.0.49 WindowsWechat',
    );
    expect(getClientMode()).toBe('wechat');
  });

  it('Chrome 桌面 UA → web（国内用户用浏览器打开也走网页版，不做地域分流）', () => {
    stubNavigator(
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    );
    expect(isWechatUA()).toBe(false);
    expect(getClientMode()).toBe('web');
  });

  it('iPhone Safari UA → web（海外客户主路径）', () => {
    stubNavigator(
      'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1',
    );
    expect(getClientMode()).toBe('web');
  });

  it('Android Chrome UA → web', () => {
    stubNavigator(
      'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36',
    );
    expect(getClientMode()).toBe('web');
  });
});

describe('detectLanguage（AI 直出语言判定）', () => {
  it('非中文浏览器语言 → BCP-47 主码', () => {
    stubNavigator('Chrome UA', 'en-US');
    expect(detectLanguage()).toBe('en');
  });

  it('日语 → ja', () => {
    stubNavigator('Chrome UA', 'ja');
    expect(detectLanguage()).toBe('ja');
  });

  it('中文（简/繁）→ zh', () => {
    stubNavigator('Chrome UA', 'zh-CN');
    expect(detectLanguage()).toBe('zh');
    stubNavigator('Chrome UA', 'zh-TW');
    expect(detectLanguage()).toBe('zh');
  });

  it('navigator 异常/缺失 → 兜底 zh', () => {
    vi.stubGlobal('navigator', undefined);
    expect(detectLanguage()).toBe('zh');
  });
});
