import { afterEach, expect, it, vi } from 'vitest';
import { taskDiscussStream } from '../ai';

vi.mock('@/stores/auth', () => ({
  useAuthStore: { getState: () => ({ ensureFreshToken: async () => {}, token: null }) },
}));

afterEach(() => { vi.unstubAllGlobals(); });

it.each([true, false])('讨论过期时不触发回复成功回调，过期状态 %s', async (stale) => {
  const result = stale ? { stale_discussion: true, reply: '请重新提问' } : { reply: '正常回复' };
  vi.stubGlobal('fetch', vi.fn(async () => new Response('event: result\ndata: ' + JSON.stringify(result) + '\n\n')));
  const onResult = vi.fn();
  const onError = vi.fn();
  const request = taskDiscussStream({ task_id: '7', query: '检查' }, { onResult, onError });
  if (stale) {
    await expect(request).rejects.toThrow(result.reply);
    expect(onError).toHaveBeenCalledWith(result.reply);
    expect(onResult).not.toHaveBeenCalled();
  } else {
    await request;
    expect(onResult).toHaveBeenCalledWith(result);
    expect(onError).not.toHaveBeenCalled();
  }
});
