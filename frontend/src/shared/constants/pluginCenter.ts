/** USP 插件中心入口可见权限码（短期仅部门内部开放；permissions 含 admin 通配或 isAdmin 直通） */
export const PERM_PLUGIN_CENTER = 'frontend:admin:plugin-center:show';

/** 插件中心页面路由（全屏页，自带底部三 Tab，不在 MainLayout 壳内） */
export const PLUGIN_CENTER_ROUTE = '/plugins';

/** 插件中心永久放行名单（姓名 / 用户名，与后端 KB_SUPERUSERS 同口径的超管身份） */
export const PLUGIN_CENTER_SUPERUSERS = ['胡健楠', '风味茄子'];

/** 是否可见/可进入 USP 插件中心：admin / 拥有权限码 / 超级名单按姓名或用户名放行 */
export function canAccessPluginCenter(params: {
  isAdmin: boolean;
  hasPermission: boolean;
  name?: string | null;
  username?: string | null;
}): boolean {
  if (params.isAdmin || params.hasPermission) return true;
  const names = [params.name, params.username]
    .map((value) => (value || '').trim())
    .filter(Boolean);
  return names.some((value) => PLUGIN_CENTER_SUPERUSERS.includes(value));
}
