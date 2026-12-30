// Zustand 认证状态管理 - 合并 HelpDesk AuthContext + BackgroundService auth.js
import { create } from 'zustand';
import { createRequest, setToken as setApiToken, clearToken as clearApiToken, setLoggingOut } from '@/api/client';
import { syncTimezone } from '@/api/profile';
import API_CONFIG from '@/config/api';
import {
  clearAllAuth,
  hasScopedAuthSession,
  migrateLegacyAuthAsync,
  persistAuthTokens,
  readStored,
  removeStored,
  writeStored,
} from '@/stores/authStorage';

/**
 * 「手动登出」持久标记（sessionStorage）。
 *
 * 用途：登出后禁止微信静默 OAuth 自动登录、把用户固定在 /login。
 * - 模块级 loggingOut 标记只在当前 SPA 会话内存有效，刷新即复位；
 *   且 AuthGuard 的 redirectUnauthenticated 此前未识别它，登出瞬间仍会整页跳微信 OAuth。
 * - 改用 sessionStorage 持久化「已手动登出」意图：
 *   守卫与 Login 页据此跳过自动微信登录，停留在登录页由用户手动重新登录。
 * - sessionStorage 随微信 webview 关闭/新开会话复位：新会话首次访问仍可自动登录，
 *   仅在「同一会话内登出后」生效，符合「登出后固定在登录页」诉求。
 */
const MANUAL_LOGOUT_KEY = 'manual_logout';

/** 主动预刷新阈值：token 剩余不足该时长即先刷新（与 api/client.ts 的策略保持一致） */
const REFRESH_AHEAD_MS = 2 * 60 * 1000;

let userDetailsGeneration = 0;

/** 是否处于「手动登出」状态（同一会话内登出后、未重新登录前为 true） */
export function isManualLogout(): boolean {
  try {
    return sessionStorage.getItem(MANUAL_LOGOUT_KEY) === '1';
  } catch {
    return false;
  }
}

/** 拥有此权限的用户可查看全部项目和工单数据，不受「仅看自己关联项目」限制 */
export const PERMISSION_VIEW_ALL = 'backend:project:all';

/** 项目 licence 授权导出（导出 licence 授权 / 完整授权） */
export const PERMISSION_LICENSE_EXPORT = 'backend:project:license:export';
/** 项目人员授权导出（导出人员授权 / 完整授权） */
export const PERMISSION_USER_EXPORT = 'backend:project:user:export';
/** 申请项目 licence 授权 */
export const PERMISSION_LICENSE_APPLY = 'backend:project:license:apply';
/** 项目硬删除（永久删除项目及级联数据；不可恢复） */
export const PERMISSION_PROJECT_DELETE = 'backend:project:delete';

/** 资源管理：查看资源/文件夹列表/搜索/统计 */
export const PERMISSION_RESOURCE_READ = 'backend:resource:base:read';
/** 资源管理：下载资源/获取分享链接（含缩略图、预览 URL） */
export const PERMISSION_RESOURCE_DOWNLOAD = 'backend:resource:base:download';

/**
 * 项目详情模板（全局字段定义：改一次全体项目生效）的编辑 + 可见权限码。
 *
 * 它不是「权限管理」里手工勾的，而是后端按**全局角色**（开发者 / 超级管理员）派生后
 * 随登录态下发的（backend permission_service._GLOBAL_ROLE_DERIVED_PERMISSIONS）；
 * 后端 require_permission 与这里读的是同一个码，所以两端判据不会漂。
 */
export const PERM_PROJECT_INFO_TEMPLATE = 'frontend:admin:project-info-template:show';

/**
 * 「一键导入所有项目节点内容」（后台管理-项目管理页，全局批量写）的可见权限码。
 *
 * 与 PERM_PROJECT_INFO_TEMPLATE 同一套路：由**全局角色**「超级管理员」派生后随登录态下发
 * （backend permission_service._GLOBAL_ROLE_DERIVED_PERMISSIONS），admin 直通；
 * 后端 require_permission 与前端 hasPermission 读的是同一个码，两端判据不会漂。
 */
export const PERM_PROJECT_LEDGER_IMPORT = 'frontend:admin:project-ledger-import:show';

export interface AuthState {
  isLoggedIn: boolean;
  username: string;
  userId: string;
  name: string;
  avatarResourceId: number | null;
  token: string | null;
  isLoading: boolean;
  isAdmin: boolean;
  /** 当前用户所属部门 ID（用于「知识库」等按部门开放的入口） */
  departmentId: string;
  uspProductVisible: boolean | null;
  uspProductAccess: boolean;
  canSubmitUspBaseline: boolean;
  uspAccessLoading: boolean;
  canViewKnowledgeContribution: boolean;
  canManageKnowledgeChallenges: boolean;
  roles: Record<string, string[]> | null;
  permissions: string[];
  // 当前用户关联的项目 ID（取自 projectPermissions 的 keys），用于按项目过滤任务
  projectIds: string[];

  login: (authData: { access_token: string; refresh_token: string; expires_in: number }, user: string) => void;
  logout: () => void;
  refreshAuthToken: () => Promise<boolean>;
  fetchUserDetails: (user: string, authToken: string) => Promise<boolean>;
  checkLoginStatus: () => void;
  setProfile: (data: { name?: string; avatarResourceId?: number | null }) => void;
  hasPermission: (required: string) => boolean;
  /** 主动预刷新：token 临近过期时先换新；失败静默（仍由 401 分支兜底） */
  ensureFreshToken: () => Promise<void>;
}

export const useAuthStore = create<AuthState>((set, get) => ({
  isLoggedIn: false,
  username: '',
  userId: '',
  name: '',
  avatarResourceId: null,
  token: null,
  isLoading: true,
  isAdmin: false,
  departmentId: '',
  uspProductVisible: null,
  uspProductAccess: false,
  canSubmitUspBaseline: false,
  uspAccessLoading: false,
  canViewKnowledgeContribution: false,
  canManageKnowledgeChallenges: false,
  roles: null,
  permissions: [],
  projectIds: [],

  login: (authData, user) => {
    userDetailsGeneration += 1;
    setLoggingOut(false);
    // 重新登录清除「手动登出」标记，恢复自动登录能力
    try { sessionStorage.removeItem(MANUAL_LOGOUT_KEY); } catch { /* SSR safe */ }
    const expiresAt = Date.now() + authData.expires_in * 1000;
    setApiToken(authData.access_token);
    // 写入「当前环境命名空间」的 localStorage key（t_/p_），避免与另一环境 token 串用
    persistAuthTokens(authData.access_token, authData.refresh_token, expiresAt, user);
    set({
      token: authData.access_token,
      username: user,
      uspProductVisible: null,
      uspProductAccess: false,
      canSubmitUspBaseline: false,
      uspAccessLoading: true,
      canViewKnowledgeContribution: false,
      canManageKnowledgeChallenges: false,
      isLoggedIn: true,
      isLoading: false,
    });
    // 登录后异步回填姓名/头像/角色，使 Navbar 头像在刷新/重登后持续展示
    void get().fetchUserDetails(user, authData.access_token);
  },

  logout: () => {
    userDetailsGeneration += 1;
    // 先置登出标记，再清 token：在途请求 401 刷新失败时不抢跳转，
    // 由调用方 navigate('/login?reason=logout') 把页面停在登录页。
    setLoggingOut(true);
    clearApiToken();
    // 标记「手动登出」：同一会话内禁止微信静默 OAuth 自动登录，固定在 /login
    try { sessionStorage.setItem(MANUAL_LOGOUT_KEY, '1'); } catch { /* SSR safe */ }
    // 清空当前环境 + legacy 全部认证/资料（登出即彻底清除，恢复旧版「全清」语义）
    clearAllAuth();
    set({
      token: null,
      username: '',
      userId: '',
      name: '',
      avatarResourceId: null,
      isLoggedIn: false,
      isLoading: false,
      isAdmin: false,
      uspProductVisible: null,
      uspProductAccess: false,
      canSubmitUspBaseline: false,
      uspAccessLoading: false,
      canViewKnowledgeContribution: false,
      canManageKnowledgeChallenges: false,
      roles: null,
      permissions: [],
      projectIds: [],
    });
  },

  refreshAuthToken: async () => {
    // 优先读当前环境 scoped key，未迁移前回退 legacy key
    const storedRefreshToken = readStored('REFRESH_TOKEN');
    if (!storedRefreshToken) {
      get().logout();
      return false;
    }
    try {
      const response = await fetch(`${API_CONFIG.AUTH.BASE_URL}/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: storedRefreshToken }),
      });
      if (!response.ok) throw new Error('Token refresh failed');
      const data = await response.json();
      if (data.access_token) {
        const expiresAt = Date.now() + data.expires_in * 1000;
        setApiToken(data.access_token);
        const current = get();
        const tokenChanged = data.access_token !== current.token;
        const reloadProfile = tokenChanged && current.isLoggedIn && current.uspAccessLoading;
        if (tokenChanged) userDetailsGeneration += 1;
        set({ token: data.access_token, ...(tokenChanged && !reloadProfile ? { uspAccessLoading: false } : {}) });
        persistAuthTokens(data.access_token, data.refresh_token, expiresAt);
        if (reloadProfile) void get().fetchUserDetails(current.username, data.access_token);
        return true;
      }
      throw new Error('No access token in refresh response');
    } catch {
      get().logout();
      return false;
    }
  },

  /**
   * 主动预刷新：token 剩余不足 REFRESH_AHEAD_MS 时先换新。
   *
   * 与 refreshAuthToken 的区别：这里**失败静默**（不 logout、不清 token）。
   * 预刷新只是优化——失败时旧 token 可能仍然可用，交给既有 401 → refreshAuthToken
   * 分支兜底；若此处直接 logout，反而会把仍可用的登录态提前作废、扩大故障面。
   */
  ensureFreshToken: async () => {
    try {
      const raw = readStored('TOKEN_EXPIRES_AT');
      if (!raw) return;
      const expiresAt = Number(raw);
      if (!Number.isFinite(expiresAt) || expiresAt <= 0) return;
      if (expiresAt - Date.now() > REFRESH_AHEAD_MS) return;

      const storedRefreshToken = readStored('REFRESH_TOKEN');
      if (!storedRefreshToken) return;

      const response = await fetch(`${API_CONFIG.AUTH.BASE_URL}/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: storedRefreshToken }),
      });
      if (!response.ok) return;
      const data = await response.json();
      if (!data.access_token) return;
      const nextExpiresAt = Date.now() + data.expires_in * 1000;
      setApiToken(data.access_token);
      const current = get();
      const tokenChanged = data.access_token !== current.token;
      const reloadProfile = tokenChanged && current.isLoggedIn && current.uspAccessLoading;
      if (tokenChanged) userDetailsGeneration += 1;
      set({ token: data.access_token, ...(tokenChanged && !reloadProfile ? { uspAccessLoading: false } : {}) });
      persistAuthTokens(data.access_token, data.refresh_token, nextExpiresAt);
      if (reloadProfile) void get().fetchUserDetails(current.username, data.access_token);
    } catch {
      /* 静默：交给 401 分支兜底 */
    }
  },

  fetchUserDetails: async (user, authToken) => {
    const session = get();
    if (session.isLoggedIn && (session.username !== user || session.token !== authToken)) return false;
    const generation = ++userDetailsGeneration;
    const isCurrentRequest = () => {
      const current = get();
      return generation === userDetailsGeneration && current.token === session.token
        && current.username === session.username && current.isLoggedIn === session.isLoggedIn;
    };
    set((state) => state.isLoggedIn && state.username === user
      ? { uspAccessLoading: true } : {});
    try {
      const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '用户中心');
      setApiToken(authToken);
      const userData = await request<{ id?: string; roles?: { project_backend?: string[] }, name?: string, avatar_resource_id?: number | null, department_id?: string | null, usp_product_visible?: boolean | null, usp_product_access?: boolean, can_submit_usp_baseline?: boolean, permissions?: string[], projectPermissions?: Record<string, unknown>, can_view_knowledge_contribution?: boolean, can_manage_knowledge_challenges?: boolean }>(
        `/users/${encodeURIComponent(user)}/detail`,
        { skipCache: true },
      );
      if (!isCurrentRequest()) return false;
      const projectRoles = userData.roles?.project_backend || [];
      const hasAdminRole = projectRoles.includes('admin');
      const name = userData.name || '';
      const avatarResourceId = userData.avatar_resource_id ?? null;
      const permissions = userData.permissions || [];
      const userId = userData.id || '';
      // projectPermissions 的 keys 即当前用户关联的项目 ID（与 task.project_id 同源）
      const projectIds = Object.keys(userData.projectPermissions || {});
      set((state) => ({
        roles: (userData.roles as Record<string, string[]>) || null,
        isAdmin: hasAdminRole,
        departmentId: userData.department_id || '',
        uspProductVisible: state.isLoggedIn && state.username === user
          ? userData.usp_product_visible ?? null : state.uspProductVisible,
        uspProductAccess: state.isLoggedIn && state.username === user
          ? userData.usp_product_access === true : state.uspProductAccess,
        canSubmitUspBaseline: state.isLoggedIn && state.username === user
          ? userData.can_submit_usp_baseline === true : state.canSubmitUspBaseline,
        canViewKnowledgeContribution: state.isLoggedIn && state.username === user
          ? userData.can_view_knowledge_contribution === true : state.canViewKnowledgeContribution,
        canManageKnowledgeChallenges: state.isLoggedIn && state.username === user
          ? userData.can_manage_knowledge_challenges === true : state.canManageKnowledgeChallenges,
        name,
        avatarResourceId,
        permissions,
        projectIds,
        userId,
      }));
      if (!isCurrentRequest()) return false;
      try {
        if (userId) writeStored('USER_ID', userId);
        else removeStored('USER_ID');
        writeStored('NAME', name);
        if (avatarResourceId === null) {
          removeStored('AVATAR_RESOURCE_ID');
        } else {
          writeStored('AVATAR_RESOURCE_ID', String(avatarResourceId));
        }
        writeStored('PROJECT_IDS', JSON.stringify(projectIds));
        writeStored('PERMISSIONS', JSON.stringify(permissions));
      } catch { /* SSR safe */ }
      // 静默上报浏览器时区（「按接收人工作时间推送」用）；用户已锁定或值相同则不动
      void syncTimezone();
      return hasAdminRole;
    } catch {
      if (!isCurrentRequest()) return false;
      set((state) => ({ isAdmin: false,
        uspProductVisible: state.isLoggedIn && state.username === user ? null : state.uspProductVisible,
        uspProductAccess: state.isLoggedIn && state.username === user ? false : state.uspProductAccess,
        canSubmitUspBaseline: state.isLoggedIn && state.username === user ? false : state.canSubmitUspBaseline,
        canViewKnowledgeContribution:
        state.isLoggedIn && state.username === user ? false : state.canViewKnowledgeContribution,
        canManageKnowledgeChallenges: state.isLoggedIn && state.username === user
          ? false : state.canManageKnowledgeChallenges }));
      return false;
    } finally {
      if (isCurrentRequest()) {
        set((state) => state.isLoggedIn && state.username === user ? { uspAccessLoading: false } : {});
      }
    }
  },

  setProfile: ({ name, avatarResourceId }) => {
    set((state) => ({
      name: name !== undefined ? name : state.name,
      avatarResourceId: avatarResourceId !== undefined ? avatarResourceId : state.avatarResourceId,
    }));
    try {
      if (name !== undefined) writeStored('NAME', name);
      if (avatarResourceId !== undefined) {
        if (avatarResourceId === null) {
          removeStored('AVATAR_RESOURCE_ID');
        } else {
          writeStored('AVATAR_RESOURCE_ID', String(avatarResourceId));
        }
      }
    } catch { /* SSR safe */ }
  },

  checkLoginStatus: () => {
    userDetailsGeneration += 1;
    try {
      // 读当前环境 scoped key；升级前的老用户（无 scoped）回退 legacy key 乐观恢复，
      // 随后异步探测并迁移（见 migrateLegacyAuthAsync），生产存量用户升级后无感。
      const savedToken = readStored('AUTH_TOKEN');
      const savedUsername = readStored('USERNAME');
      if (savedToken && savedUsername) {
        setApiToken(savedToken);
        const savedName = readStored('NAME') || '';
        const savedUserId = readStored('USER_ID') || '';
        const savedAvatarId = readStored('AVATAR_RESOURCE_ID');
        const savedProjectIdsRaw = readStored('PROJECT_IDS');
        let savedProjectIds: string[] = [];
        try {
          savedProjectIds = savedProjectIdsRaw ? JSON.parse(savedProjectIdsRaw) : [];
        } catch { savedProjectIds = []; }
        const savedPermissionsRaw = readStored('PERMISSIONS');
        let savedPermissions: string[] = [];
        try {
          const parsed = savedPermissionsRaw ? JSON.parse(savedPermissionsRaw) : [];
          savedPermissions = Array.isArray(parsed)
            ? parsed.filter((item): item is string => typeof item === 'string')
            : [];
        } catch { savedPermissions = []; }
        set({
          token: savedToken,
          username: savedUsername,
          uspProductVisible: null,
          uspProductAccess: false,
          canSubmitUspBaseline: false,
          uspAccessLoading: true,
          canViewKnowledgeContribution: false,
          canManageKnowledgeChallenges: false,
          userId: savedUserId,
          isLoggedIn: true,
          isLoading: false,
          name: savedName,
          avatarResourceId: savedAvatarId ? Number(savedAvatarId) : null,
          permissions: savedPermissions,
          projectIds: savedProjectIds,
        });
        // 仅当读到的 token 来自 legacy（当前环境尚未建立自己的 key）时触发迁移；
        // /auth/me 探测命中才落盘，串环境的脏 token 不迁移、也不影响另一环境。
        if (!hasScopedAuthSession()) void migrateLegacyAuthAsync();
        // 本地缓存先行展示，避免闪回微信ID；随后静默刷新最新的姓名/头像
        get().fetchUserDetails(savedUsername, savedToken);
        return;
      }
    } catch { /* SSR safe */ }
    set({ isLoading: false, canViewKnowledgeContribution: false, canManageKnowledgeChallenges: false,
      uspProductVisible: null, uspProductAccess: false, canSubmitUspBaseline: false, uspAccessLoading: false });
  },

  hasPermission: (required: string) => {
    const { permissions } = get();
    if (!permissions || permissions.length === 0) return false;
    // admin 通配权限：与后端 require_permission 的「permissions 含 admin 直通」对齐，
    // 否则 admin 用户（permissions=['admin']）在前端看不到「其他」等按权限码控制的入口
    if (permissions.includes('admin')) return true;
    // 逐段匹配：与后端 auth.py _match_permission 语义一致
    // - 段数必须相同，* 匹配任意一段
    // - 裸 * 通配所有
    return permissions.some(p => {
      if (p === '*') return true;
      const pParts = p.split(':');
      const rParts = required.split(':');
      if (pParts.length !== rParts.length) return false;
      return pParts.every((part, i) => part === '*' || part === rParts[i]);
    });
  },
}));
