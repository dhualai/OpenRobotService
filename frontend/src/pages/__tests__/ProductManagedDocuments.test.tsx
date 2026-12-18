import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProductManagedDocuments from '../admin/components/ProductManagedDocuments';
import { ProductApiProvider } from '../admin/components/ProductApiContext';

const api = vi.hoisted(() => ({ fetchProductDocuments: vi.fn(), saveProductDocument: vi.fn(), importProductDocument: vi.fn(), summarizeProductDocument: vi.fn(), downloadProductDocumentSource: vi.fn(), fetchTopologyDocuments: vi.fn(), saveProductTopologyLinks: vi.fn(), topologyDocumentUrl: vi.fn() }));
vi.mock('@/api/productDocuments', () => api);
vi.mock('@/shared/components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <pre>{content}</pre> }));

const source = { id: 'source-1', filename: 'meeting.docx', uploaded_at: '2026-12-11', uploaded_by: 'editor', uploaded_by_name: '张工' };
const document = { id: 'doc-1', kind: 'technical', title: '已有方案', content: '人工维护的正文', revision: 'rev-1', source, created_at: '2026-12-10', updated_at: '2026-12-11', updated_by: 'editor', updated_by_name: '张工' };
const topology = { topology_links: { technical: [], test: [] }, topology_revisions: { technical: 'r-tech', test: 'r-test' } };
function renderPage(product: 'usp' | 'ors' = 'usp') { return render(<ProductApiProvider product={product}><ProductManagedDocuments versionId="1.1.2" /></ProductApiProvider>); }

describe('产品版本技术与测试文档', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchProductDocuments.mockResolvedValue({ items: [document], can_edit: true, ...topology });
    api.fetchTopologyDocuments.mockResolvedValue([{ type: 'requirement', id: 'req-test', title: '回归测试方案' }, { type: 'module', id: 'algo', title: '算法技术说明' }]);
    api.saveProductTopologyLinks.mockImplementation(async (_product, _version, _kind, items) => ({ items, revision: 'r-new' }));
    api.topologyDocumentUrl.mockImplementation((product, ref) => `/kb/${product}/${ref.type === 'module' ? 'm' : 'requirements'}/${ref.id}`);
    api.importProductDocument.mockResolvedValue({ title: '会议纪要', content: '会议原始内容', source });
    api.summarizeProductDocument.mockResolvedValue({ content: 'AI 提炼的核心结论' });
    api.saveProductDocument.mockImplementation(async (_product: string, _version: string, body: object) => ({ ...document, ...body, revision: 'rev-2' }));
  });

  it.each(['usp', 'ors'] as const)('%s 同时提供技术和测试文档入口，按版本加载', async (product) => {
    renderPage(product);
    expect(await screen.findByRole('button', { name: '新建技术方案文档' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上传测试文档' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Bug 记录文档' })).not.toBeInTheDocument();
    expect(api.fetchProductDocuments).toHaveBeenCalledWith(product, '1.1.2');
    expect(screen.getByText(/张工/)).toBeInTheDocument();
  });

  it('可以新建并保存测试文档', async () => {
    renderPage('ors');
    fireEvent.click(await screen.findByRole('button', { name: '新建测试文档' }));
    fireEvent.change(screen.getByLabelText('文档标题'), { target: { value: '调度卡顿记录' } });
    fireEvent.change(screen.getByLabelText('文档正文'), { target: { value: '# 现象\n等待超时' } });
    fireEvent.click(screen.getByRole('button', { name: '保存文档' }));
    await waitFor(() => expect(api.saveProductDocument).toHaveBeenCalledWith('ors', '1.1.2', expect.objectContaining({ kind: 'test', title: '调度卡顿记录', content: '# 现象\n等待超时' }), undefined));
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

  it.each(['usp', 'ors'] as const)('%s 搜索多选拓扑文档，保存后只展示当前版本所选项', async (product) => {
    renderPage(product);
    fireEvent.click(await screen.findByRole('button', { name: '从拓扑平台选择测试文档' }));
    const dialog = screen.getByRole('dialog', { name: '选择拓扑测试文档' });
    expect(dialog).toHaveTextContent('v1.1.2');
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /回归测试方案/ }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: '搜索拓扑文档' }), { target: { value: '算法' } });
    expect(within(dialog).queryByRole('checkbox', { name: /回归测试方案/ })).not.toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: /算法技术说明/ })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档关联' }));
    await waitFor(() => expect(api.saveProductTopologyLinks).toHaveBeenCalledWith(product, '1.1.2', 'test', [{ type: 'requirement', id: 'req-test' }], 'r-test'));
    const group = screen.getByRole('region', { name: '测试文档' });
    expect(await within(group).findByRole('link', { name: /回归测试方案/ })).toHaveAttribute('href', `/kb/${product}/requirements/req-test`);
    expect(within(group).queryByRole('link', { name: /算法技术说明/ })).not.toBeInTheDocument();
    expect(screen.getByText('人工维护的正文')).toBeInTheDocument();
    expect(api.saveProductDocument).not.toHaveBeenCalled();
  });

  it('取消不保存、失败保留选择并可重试；无法访问的已选项可单独移除', async () => {
    api.fetchProductDocuments.mockResolvedValue({ items: [], can_edit: true, ...topology, topology_links: { technical: [{ type: 'module', id: 'gone' }], test: [] } });
    api.saveProductTopologyLinks.mockRejectedValueOnce(new Error('配置已被他人修改，请刷新后重试'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '从拓扑平台选择技术方案文档' }));
    const dialog = screen.getByRole('dialog');
    await within(dialog).findByRole('checkbox', { name: /算法技术说明/ });
    expect(within(dialog).getByText(/gone/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '移除拓扑文档 module:gone' }));
    fireEvent.click(within(dialog).getByRole('checkbox', { name: /算法技术说明/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档关联' }));
    expect(await within(dialog).findByText('配置已被他人修改，请刷新后重试')).toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: /算法技术说明/ })).toBeChecked();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(api.saveProductTopologyLinks).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('候选加载失败禁止保存；只读用户没有拓扑选择入口', async () => {
    api.fetchTopologyDocuments.mockRejectedValue(new Error('拓扑平台不可用'));
    const page = renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '从拓扑平台选择测试文档' }));
    const dialog = screen.getByRole('dialog');
    expect(await within(dialog).findByText('拓扑平台不可用')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '保存文档关联' })).toBeDisabled();
    page.unmount();
    api.fetchProductDocuments.mockResolvedValue({ items: [], can_edit: false, ...topology });
    renderPage();
    await screen.findByText('暂无测试文档');
    expect(screen.queryByRole('button', { name: /从拓扑平台选择/ })).not.toBeInTheDocument();
  });

  it('409 冲突保留选择，先载入最新关联对比再使用新修订保存', async () => {
    api.saveProductTopologyLinks.mockRejectedValueOnce(Object.assign(new Error('关联已被修改'), { statusCode: 409 }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '从拓扑平台选择测试文档' }));
    const dialog = screen.getByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /回归测试方案/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档关联' }));
    expect(await within(dialog).findByText('关联已被修改')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '保存文档关联' })).toBeDisabled();
    api.fetchProductDocuments.mockResolvedValue({ items: [document], can_edit: true, topology_links: { technical: [], test: [{ type: 'module', id: 'algo' }] }, topology_revisions: { technical: 'r-tech', test: 'r-colleague' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '载入最新关联比较' }));
    expect(await within(dialog).findByRole('region', { name: '服务器最新关联' })).toHaveTextContent('算法技术说明');
    expect(within(dialog).getByRole('checkbox', { name: /回归测试方案/ })).toBeChecked();
    expect(within(dialog).getByRole('checkbox', { name: /算法技术说明/ })).not.toBeChecked();
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档关联' }));
    await waitFor(() => expect(api.saveProductTopologyLinks).toHaveBeenLastCalledWith('usp', '1.1.2', 'test', [{ type: 'requirement', id: 'req-test' }], 'r-colleague'));
  });

  it('保存期间阻止重复提交和 Escape 关闭，完成后才关闭弹窗', async () => {
    let complete!: (value: unknown) => void;
    api.saveProductTopologyLinks.mockReturnValue(new Promise((resolve) => { complete = resolve; }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '从拓扑平台选择技术方案文档' }));
    const dialog = screen.getByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /算法技术说明/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档关联' }));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '正在保存…' })).toBeDisabled();
    expect(api.saveProductTopologyLinks).toHaveBeenCalledTimes(1);
    complete({ items: [{ type: 'module', id: 'algo' }], revision: 'r-new' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await within(screen.getByRole('region', { name: '技术方案文档' })).findByRole('link', { name: /算法技术说明/ })).toHaveAttribute('href', '/kb/usp/m/algo');
  });

  it('未配置关联不加载目录；只读用户只看到已选文档', async () => {
    const page = renderPage();
    await screen.findByText('暂无测试文档');
    expect(api.fetchTopologyDocuments).not.toHaveBeenCalled();
    page.unmount();
    api.fetchProductDocuments.mockResolvedValue({ items: [], can_edit: false, ...topology, topology_links: { technical: [], test: [{ type: 'requirement', id: 'req-test' }] } });
    renderPage('ors');
    const group = await screen.findByRole('region', { name: '测试文档' });
    expect(await within(group).findByRole('link', { name: /回归测试方案/ })).toHaveAttribute('href', '/kb/ors/requirements/req-test');
    expect(screen.queryByRole('button', { name: /从拓扑平台选择/ })).not.toBeInTheDocument();
    expect(within(group).queryByRole('link', { name: /算法技术说明/ })).not.toBeInTheDocument();
  });
});
