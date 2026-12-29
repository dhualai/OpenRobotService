import { describe, expect, it } from 'vitest';
import { canAccessPluginCenter } from '@/shared/constants/pluginCenter';

describe('canAccessPluginCenter', () => {
  it('admin 或拥有权限码时可见', () => {
    expect(canAccessPluginCenter({ isAdmin: true, hasPermission: false })).toBe(true);
    expect(canAccessPluginCenter({ isAdmin: false, hasPermission: true })).toBe(true);
  });

  it('普通用户默认不可见', () => {
    expect(canAccessPluginCenter({ isAdmin: false, hasPermission: false, name: '张三', username: 'zhangsan' })).toBe(false);
  });

  it('超管名单按姓名或用户名放行', () => {
    expect(canAccessPluginCenter({ isAdmin: false, hasPermission: false, name: '风味茄子' })).toBe(true);
    expect(canAccessPluginCenter({ isAdmin: false, hasPermission: false, username: '胡健楠' })).toBe(true);
    expect(canAccessPluginCenter({ isAdmin: false, hasPermission: false, username: ' 风味茄子 ' })).toBe(true);
  });
});
