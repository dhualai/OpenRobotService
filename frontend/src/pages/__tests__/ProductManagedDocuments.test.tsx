import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProductManagedDocuments from '../admin/components/ProductManagedDocuments';
import { ProductApiProvider } from '../admin/components/ProductApiContext';

const api = vi.hoisted(() => ({ fetchProductDocuments: vi.fn(), saveProductDocument: vi.fn(), importProductDocument: vi.fn(), summarizeProductDocument: vi.fn(), downloadProductDocumentSource: vi.fn() }));
vi.mock('@/api/productDocuments', () => api);
vi.mock('@/shared/components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <pre>{content}</pre> }));

const source = { id: 'source-1', filename: 'meeting.docx', uploaded_at: '2026-12-11', uploaded_by: 'editor', uploaded_by_name: '张工' };
const document = { id: 'doc-1', kind: 'technical', title: '已有方案', content: '人工维护的正文', revision: 'rev-1', source, created_at: '2026-12-10', updated_at: '2026-12-11', updated_by: 'editor', updated_by_name: '张工' };
function renderPage(product: 'usp' | 'ors' = 'usp') { return render(<ProductApiProvider product={product}><ProductManagedDocuments versionId="1.1.2" /></ProductApiProvider>); }

describe('产品版本技术与 Bug 文档', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchProductDocuments.mockResolvedValue({ items: [document], can_edit: true });
    api.importProductDocument.mockResolvedValue({ title: '会议纪要', content: '会议原始内容', source });
    api.summarizeProductDocument.mockResolvedValue({ content: 'AI 提炼的核心结论' });
    api.saveProductDocument.mockImplementation(async (_product: string, _version: string, body: object) => ({ ...document, ...body, revision: 'rev-2' }));
  });

  it.each(['usp', 'ors'] as const)('%s 同时提供技术和 Bug 文档入口，按版本加载', async (product) => {
    renderPage(product);
    expect(await screen.findByRole('button', { name: '新建技术方案文档' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上传 Bug 记录文档' })).toBeInTheDocument();
    expect(api.fetchProductDocuments).toHaveBeenCalledWith(product, '1.1.2');
    expect(screen.getByText(/张工/)).toBeInTheDocument();
  });

  it('可以新建并保存 Bug 文档', async () => {
    renderPage('ors');
    fireEvent.click(await screen.findByRole('button', { name: '新建 Bug 记录文档' }));
    fireEvent.change(screen.getByLabelText('文档标题'), { target: { value: '调度卡顿记录' } });
    fireEvent.change(screen.getByLabelText('文档正文'), { target: { value: '# 现象\n等待超时' } });
    fireEvent.click(screen.getByRole('button', { name: '保存文档' }));
    await waitFor(() => expect(api.saveProductDocument).toHaveBeenCalledWith('ors', '1.1.2', expect.objectContaining({ kind: 'bug', title: '调度卡顿记录', content: '# 现象\n等待超时' }), undefined));
  });

  it('上传和 AI 只预览，显式采用并保存才更新正文', async () => {
    renderPage('ors');
    fireEvent.click(await screen.findByRole('button', { name: '编辑文档 已有方案' }));
    const dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('上传文档或会议纪要'), { target: { files: [new File(['notes'], 'meeting.docx')] } });
    expect(await within(dialog).findByText('会议原始内容')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('文档正文')).toHaveValue('人工维护的正文');
    fireEvent.click(within(dialog).getByRole('button', { name: 'AI 提炼核心内容' }));
    expect(await within(dialog).findByText('AI 提炼的核心结论')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('文档正文')).toHaveValue('人工维护的正文');
    expect(api.saveProductDocument).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: '采用 AI 草稿' }));
    expect(within(dialog).getByLabelText('文档正文')).toHaveValue('AI 提炼的核心结论');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档' }));
    await waitFor(() => expect(api.saveProductDocument).toHaveBeenCalledWith('ors', '1.1.2', expect.objectContaining({ content: 'AI 提炼的核心结论', source_id: source.id, revision: 'rev-1' }), 'doc-1'));
  });

  it('保存冲突保留草稿，载入最新版本比较后才允许重试', async () => {
    api.saveProductDocument.mockRejectedValueOnce(Object.assign(new Error('文档已修改'), { statusCode: 409 }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑文档 已有方案' }));
    fireEvent.change(screen.getByLabelText('文档正文'), { target: { value: '我的草稿' } });
    fireEvent.click(screen.getByRole('button', { name: '保存文档' }));
    expect(await screen.findByRole('button', { name: '载入最新版本比较' })).toBeInTheDocument();
    expect(screen.getByLabelText('文档正文')).toHaveValue('我的草稿');
    expect(screen.getByRole('button', { name: '保存文档' })).toBeDisabled();
    api.fetchProductDocuments.mockResolvedValue({ items: [{ ...document, content: '同事的新正文', revision: 'rev-new' }], can_edit: true });
    fireEvent.click(screen.getByRole('button', { name: '载入最新版本比较' }));
    expect(await screen.findByText('同事的新正文')).toBeInTheDocument();
    expect(screen.getByLabelText('文档正文')).toHaveValue('我的草稿');
    expect(screen.getByRole('button', { name: '保存文档' })).not.toBeDisabled();
  });

  it('AI 和上传失败都保留手工正文', async () => {
    api.summarizeProductDocument.mockRejectedValue(new Error('AI 暂不可用'));
    api.importProductDocument.mockRejectedValue(new Error('转换失败'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑文档 已有方案' }));
    fireEvent.click(screen.getByRole('button', { name: 'AI 提炼核心内容' }));
    expect(await screen.findByText('AI 暂不可用')).toBeInTheDocument();
    expect(screen.getByLabelText('文档正文')).toHaveValue('人工维护的正文');
    fireEvent.change(screen.getByLabelText('上传文档或会议纪要'), { target: { files: [new File(['notes'], 'notes.txt')] } });
    expect(await screen.findByText('转换失败')).toBeInTheDocument();
    expect(screen.getByLabelText('文档正文')).toHaveValue('人工维护的正文');
  });

  it('只读用户可查看和下载，但不能编辑或生成 AI 草稿', async () => {
    api.fetchProductDocuments.mockResolvedValue({ items: [document], can_edit: false });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '下载原件 meeting.docx' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '下载原件 meeting.docx' })).not.toBeDisabled());
    expect(api.downloadProductDocumentSource).toHaveBeenCalledWith('usp', '1.1.2', source);
    expect(screen.queryByRole('button', { name: '编辑文档 已有方案' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '新建技术方案文档' })).not.toBeInTheDocument();
  });
});
