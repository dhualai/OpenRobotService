import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { syncTimezone } from '@/api/profile';
import { readStored } from '../authStorage';
import { useAuthStore } from '../auth';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({
  createRequest: () => request, setToken: vi.fn(), clearToken: vi.fn(), setLoggingOut: vi.fn(),
}));
vi.mock('@/api/profile', () => ({ syncTimezone: vi.fn() }));

function deferredProfile() {
  let resolve!: (value: object) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<object>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function profile(grant: boolean, name: string) {
  return {
    id: name, name, usp_product_visible: grant, usp_product_access: grant,
    permissions: grant ? ['admin'] : [], roles: { project_backend: grant ? ['admin'] : [] },
  };
}

describe('USP auth visibility', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    request.mockReset();
    localStorage.clear();
    useAuthStore.setState({
      isLoggedIn: true, username: 'viewer', token: 'token', isAdmin: true,
      uspProductAccess: false, uspProductVisible: null, uspAccessLoading: false,
      name: 'initial', permissions: [],
    });
  });

  afterEach(() => vi.restoreAllMocks());

  it.each([true, false, undefined])('uses only the effective server grant: %s', async (grant) => {
    request.mockResolvedValue({ usp_product_visible: true, usp_product_access: grant, permissions: ['admin'] });
    await useAuthStore.getState().fetchUserDetails('viewer', 'token');
    expect(useAuthStore.getState().uspProductAccess).toBe(grant === true);
    expect(useAuthStore.getState().uspProductVisible).toBe(true);
    expect(useAuthStore.getState().canSubmitUspBaseline).toBe(false);
    expect(useAuthStore.getState().uspAccessLoading).toBe(false);
  });

  it('clears grants on error and logout', async () => {
    useAuthStore.setState({ uspProductAccess: true, uspProductVisible: true, canSubmitUspBaseline: true });
    request.mockRejectedValue(new Error('offline'));
    await useAuthStore.getState().fetchUserDetails('viewer', 'token');
    expect(useAuthStore.getState().uspProductAccess).toBe(false);
    expect(useAuthStore.getState().canSubmitUspBaseline).toBe(false);
    useAuthStore.setState({ uspProductAccess: true, uspProductVisible: true, canSubmitUspBaseline: true });
    useAuthStore.getState().logout();
    expect(useAuthStore.getState().uspProductAccess).toBe(false);
    expect(useAuthStore.getState().uspProductVisible).toBeNull();
    expect(useAuthStore.getState().canSubmitUspBaseline).toBe(false);
  });

  it('uses server baseline eligibility independently of product access', async () => {
    request.mockResolvedValue({ usp_product_access: false, can_submit_usp_baseline: true });
    await useAuthStore.getState().fetchUserDetails('viewer', 'token');
    expect(useAuthStore.getState().uspProductAccess).toBe(false);
    expect(useAuthStore.getState().canSubmitUspBaseline).toBe(true);
  });

  it.each(['logout', 'account switch'])('ignores a late grant after %s', async (transition) => {
    let resolveRequest!: (data: object) => void;
    request.mockReturnValue(new Promise((resolve) => { resolveRequest = resolve; }));
    const pending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    expect(useAuthStore.getState().uspAccessLoading).toBe(true);
    useAuthStore.getState().logout();
    if (transition === 'account switch') {
      useAuthStore.setState({ isLoggedIn: true, username: 'other-viewer', token: 'other-token' });
    }
    resolveRequest({ usp_product_visible: true, usp_product_access: true });
    await pending;
    expect(useAuthStore.getState().uspProductAccess).toBe(false);
    expect(useAuthStore.getState().uspProductVisible).toBeNull();
  });

  it.each(['token', 'replacement-token'])('ignores an old same-username session after login with %s', async (nextToken) => {
    const oldResponse = deferredProfile();
    const currentResponse = deferredProfile();
    request.mockReturnValueOnce(oldResponse.promise).mockReturnValueOnce(currentResponse.promise);
    const oldPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    useAuthStore.getState().logout();
    useAuthStore.getState().login({ access_token: nextToken, refresh_token: 'refresh', expires_in: 3600 }, 'viewer');
    currentResponse.resolve(profile(false, 'current-denied'));
    await vi.waitFor(() => expect(useAuthStore.getState().name).toBe('current-denied'));
    expect(useAuthStore.getState().uspAccessLoading).toBe(false);
    oldResponse.resolve(profile(true, 'old-allowed'));
    expect(await oldPending).toBe(false);
    expect(useAuthStore.getState()).toMatchObject({
      name: 'current-denied', permissions: [], isAdmin: false,
      uspProductAccess: false, uspProductVisible: false, uspAccessLoading: false,
    });
    expect(readStored('NAME')).toBe('current-denied');
    expect(syncTimezone).toHaveBeenCalledTimes(1);
  });

  it.each([true, false])('keeps the latest same-session response when its grant is %s', async (latestGrant) => {
    const olderResponse = deferredProfile();
    const latestResponse = deferredProfile();
    request.mockReturnValueOnce(olderResponse.promise).mockReturnValueOnce(latestResponse.promise);
    const olderPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    const latestPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    latestResponse.resolve(profile(latestGrant, 'latest-profile'));
    await latestPending;
    olderResponse.resolve(profile(!latestGrant, 'older-profile'));
    expect(await olderPending).toBe(false);
    expect(useAuthStore.getState()).toMatchObject({
      name: 'latest-profile', uspProductAccess: latestGrant, uspProductVisible: latestGrant, uspAccessLoading: false,
    });
    expect(readStored('NAME')).toBe('latest-profile');
    expect(syncTimezone).toHaveBeenCalledTimes(1);
  });

  it('does not clear a newer successful grant when an older request rejects', async () => {
    const olderResponse = deferredProfile();
    request.mockReturnValueOnce(olderResponse.promise).mockResolvedValueOnce(profile(true, 'latest-profile'));
    const olderPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    await useAuthStore.getState().fetchUserDetails('viewer', 'token');
    olderResponse.reject(new Error('old request failed'));
    await olderPending;
    expect(useAuthStore.getState()).toMatchObject({
      name: 'latest-profile', isAdmin: true, uspProductAccess: true, uspProductVisible: true, uspAccessLoading: false,
    });
  });

  it.each(['resolve', 'reject'])('keeps newer loading state when an older request finishes by %s', async (outcome) => {
    const olderResponse = deferredProfile();
    const latestResponse = deferredProfile();
    request.mockReturnValueOnce(olderResponse.promise).mockReturnValueOnce(latestResponse.promise);
    const olderPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    const latestPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    if (outcome === 'resolve') olderResponse.resolve(profile(true, 'old-allowed'));
    else olderResponse.reject(new Error('old request failed'));
    await olderPending;
    expect(useAuthStore.getState()).toMatchObject({
      name: 'initial', uspProductAccess: false, uspProductVisible: null, uspAccessLoading: true,
    });
    latestResponse.resolve(profile(false, 'latest-profile'));
    await latestPending;
    expect(useAuthStore.getState().uspAccessLoading).toBe(false);
  });

  it.each(['refreshAuthToken', 'ensureFreshToken'] as const)('restarts pending profile hydration when %s replaces the access token', async (action) => {
    const oldResponse = deferredProfile();
    const newResponse = deferredProfile();
    request.mockReturnValueOnce(oldResponse.promise).mockReturnValueOnce(newResponse.promise);
    const oldPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    localStorage.setItem('refresh_token', 'refresh');
    localStorage.setItem('token_expires_at', String(Date.now() + 1000));
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: true, json: async () => ({ access_token: 'refreshed-token', refresh_token: 'next-refresh', expires_in: 3600 }),
    } as Response);
    await useAuthStore.getState()[action]();
    expect(useAuthStore.getState().token).toBe('refreshed-token');
    expect(request).toHaveBeenCalledTimes(2);
    expect(useAuthStore.getState().uspAccessLoading).toBe(true);
    oldResponse.resolve(profile(true, 'old-allowed'));
    expect(await oldPending).toBe(false);
    expect(useAuthStore.getState()).toMatchObject({
      name: 'initial', uspProductAccess: false, uspProductVisible: null, uspAccessLoading: true,
    });
    expect(syncTimezone).not.toHaveBeenCalled();
    newResponse.resolve(profile(true, 'refreshed-profile'));
    await vi.waitFor(() => expect(useAuthStore.getState()).toMatchObject({
      name: 'refreshed-profile', uspProductAccess: true, uspProductVisible: true, uspAccessLoading: false,
    }));
    expect(syncTimezone).toHaveBeenCalledTimes(1);
  });

  it('rejects an already-outdated token without superseding the current profile request', async () => {
    const currentResponse = deferredProfile();
    request.mockReturnValueOnce(currentResponse.promise);
    const currentPending = useAuthStore.getState().fetchUserDetails('viewer', 'token');
    expect(await useAuthStore.getState().fetchUserDetails('viewer', 'outdated-token')).toBe(false);
    expect(request).toHaveBeenCalledTimes(1);
    expect(useAuthStore.getState().uspAccessLoading).toBe(true);
    currentResponse.resolve(profile(true, 'current-profile'));
    await currentPending;
    expect(useAuthStore.getState().uspProductAccess).toBe(true);
    expect(useAuthStore.getState().uspAccessLoading).toBe(false);
  });
});
