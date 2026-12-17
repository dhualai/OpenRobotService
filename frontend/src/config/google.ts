// 谷歌登录可配置项集中管理（ORS-1521）
//
// VITE_GOOGLE_CLIENT_ID：Google Cloud OAuth Web client_id（consent screen 需 In production、
// Authorized JavaScript origins 配 https://usp.ep-zl.com）；留空 = 登录页不显示谷歌按钮。
// GIS 脚本（accounts.google.com/gsi/client）由 GoogleLoginButton 动态加载，境内网络
// 加载失败时静默隐藏，不影响账密通道。
export const GOOGLE_CONFIG = {
  clientId: import.meta.env.VITE_GOOGLE_CLIENT_ID || '',
} as const;

export default GOOGLE_CONFIG;
