import { beforeEach, describe, expect, it, vi } from 'vitest';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({ createRequest: () => request }));
import { fetchProductDocuments, importProductDocument, saveProductDocument, summarizeProductDocument } from '../productDocuments';

describe('产品版本文档 API', () => {
  beforeEach(() => { vi.clearAllMocks(); });
  it.each(['usp', 'ors'] as const)('%s 使用产品独立路由和版本编码', async (product) => {
    await fetchProductDocuments(product, 'v/1');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/v%2F1/managed-documents`, { skipCache: true });
    await saveProductDocument(product, '1.1.2', { kind: 'bug', title: '记录', content: '正文' }, 'doc-1');
    expect(request).toHaveBeenLastCalledWith(`/${product}/versions/1.1.2/managed-documents/doc-1`, expect.objectContaining({ method: 'PUT' }));
  });
  it('上传使用 FormData，AI 只调用草稿接口', async () => {
    const file = new File(['notes'], 'notes.txt');
    await importProductDocument('ors', '1.1.2', file);
    const [path, options] = request.mock.lastCall!;
    expect(path).toBe('/ors/versions/1.1.2/managed-documents/import');
    expect(options.body.get('file')).toBe(file);
    await summarizeProductDocument('usp', '1.1.2', { kind: 'technical', title: '纪要', content: '正文' });
    expect(request).toHaveBeenLastCalledWith('/usp/versions/1.1.2/managed-documents/summary', expect.objectContaining({ method: 'POST' }));
  });
});
