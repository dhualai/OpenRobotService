import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const { mockRequest } = vi.hoisted(() => ({ mockRequest: vi.fn() }));

vi.mock('@/api/client', () => ({
  createRequest: () => mockRequest,
}));

import { downloadCallArtifact, parseChatArtifacts, type ChatArtifact } from '../callArtifacts';

const ARTIFACT: ChatArtifact = {
  id: 'a'.repeat(32),
  name: 'landmark.json',
  content_type: 'application/json',
  size: 2048,
  sha256: 'b'.repeat(64),
  skill: 'usp_to_keti_landmark',
  landmark_count: 87,
};

describe('callArtifacts', () => {
  beforeEach(() => {
    mockRequest.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('解析有效 artifacts 并过滤缺字段数据', () => {
    expect(parseChatArtifacts([ARTIFACT, { id: 'bad' }, null])).toEqual([ARTIFACT]);
    expect(parseChatArtifacts([])).toBeNull();
    expect(parseChatArtifacts(undefined)).toBeNull();
  });

  it('鉴权下载按消息 ID 与文件 ID 请求，并按原文件名保存', async () => {
    mockRequest.mockResolvedValue(new ArrayBuffer(8));
    const createObjectURL = vi.fn(() => 'blob:artifact');
    vi.stubGlobal('URL', { createObjectURL, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    vi.useFakeTimers();

    await downloadCallArtifact('55', ARTIFACT);

    expect(mockRequest).toHaveBeenCalledWith(`/55/${ARTIFACT.id}`, {
      skipCache: true,
      responseType: 'arrayBuffer',
    });
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(click.mock.instances[0]).toHaveAttribute('download', 'landmark.json');
    expect(click.mock.instances[0]).toHaveAttribute('href', 'blob:artifact');
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:artifact');
  });
});
