import { describe, it, expect, beforeEach, vi } from 'vitest';
import { useAuthStore } from '../auth';

describe('Auth Store', () => {
  beforeEach(() => {
    // Reset store to initial state
    useAuthStore.setState({
      isLoggedIn: false,
      username: '',
      token: null,
      isLoading: true,
      isAdmin: false,
      canViewKnowledgeContribution: false,
      canManageKnowledgeChallenges: false,
      roles: null,
      permissions: [],
    });
    localStorage.clear();
    vi.clearAllMocks();
  });

  describe('checkLoginStatus', () => {
    it('should set isLoading to false when no saved token', () => {
      useAuthStore.getState().checkLoginStatus();
      const state = useAuthStore.getState();
      expect(state.isLoading).toBe(false);
      expect(state.isLoggedIn).toBe(false);
    });

    it('should restore login state from localStorage', () => {
      localStorage.setItem('auth_token', 'saved-token');
      localStorage.setItem('username', 'testuser');

      useAuthStore.getState().checkLoginStatus();

      const state = useAuthStore.getState();
      expect(state.isLoggedIn).toBe(true);
      expect(state.username).toBe('testuser');
      expect(state.token).toBe('saved-token');
      expect(state.isLoading).toBe(false);
    });

    it('should restore cached permissions before detail refresh completes', () => {
      localStorage.setItem('auth_token', 'saved-token');
      localStorage.setItem('username', 'dept-user');
      localStorage.setItem('permissions', JSON.stringify(['user', 'frontend:admin:plugin-center:show']));
      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockReturnValue(new Promise<Response>(() => {}));

      useAuthStore.getState().checkLoginStatus();

      expect(useAuthStore.getState().permissions).toEqual(['user', 'frontend:admin:plugin-center:show']);
      expect(useAuthStore.getState().hasPermission('frontend:admin:plugin-center:show')).toBe(true);
      fetchSpy.mockRestore();
    });

    it('ignores malformed cached permissions', () => {
      localStorage.setItem('auth_token', 'saved-token');
      localStorage.setItem('username', 'dept-user');
      localStorage.setItem('permissions', '{not-json');

      useAuthStore.getState().checkLoginStatus();

      expect(useAuthStore.getState().permissions).toEqual([]);
    });
  });

  describe('hasPermission', () => {
    it('admin 通配权限：permissions 含 admin 时任意前缀均通过（与后端 require_permission 直通对齐）', () => {
      useAuthStore.setState({ permissions: ['admin'] });
      expect(useAuthStore.getState().hasPermission('frontend:admin:other:show')).toBe(true);
      expect(useAuthStore.getState().hasPermission('frontend:develop')).toBe(true);
      expect(useAuthStore.getState().hasPermission('backend:project:all')).toBe(true);
    });

    it('普通用户按前缀/通配匹配', () => {
      useAuthStore.setState({ permissions: ['frontend:admin:other:show', 'frontend:task:all'] });
      expect(useAuthStore.getState().hasPermission('frontend:admin:other:show')).toBe(true);
      expect(useAuthStore.getState().hasPermission('frontend:task:all')).toBe(true);
      expect(useAuthStore.getState().hasPermission('frontend:develop')).toBe(false);
    });

    it('空权限一律不通过', () => {
      useAuthStore.setState({ permissions: [] });
      expect(useAuthStore.getState().hasPermission('frontend:admin')).toBe(false);
    });
  });

  describe('login', () => {
    it('should set login state and save to localStorage', () => {
      const authData = {
        access_token: 'access-123',
        refresh_token: 'refresh-456',
        expires_in: 3600,
      };

      useAuthStore.getState().login(authData, 'testuser');

      const state = useAuthStore.getState();
      expect(state.isLoggedIn).toBe(true);
      expect(state.username).toBe('testuser');
      expect(state.token).toBe('access-123');
      expect(state.isLoading).toBe(false);

      expect(localStorage.getItem('auth_token')).toBe('access-123');
      expect(localStorage.getItem('refresh_token')).toBe('refresh-456');
      expect(localStorage.getItem('username')).toBe('testuser');
      expect(localStorage.getItem('token_expires_at')).toBeTruthy();
    });

    it('should calculate correct expires_at', () => {
      const before = Date.now();
      const authData = {
        access_token: 'access-123',
        refresh_token: 'refresh-456',
        expires_in: 1800,
      };

      useAuthStore.getState().login(authData, 'testuser');

      const expiresAt = Number(localStorage.getItem('token_expires_at'));
      expect(expiresAt).toBeGreaterThan(before);
      expect(expiresAt).toBeLessThanOrEqual(before + 1800 * 1000 + 100); // tolerance
    });
  });

  describe('logout', () => {
    it('should clear all auth state and localStorage', () => {
      // First login
      useAuthStore.getState().login(
        { access_token: 't1', refresh_token: 'r1', expires_in: 3600 },
        'user'
      );

      // Then logout
      useAuthStore.getState().logout();

      const state = useAuthStore.getState();
      expect(state.isLoggedIn).toBe(false);
      expect(state.username).toBe('');
      expect(state.token).toBeNull();
      expect(state.isAdmin).toBe(false);
      expect(state.roles).toBeNull();

      expect(localStorage.getItem('auth_token')).toBeNull();
      expect(localStorage.getItem('refresh_token')).toBeNull();
      expect(localStorage.getItem('username')).toBeNull();
      expect(localStorage.getItem('token_expires_at')).toBeNull();
    });
  });

  describe('refreshAuthToken', () => {
    it('should logout when no refresh token stored', async () => {
      const result = await useAuthStore.getState().refreshAuthToken();
      expect(result).toBe(false);
      expect(useAuthStore.getState().isLoggedIn).toBe(false);
    });

    it('should refresh token successfully', async () => {
      localStorage.setItem('refresh_token', 'old-refresh');

      const mockResponse = {
        access_token: 'new-access',
        refresh_token: 'new-refresh',
        expires_in: 7200,
      };

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => mockResponse,
      } as Response);

      const result = await useAuthStore.getState().refreshAuthToken();

      expect(result).toBe(true);
      expect(useAuthStore.getState().token).toBe('new-access');
      expect(localStorage.getItem('auth_token')).toBe('new-access');
      expect(localStorage.getItem('refresh_token')).toBe('new-refresh');
    });

    it('should logout when refresh fails', async () => {
      localStorage.setItem('refresh_token', 'old-refresh');

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: false,
        json: async () => ({}),
        status: 401,
      } as Response);

      const result = await useAuthStore.getState().refreshAuthToken();

      expect(result).toBe(false);
      expect(useAuthStore.getState().isLoggedIn).toBe(false);
    });

    it('should logout when no access_token in response', async () => {
      localStorage.setItem('refresh_token', 'old-refresh');

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => ({ refresh_token: 'new-refresh' }),
      } as Response);

      const result = await useAuthStore.getState().refreshAuthToken();
      expect(result).toBe(false);
    });
  });

  describe('knowledge contribution visibility', () => {
    it.each([true, false, undefined, 'true'])('高价值问题管理权仅接受当前用户的服务端布尔标记 %s', async (allowed) => {
      useAuthStore.setState({ isLoggedIn: true, username: 'challenge-manager', token: 'auth-token' });
      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({ ok: true,
        json: async () => ({ can_manage_knowledge_challenges: allowed }),
      } as Response);
      await useAuthStore.getState().fetchUserDetails('challenge-manager', 'auth-token');
      expect(useAuthStore.getState().canManageKnowledgeChallenges).toBe(allowed === true);
      useAuthStore.getState().logout();
      expect(useAuthStore.getState().canManageKnowledgeChallenges).toBe(false);
    });
    it.each([true, false, undefined, 'true'])('only accepts the current user explicit boolean flag %s', async (visible) => {
      useAuthStore.setState({ isLoggedIn: true, username: 'flag-user', token: 'auth-token', canViewKnowledgeContribution: true });
      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => ({ can_view_knowledge_contribution: visible, permissions: ['admin', '*'] }),
      } as Response);
      await useAuthStore.getState().fetchUserDetails('flag-user', 'auth-token');
      expect(useAuthStore.getState().canViewKnowledgeContribution).toBe(visible === true);
    });

    it('resets visibility on login until current roles arrive', () => {
      useAuthStore.setState({ canViewKnowledgeContribution: true });
      const fetchDetails = vi.spyOn(useAuthStore.getState(), 'fetchUserDetails').mockResolvedValueOnce(false);
      useAuthStore.getState().login({ access_token: 'new-token', refresh_token: 'new-refresh', expires_in: 3600 }, 'another-user');
      expect(useAuthStore.getState().canViewKnowledgeContribution).toBe(false);
      fetchDetails.mockRestore();
    });

    it('clears visibility on logout', () => {
      useAuthStore.setState({ canViewKnowledgeContribution: true });
      useAuthStore.getState().logout();
      expect(useAuthStore.getState().canViewKnowledgeContribution).toBe(false);
    });

    it('clears visibility when current user profile cannot be loaded', async () => {
      useAuthStore.setState({ isLoggedIn: true, username: 'failed-user', token: 'auth-token', canViewKnowledgeContribution: true });
      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({ ok: false, status: 403, json: async () => ({ detail: '无权读取角色' }) } as Response);
      await useAuthStore.getState().fetchUserDetails('failed-user', 'auth-token');
      expect(useAuthStore.getState().canViewKnowledgeContribution).toBe(false);
    });

    it.each(['logout', 'switch'])('late authorized profile does not re-enable card after %s', async (action) => {
      let resolveResponse!: (response: Response) => void;
      const response = new Promise<Response>((resolve) => { resolveResponse = resolve; });
      useAuthStore.setState({ isLoggedIn: true, username: 'old-user', token: 'old-token' });
      vi.spyOn(globalThis, 'fetch').mockReturnValueOnce(response);
      const pending = useAuthStore.getState().fetchUserDetails('old-user', 'old-token');
      if (action === 'logout') useAuthStore.getState().logout();
      else useAuthStore.setState({ username: 'new-user', token: 'new-token', canViewKnowledgeContribution: false });
      resolveResponse({ ok: true, json: async () => ({ can_view_knowledge_contribution: true }) } as Response);
      await pending;
      expect(useAuthStore.getState().canViewKnowledgeContribution).toBe(false);
    });
  });

  describe('fetchUserDetails', () => {
    it('should store aggregated permission codes from user detail', async () => {
      const userData = {
        permissions: ['user', 'frontend:admin:other:show', 'frontend:admin:dispatch-dev:show'],
        roles: { global: ['role_dev'] },
      };

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => userData,
      } as Response);

      setApiTokenBehind('auth-token');
      await useAuthStore.getState().fetchUserDetails('assigned-user', 'auth-token');

      expect(useAuthStore.getState().permissions).toEqual(userData.permissions);
      expect(useAuthStore.getState().hasPermission('frontend:admin:dispatch-dev:show')).toBe(true);
      expect(JSON.parse(localStorage.getItem('permissions') || '[]')).toEqual(userData.permissions);
    });

    it('should set isAdmin when user has admin role', async () => {
      const userData = {
        roles: {
          project_backend: ['admin', 'user'],
        },
      };

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => userData,
      } as Response);

      setApiTokenBehind('auth-token');
      const result = await useAuthStore.getState().fetchUserDetails('admin-user', 'auth-token');

      expect(result).toBe(true);
      expect(useAuthStore.getState().isAdmin).toBe(true);
    });

    it('should set isAdmin false when user has no admin role', async () => {
      const userData = {
        roles: {
          project_backend: ['user'],
        },
      };

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => userData,
      } as Response);

      const result = await useAuthStore.getState().fetchUserDetails('normal-user', 'auth-token');

      expect(result).toBe(false);
      expect(useAuthStore.getState().isAdmin).toBe(false);
    });

    it('should set isAdmin false on fetch error', async () => {
      vi.spyOn(globalThis, 'fetch').mockRejectedValueOnce(new Error('Network error'));

      const result = await useAuthStore.getState().fetchUserDetails('error-user', 'auth-token');

      expect(result).toBe(false);
      expect(useAuthStore.getState().isAdmin).toBe(false);
    });
  });
});

// helper to inject token into the api client module without import loop
function setApiTokenBehind(token: string) {
  // Use initToken internal mechanism
  localStorage.clear();
  localStorage.setItem('auth_token', token);
}
