// 附件上传 SSE：status 过程事件透传给 onStatus（1204 工具过程提示）。
import { describe, it, expect, vi, beforeEach } from 'vitest';

const authState = {
  token: 'tok',
  ensureFreshToken: vi.fn(async () => true),
  refreshAuthToken: vi.fn(async () => true),
};

vi.mock('@/stores/auth', () => ({
  useAuthStore: { getState: () => authState },
}));
vi.mock('@/shared/utils/session', () => ({ kickToLogin: vi.fn() }));

import { qaUploadStream } from '../ai';

function sseResponse(parts: string) {
  const bytes = new TextEncoder().encode(parts);
  let done = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => {
          if (done) return { done: true, value: undefined };
          done = true;
          return { done: false, value: bytes };
        },
        releaseLock: () => {},
      }),
    },
  };
}

describe('qaUploadStream status 透传', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    authState.ensureFreshToken.mockClear();
  });

  it('工具执行状态 → onStatus；随后 token/result 正常', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => sseResponse([
      'event: status\ndata: {"stage":"tool_running","tool":"usp_to_keti_landmark","label":"地图转换中…"}\n\n',
      'data: {"token":"转换完成"}\n\n',
      'event: result\ndata: {"action":"answer","message":"转换完成"}\n\n',
      'event: done\ndata: {}\n\n',
    ].join(''))));

    const onStatus = vi.fn();
    const onToken = vi.fn();
    const onResult = vi.fn();
    await qaUploadStream(
      'sess_1',
      [new File(['{}'], 'map.json', { type: 'application/json' })],
      '把这个地图转成科钛格式',
      { onStatus, onToken, onResult },
    );
    expect(onStatus).toHaveBeenCalledWith({
      stage: 'tool_running', tool: 'usp_to_keti_landmark', label: '地图转换中…',
    });
    expect(onToken).toHaveBeenCalledWith('转换完成');
    expect(onResult).toHaveBeenCalled();
  });
});
