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

  it('上传流携带 reference_ticket_id（引用/清除/不传）', async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
      sseResponse('event: done\ndata: {}\n\n'));
    vi.stubGlobal('fetch', fetchMock);
    const f = () => [new File(['x'], 'a.png', { type: 'image/png' })];
    await qaUploadStream('sess_ref_1', f(), '基于这张单提问', {}, false, { referenceTicketId: 123 });
    const body0 = fetchMock.mock.calls[0][1]?.body as FormData;
    expect(body0).toBeInstanceOf(FormData);
    expect(body0.get('reference_ticket_id')).toBe('123');

    await qaUploadStream('sess_ref_2', f(), '不引用了', {}, false, { referenceTicketId: 0 });
    expect((fetchMock.mock.calls[1][1]?.body as FormData).get('reference_ticket_id')).toBe('0');

    await qaUploadStream('sess_ref_3', f(), '普通问题', {}, false, {});
    expect((fetchMock.mock.calls[2][1]?.body as FormData).get('reference_ticket_id')).toBeNull();
  });

  it('上传流携带 reference_ticket_ids（多张/清除；旧字段取首张兼容）', async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
      sseResponse('event: done\ndata: {}\n\n'));
    vi.stubGlobal('fetch', fetchMock);
    const f = () => [new File(['x'], 'a.png', { type: 'image/png' })];
    await qaUploadStream('sess_multi_1', f(), '对比这两张单', {}, false, { referenceTicketIds: [123, 124] });
    const body0 = fetchMock.mock.calls[0][1]?.body as FormData;
    expect(body0.get('reference_ticket_ids')).toBe('123,124');
    expect(body0.get('reference_ticket_id')).toBe('123');

    await qaUploadStream('sess_multi_2', f(), '取消引用', {}, false, { referenceTicketIds: [] });
    const body1 = fetchMock.mock.calls[1][1]?.body as FormData;
    expect(body1.get('reference_ticket_ids')).toBe('0');
    expect(body1.get('reference_ticket_id')).toBe('0');

    await qaUploadStream('sess_multi_3', f(), '普通问题', {}, false, {});
    expect((fetchMock.mock.calls[2][1]?.body as FormData).get('reference_ticket_ids')).toBeNull();
  });

});
