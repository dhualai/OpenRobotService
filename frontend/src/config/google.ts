// 谷歌登录可配置项集中管理（ORS-1521）
//
// VITE_GOOGLE_CLIENT_ID：Google Cloud OAuth Web client_id（consent screen 需 In production）；
//   留空 = 登录页不显示谷歌按钮。
// VITE_GOOGLE_REDIRECT_URI：可选覆盖 OAuth 回调地址；缺省按部署基路径推导
//   `${origin}${BASE_URL}google-oauth-callback.html`（需在 Google Console 的
//   Authorized redirect URIs 里登记同一地址，如 https://usp.ep-zl.com/t/app/google-oauth-callback.html）。
// 登录按钮点击直接 window.open 走 OAuth 隐式授权弹窗，不再加载 accounts.google.com/gsi/client 脚本。
export const GOOGLE_CONFIG = {
  clientId: import.meta.env.VITE_GOOGLE_CLIENT_ID || '',
  redirectUri: import.meta.env.VITE_GOOGLE_REDIRECT_URI || '',
} as const;

export default GOOGLE_CONFIG;
