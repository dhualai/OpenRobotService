// 客户端形态检测（ORS-1250 网页版）
//
// 「端模式」与「语言」是两个正交维度，不要混用：
// - 端模式（wechat / web）：仅由 UA 是否含 MicroMessenger 决定，同步、可靠。
//   微信内 → 微信 OAuth 静默登录（现状链路不动）；
//   其余浏览器（Chrome / Safari / Edge / PC）→ 网页版账密登录。
//   国内用户用 Chrome 打开同样走网页版，避免被整页跳去微信 OAuth 后
//   卡「请在微信客户端打开链接」的死路（分流按端不按地域）。
// - 语言（detectLanguage）：由浏览器语言判定，仅用于 AI 回答语言直出，
//   绝不作为权限或安全边界。
//
// 多语言策略（首期定稿）：不引入 i18n 框架，界面与存量中文内容依赖浏览器自带翻译；
// 动态内容由 AI 按用户语言生成；AI 会话流式区与代码块标 notranslate，
// 规避 Chrome 翻译对流式 DOM 的反复重译（闪烁）与 React 协调冲突（removeChild 崩溃）。

export type ClientMode = 'wechat' | 'web';

const WECHAT_UA_REG = /MicroMessenger/i;

/** UA 是否为微信内置浏览器（手机微信 / PC 微信 / WeChat 国际版统一命中） */
export function isWechatUA(): boolean {
  if (typeof navigator === 'undefined') return false;
  return WECHAT_UA_REG.test(navigator.userAgent);
}

/** 客户端形态：微信内 = wechat（OAuth 登录），其余一律 web（账密登录） */
export function getClientMode(): ClientMode {
  return isWechatUA() ? 'wechat' : 'web';
}

/**
 * 判定 AI 回答语言（BCP-47 主语言码，如 en / zh / ja / de）。
 * 规则：浏览器主语言非中文 → 按其主语言；中文或取不到 → zh。
 * 首期不做 GeoIP 与账号级语言设置：浏览器语言即用户语言偏好的最佳代理。
 */
export function detectLanguage(): string {
  try {
    const lang = (navigator.language || 'zh').toLowerCase();
    return lang.startsWith('zh') ? 'zh' : (lang.split('-')[0] || 'zh');
  } catch {
    return 'zh';
  }
}
