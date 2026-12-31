import { useAuthStore } from '@/stores/auth';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import UspKnowledgeRelease from '../admin/components/UspKnowledgeRelease';

const api = vi.hoisted(() => ({
  reviseReleaseItem: vi.fn(), retryReleaseSync: vi.fn(), fetchUspKnowledgeRelease: vi.fn(), saveUspKnowledgeRelease: vi.fn(), fetchUspKnowledgeReleaseByPath: vi.fn(),
  saveUspKnowledgeReleaseByPath: vi.fn(), fetchUspReleaseHistory: vi.fn(), fetchUspReleaseWorkOrders: vi.fn(), generateUspReleaseDraft: vi.fn(),
}));
vi.mock('@/api/usp', () => api);
vi.mock('../admin/components/uspFeaturePreview', () => ({
  loadUspFeaturePreview: async () => ({ items: [], can_edit: true, local_pilot: false }),
}));

const snapshot = {
  version_id: '2.11.0', content: '# 原始说明', tip: '原始 tip', revision: 'rev-1', can_edit: true,
  path: 'team/USP/release.md', updated_by: 'u1', updated_by_name: '张工', updated_at: '2026-12-10T10:00:00+08:00',
  public_notice: 'Release 将公开，请勿包含敏感信息',
};

async function openEditor(inline = false) {
  fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
  return screen.findByRole(inline ? 'region' : 'dialog', { name: '编辑 Release 与 tip' });
}

describe('Release 人工编辑与审阅草稿', () => {
  const initialPermissions = useAuthStore.getState().permissions;
  afterEach(() => { act(() => useAuthStore.setState({ permissions: initialPermissions })); });
  beforeEach(() => {
    useAuthStore.setState({ permissions: [] });
    vi.resetAllMocks();
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot });
    api.fetchUspKnowledgeReleaseByPath.mockResolvedValue({ ...snapshot });
    api.saveUspKnowledgeRelease.mockImplementation(async (_versionId, payload) => ({ ...snapshot, ...payload, revision: 'rev-2', updated_by_name: '李工' }));
    api.saveUspKnowledgeReleaseByPath.mockImplementation(async (_path, payload) => ({ ...snapshot, ...payload, revision: 'rev-2' }));
    api.fetchUspReleaseHistory.mockResolvedValue({ items: [{ id: 'old-1', parent_id: null, content: '# 历史说明', tip: '历史 tip', updated_by_name: '历史作者', updated_at: '2026-12-09T10:00:00+08:00', source: 'usp' }], next_before: 'old-1' });
    api.fetchUspReleaseWorkOrders.mockResolvedValue({ items: [{ id: '001', title: '修复调度', status: '已完成' }] });
    api.generateUspReleaseDraft.mockResolvedValue({ content: '# AI 待审草稿', task_ids: ['001'] });
  });

  it('按分析修订核对归属，失败重试不重复发布', async () => {
    const doc = { ...snapshot, draft_supported: true, evolution: {
      analysis_id: 'A1', analysis_revision: 2, publication_id: 'P1', status: 'failed', coverage: 'complete',
      has_draft: true, can_review_published: true, draft_revision: 'D1',
      required_actions: [], progress: {}, sources: { '1': '支持库区' },
      items: [{ item_id: '1', sources: ['1'], kind: '待核对', name: '库区筛选', can_create: true }],
      features: [{ feature_id: 'F08', name: '任务列表', platform: '调度', scope: '原有列表筛选' }],
    } };
    api.fetchUspKnowledgeRelease.mockResolvedValue(doc);
    api.reviseReleaseItem.mockResolvedValue(doc);
    api.retryReleaseSync.mockResolvedValue(doc);
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByText(/功能归属/));
    fireEvent.click(screen.getByRole('button', { name: '核对归属' }));
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'F08' } });
    expect(screen.getByText(/原有列表筛选/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('核对依据'), { target: { value: '沿用原有筛选' } });
    fireEvent.click(screen.getByRole('button', { name: '保存到草稿' }));
    await waitFor(() => expect(api.reviseReleaseItem).toHaveBeenCalledWith('2.11.0', expect.objectContaining({
      target: 'draft', draft_revision: 'D1',
    })));
    fireEvent.click(screen.getByRole('button', { name: '核对已发布归属' }));
    fireEvent.click(screen.getByRole('button', { name: '核对归属' }));
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'F08' } });
    fireEvent.change(screen.getByLabelText('核对依据'), { target: { value: '核对正式发布' } });
    fireEvent.click(screen.getByRole('button', { name: '保存归属' }));
    await waitFor(() => expect(api.reviseReleaseItem).toHaveBeenCalledWith('2.11.0', expect.objectContaining({
      analysis_id: 'A1', analysis_revision: 2, item_id: '1', publication_id: 'P1', feature_id: 'F08', target: 'published',
    })));
    fireEvent.click(screen.getByRole('button', { name: '重试同步' }));
    await waitFor(() => expect(api.retryReleaseSync).toHaveBeenCalledWith('2.11.0', 'P1'));
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('阅读页不进入编辑即可发布已保存的两版草稿并完成版本单', async () => {
    const done = vi.fn();
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, content: null, tip: '',
      release_task_id: '1591', draft_content: '研发稿', customer_draft_content: '客户稿', draft_tip: '提示' });
    api.saveUspKnowledgeRelease.mockResolvedValue({ ...snapshot, completed_release_task_id: '1591' });
    render(<UspKnowledgeRelease versionId="2.11.0" onTaskCompleted={done} />);
    fireEvent.click(await screen.findByRole('button', { name: '发布两版并完成工单' }));
    expect(screen.queryByRole('textbox')).toBeNull();
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', {
      content: '研发稿', customer_content: '客户稿', tip: '提示', revision: 'rev-1', publish: true, publish_customer: true,
    });
  });

  it('保存客户草稿后直接预览新稿并可用新 revision 发布两版，无需重新编辑', async () => {
    const current = { ...snapshot, draft_supported: true, release_task_id: '1591', published_at: '2026-12-31',
      customer_published_at: '2026-12-31', customer_content: '旧客户稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(current);
    api.saveUspKnowledgeRelease.mockResolvedValueOnce({ ...current, revision: 'rev-2', customer_draft_content: '# 新客户稿' })
      .mockResolvedValueOnce({ ...current, release_task_id: null, completed_release_task_id: '1591', customer_content: '# 新客户稿' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑并发布 Release' }));
    fireEvent.click(screen.getByRole('button', { name: '客户版' }));
    fireEvent.change(screen.getByRole('textbox', { name: '客户版发布说明' }), { target: { value: '# 新客户稿' } });
    fireEvent.click(screen.getByRole('button', { name: '研发版' }));
    const save = screen.getByRole('button', { name: '保存草稿' });
    const toolbar = screen.getByRole('group', { name: '切换编辑内容' }).parentElement!;
    expect(toolbar).toContainElement(save);
    expect(toolbar).toContainElement(screen.getByRole('button', { name: '发布两版并完成工单' }));
    fireEvent.click(save);
    expect(await screen.findByRole('heading', { name: '新客户稿' })).toBeVisible();
    expect(screen.queryByText('预览待发布稿')).toBeNull();
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledTimes(1);
    expect(api.saveUspKnowledgeRelease.mock.calls[0][1]).not.toHaveProperty('publish_customer');
    const publish = screen.getByRole('button', { name: '发布两版并完成工单' });
    expect(screen.getByRole('group', { name: '切换编辑内容' }).parentElement).toContainElement(publish);
    fireEvent.click(publish);
    expect(await screen.findByText(/版本单 #1591 已处理完成/)).toBeVisible();
    expect(api.saveUspKnowledgeRelease).toHaveBeenLastCalledWith('2.11.0', expect.objectContaining({
      revision: 'rev-2', customer_content: '# 新客户稿', publish: true, publish_customer: true,
    }));
  });

  it('刷新、编辑、存草稿和再次发布都保留工单完成提示，且不重复触发完成回调', async () => {
    const done = vi.fn();
    const current = { ...snapshot, draft_supported: true, release_requires_both: true,
      published_at: '2026-12-31', customer_published_at: '2026-12-31', resolved_release_task_id: '1591',
      customer_content: '客户稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(current);
    api.saveUspKnowledgeRelease.mockResolvedValueOnce({ ...current, revision: 'rev-2', draft_content: '新版说明' })
      .mockResolvedValueOnce({ ...current, content: '新版说明', revision: 'rev-3' });
    render(<UspKnowledgeRelease versionId="2.11.0" onTaskCompleted={done} />);
    const hint = /版本单 #1591 已处理完成/;
    expect(await screen.findByText(hint)).toBeVisible();
    const editor = within(await openEditor(true));
    expect(screen.getByText(hint)).toBeVisible();
    fireEvent.change(editor.getByRole('textbox'), { target: { value: '新版说明' } });
    fireEvent.click(editor.getByText('保存草稿'));
    expect(await screen.findByText(/已处理完成。当前有未发布的修改/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '更新研发版' }));
    await screen.findByRole('button', { name: '已是最新版本' });
    expect(screen.getByText(hint)).toBeVisible();
    expect(done).not.toHaveBeenCalled();
  });

  it('已发布版本先显示最新草稿，冲突后禁止重复提交', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, published_at: '2026-12-31',
      customer_published_at: '2026-12-31', customer_content: '旧稿', customer_draft_content: '新稿' });
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(new Error('版本冲突'));
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '预览待发布稿' }));
    expect(screen.getByText('新稿')).toBeVisible();
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '更新客户版' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('版本冲突');
    expect(screen.getByRole('button', { name: '更新客户版' })).toBeDisabled();
  });

  it('编辑时实时区分单版、两版、tip 和撤销修改', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, release_requires_both: true,
      published_at: '2026-12-31', customer_published_at: '2026-12-31', customer_content: '客户原文' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const editor = within(await openEditor(true));
    const button = (name: string) => editor.getByRole('button', { name });
    const type = (value: string) => fireEvent.change(editor.getByRole('textbox'), { target: { value } });
    expect(button('已是最新版本')).toBeDisabled();
    type('研发新稿');
    expect(button('更新研发版')).toBeEnabled();
    expect(button('研发版')).toHaveTextContent('待发布');
    expect(button('客户版')).toHaveTextContent('已发布');
    fireEvent.click(button('客户版'));
    type('客户新稿');
    expect(button('更新两版')).toBeEnabled();
    fireEvent.click(button('研发版'));
    type(snapshot.content);
    expect(button('更新客户版')).toBeEnabled();
    fireEvent.click(button('客户版'));
    type('  客户原文  ');
    expect(button('已是最新版本')).toBeDisabled();
    fireEvent.click(button('版本 tip'));
    type('新的 tip');
    expect(button('更新研发版')).toBeEnabled();
    expect(button('研发版')).toHaveTextContent('待发布');
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('两版已发布且同内容草稿不重复发布', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, published_at: '2026-12-31',
      customer_published_at: '2026-12-31', customer_content: '客户稿', draft_content: snapshot.content });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findByRole('button', { name: '已是最新版本' })).toBeDisabled();
  });

  it('关联版本单两版正文齐全即可一起发布，成功才显示处理完成', async () => {
    const linked = { ...snapshot, draft_supported: true, release_task_id: '1590',
      previous_drafts: { content: '旧研发内容', customer_content: '旧客户内容' },
      review_items: [{ source: '18', outcome: '证据不足', reason: '需要核实车型' }],
      draft_content: '审核后研发版', customer_draft_content: '客户稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(linked);
    api.saveUspKnowledgeRelease.mockResolvedValue({ ...snapshot, completed_release_task_id: '1590' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑并发布 Release' }));
    const dialog = within(await screen.findByRole('region', { name: '编辑 Release 与 tip' }));
    expect(dialog.getByText(/#18 · 证据不足 · 需要核实车型/)).toBeInTheDocument();
    const publish = dialog.getByRole('button', { name: '发布两版并完成工单' });
    expect(dialog.queryByRole('button', { name: /仅发布/ })).toBeNull();
    fireEvent.click(dialog.getByText(/查看上一轮草稿/));
    expect(dialog.getByText('旧研发内容')).toBeVisible();
    expect(dialog.getByText('旧客户内容')).toBeVisible();

    const edition = dialog.getByLabelText('切换编辑内容');
    const customerTab = within(edition).getByText('客户版');
    const developer = dialog.getByRole('textbox', { name: 'Release 内容' });
    const original = (developer as HTMLTextAreaElement).value;
    fireEvent.change(developer, { target: { value: '未保存的研发稿' } });
    fireEvent.click(customerTab);
    expect(dialog.getByRole('textbox', { name: '客户版发布说明' })).toHaveValue('客户稿');
    expect(customerTab).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(within(edition).getByText('版本 tip'));
    fireEvent.click(within(edition).getByText('研发版'));
    const restored = dialog.getByRole('textbox', { name: 'Release 内容' });
    expect(restored).toHaveValue('未保存的研发稿');
    fireEvent.change(restored, { target: { value: original } });
    fireEvent.click(customerTab);
    expect(dialog.queryByRole('checkbox', { name: /我已审核客户版/ })).toBeNull();
    expect(publish).toBeEnabled();
    const customer = dialog.getByRole('textbox', { name: '客户版发布说明' });
    fireEvent.change(customer, { target: { value: '  ' } });
    expect(publish).toBeDisabled();
    fireEvent.change(customer, { target: { value: '已核对客户稿' } });
    expect(publish).toBeEnabled();
    fireEvent.click(publish);
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', expect.objectContaining({
      publish: true, publish_customer: true, customer_content: '已核对客户稿', content: '审核后研发版',
    })));
    expect(await screen.findByText(/版本单 #1590 已处理完成/)).toBeInTheDocument();
  });

  it('显示公开警告、tip、编辑人和时间，人工保存内容及 revision', async () => {
    const onEdit = vi.fn();
    render(<UspKnowledgeRelease versionId="2.11.0" onEdit={onEdit} />);
    expect(await screen.findByText('原始 tip')).toBeInTheDocument();
    expect(screen.getByText(/张工/)).toBeInTheDocument();
    expect(screen.getByText(/2026-12-10/)).toBeInTheDocument();
    expect(screen.getByText('Release 将公开，请勿包含敏感信息')).toBeInTheDocument();
    const dialog = await openEditor();
    expect(onEdit).toHaveBeenCalledOnce();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '# 人工说明' } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '版本 tip' }), { target: { value: '人工 tip' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', { content: '# 人工说明', tip: '人工 tip', revision: 'rev-1' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByText('人工说明')).toBeInTheDocument();
    expect(screen.getByText('人工 tip')).toBeInTheDocument();
    expect(screen.getByText(/李工/)).toBeInTheDocument();
  });

  it('取消不保存，再次进入从当前快照开始', async () => {
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '不应发布' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
    expect(screen.queryByText('不应发布')).not.toBeInTheDocument();
    await openEditor();
    expect(screen.getByRole('textbox', { name: 'Release 内容' })).toHaveValue(snapshot.content);
  });

  it('两版发布记录独立于草稿，原地预览和编辑保留未保存的 Markdown', async () => {
    const published_at = '2026-12-31T01:37:34Z';
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, published_at,
      customer_published_at: published_at, customer_content: '# 客户正文', draft_content: snapshot.content,
      customer_draft_content: '# 客户草稿' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findAllByText('已发布')).toHaveLength(1);
    expect(screen.getAllByText('待发布')).toHaveLength(1);
    expect(screen.getByRole('heading', { name: '原始说明' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '客户版' }));
    expect(screen.getByRole('heading', { name: '客户正文' })).toBeVisible();
    fireEvent.click(screen.getByText('预览草稿'));
    expect(screen.getByRole('heading', { name: '客户草稿' })).toBeVisible();
    expect(screen.queryByRole('textbox')).toBeNull();
    const editor = within(await openEditor(true));
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.change(editor.getByRole('textbox'), { target: { value: '# 本地改动' } });
    fireEvent.click(editor.getByText('预览修改'));
    expect(editor.getByRole('heading', { name: '本地改动' })).toBeVisible();
    expect(editor.queryByRole('textbox')).toBeNull();
    fireEvent.click(editor.getByText('编辑 Markdown'));
    expect(editor.getByRole('textbox')).toHaveValue('# 本地改动');
    fireEvent.click(editor.getByText('取消'));
    expect(screen.getByRole('heading', { name: '客户正文' })).toBeVisible();
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('原地排版客户稿并切换预览不提交', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true,
      release_requires_both: true, customer_content: '客户说明' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const editor = within(await openEditor(true));
    fireEvent.click(editor.getByRole('button', { name: '客户版' }));
    const source = editor.getByRole('textbox') as HTMLTextAreaElement;
    source.setSelectionRange(0, 2);
    fireEvent.click(editor.getByRole('button', { name: '加粗' }));
    expect(source).toHaveValue('**客户**说明');
    expect(editor.getByRole('button', { name: '发布两版' })).toBeEnabled();
    fireEvent.click(editor.getByRole('button', { name: '预览修改' }));
    expect(editor.getByText('客户').tagName).toBe('STRONG');
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('允许独立发布时仅发布研发版不会公开客户稿', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true, customer_draft_content: '内部草稿' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const editor = within(await openEditor(true));
    fireEvent.click(editor.getByRole('button', { name: '仅发布研发版' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', {
      content: snapshot.content, tip: snapshot.tip, revision: snapshot.revision, publish: true,
    }));
  });

  it('只有研发稿发布时仍明确标出客户版未发布', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true,
      published_at: '2026-12-31T01:37:34Z', customer_draft_content: '# 客户草稿' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findByText('已发布')).toBeVisible();
    expect(screen.getByRole('button', { name: '客户版' })).toHaveTextContent('待发布');
  });

  it('loads the stored AI draft and keeps the published content until explicit publication', async () => {
    const stored = { ...snapshot, draft_supported: true, draft_content: '# AI 已落库草稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(stored);
    api.saveUspKnowledgeRelease.mockImplementation(async (_versionId, payload) => payload.publish
      ? { ...stored, content: payload.content, draft_content: null, revision: 'rev-3' }
      : { ...stored, draft_content: payload.content, revision: 'rev-2' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor(true);
    const textarea = within(dialog).getByRole('textbox', { name: 'Release 内容' });
    expect(textarea).toHaveValue('# AI 已落库草稿');
    fireEvent.change(textarea, { target: { value: '# 已审核新版' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存草稿' }));
    await waitFor(() => expect(screen.queryByRole('region', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument());
    expect(screen.getByText('已审核新版')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '查看当前正文' }));
    expect(screen.getByText('原始说明')).toBeInTheDocument();
    const review = await openEditor(true);
    fireEvent.click(within(review).getByRole('button', { name: '确认发布' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenLastCalledWith('2.11.0', {
      content: '# 已审核新版', tip: '原始 tip', revision: 'rev-2', publish: true,
    }));
    expect(await screen.findByText('已审核新版')).toBeInTheDocument();
  });

  it('修改正文后可重新关联功能变化，发布时一起提交', async () => {
    const change = { bullet: '支持语言包导入', task_ids: ['1'], name: '语言包导入', platform: '通用支持',
      change_type: '新增', related_feature_ids: [], scope_additions: ['Excel 导入语言包'] };
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true,
      draft_content: '- 支持语言包导入', feature_changes: [change] });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const editor = within(await openEditor(true));
    fireEvent.change(editor.getByRole('textbox', { name: 'Release 内容' }), { target: { value: '- 支持从 Excel 导入语言包' } });
    fireEvent.change(editor.getByRole('combobox', { name: '对应正文条目' }), { target: { value: '支持从 Excel 导入语言包' } });
    fireEvent.click(editor.getByRole('button', { name: '确认发布' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', {
      content: '- 支持从 Excel 导入语言包', tip: '原始 tip', revision: 'rev-1', publish: true,
      feature_changes: [{ ...change, bullet: '支持从 Excel 导入语言包' }],
    }));
  });

  it('409 保留草稿，显式载入当前版本后以新 revision 人工保存', async () => {
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(Object.assign(new Error('revision conflict'), { statusCode: 409 }));
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '我的草稿' } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '版本 tip' }), { target: { value: '我的 tip' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/冲突.*草稿.*保留/);
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('我的草稿');
    expect(within(dialog).getByRole('textbox', { name: '版本 tip' })).toHaveValue('我的 tip');
    expect(within(dialog).getByRole('button', { name: '保存 Release' })).toBeDisabled();
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, content: '他人当前内容', tip: '他人 tip', revision: 'rev-other' });
    fireEvent.click(within(dialog).getByRole('button', { name: '载入最新版本进行比较' }));
    expect(await within(dialog).findByText('他人当前内容')).toBeInTheDocument();
    expect(within(dialog).getByText('他人 tip')).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('我的草稿');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenLastCalledWith('2.11.0', { content: '我的草稿', tip: '我的 tip', revision: 'rev-other' }));
  });

  it('冲突后载入最新内容再取消，页面保留最新快照而非过期正文', async () => {
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(Object.assign(new Error('conflict'), { statusCode: 409 }));
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    const refresh = await within(dialog).findByRole('button', { name: '载入最新版本进行比较' });
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, content: '# 最新服务器正文', revision: 'rev-other' });
    fireEvent.click(refresh);
    await within(dialog).findByText('# 最新服务器正文');
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(screen.getByRole('heading', { name: '最新服务器正文' })).toBeInTheDocument();
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledOnce();
  });

  it('普通保存失败保留草稿，允许人工重试', async () => {
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(new Error('保存失败'));
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '待重试' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('保存失败');
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('待重试');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('只读历史比较正文和 tip，支持分页并保留前页', async () => {
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '查看历史' }));
    const history = await screen.findByRole('region', { name: 'Release 历史' });
    fireEvent.click(await within(history).findByRole('button', { name: /历史作者/ }));
    expect(within(history).getByText('# 历史说明')).toBeInTheDocument();
    expect(within(history).getByText('# 原始说明')).toBeInTheDocument();
    expect(within(history).getByText('历史 tip', { selector: 'pre' })).toBeInTheDocument();
    expect(within(history).getByText('原始 tip')).toBeInTheDocument();
    expect(within(history).queryByRole('textbox')).not.toBeInTheDocument();
    api.fetchUspReleaseHistory.mockResolvedValue({ items: [{ id: 'old-2', content: '更早内容', tip: '', updated_by: 'u2', updated_at: '2026-12-08' }] });
    fireEvent.click(within(history).getByRole('button', { name: '加载更早历史' }));
    expect(await within(history).findByRole('button', { name: /u2/ })).toBeInTheDocument();
    expect(api.fetchUspReleaseHistory).toHaveBeenLastCalledWith('2.11.0', { limit: 20, before: 'old-1' });
    expect(within(history).getByRole('button', { name: /历史作者/ })).toBeInTheDocument();
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('查看历史发布在工具栏下方展开并可阅读已发布两版和 tip', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, draft_supported: true });
    api.fetchUspReleaseHistory.mockResolvedValue({ items: [{ id: 'head', source: 'usp_editor',
      content: '# 研发记录', customer_content: '# 客户记录', tip: '上线说明' }] });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '查看历史发布' }));
    const panel = await screen.findByRole('region', { name: 'Release 历史' });
    expect(panel.previousElementSibling).toHaveClass('release-toolbar');
    fireEvent.click(await within(panel).findByRole('button', { name: /当前发布稿/ }));
    for (const text of ['研发记录', '客户记录', '上线说明']) expect(within(panel).getByText(text)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '收起历史发布' }));
    expect(panel).not.toBeInTheDocument();
  });

  it('一般编辑人员不显示开发工具或手动生成入口', async () => {
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = within(await openEditor());
    expect(dialog.queryByText('开发工具')).toBeNull();
    expect(dialog.queryByText(/生成 AI 草稿/)).toBeNull();
    expect(api.fetchUspReleaseWorkOrders).not.toHaveBeenCalled();
  });

  it('自动生成失败时普通编辑人员仍可重新生成', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, generation_status: 'failed' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = within(await openEditor());
    fireEvent.click(dialog.getByRole('button', { name: '重新生成 AI 草稿' }));
    expect(await dialog.findByRole('checkbox', { name: /修复调度/ })).toBeInTheDocument();
  });

  it('跨搜索选择字符串工单 ID，AI 仅填充可编辑草稿，必须人工保存', async () => {
    useAuthStore.setState({ permissions: ['frontend:develop'] });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    const tools = within(dialog).getByText('开发工具');
    expect(tools.closest('details')).not.toHaveAttribute('open');
    fireEvent.click(tools);
    fireEvent.click(within(dialog).getByRole('button', { name: '从工单生成 AI 草稿' }));
    expect(await within(dialog).findByRole('checkbox', { name: /修复调度.*已完成/ })).toBeInTheDocument();
    expect(within(dialog).getByText(/选择版本单后.*有权限查看的直接关联工单/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '生成草稿' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('checkbox', { name: /修复调度/ }));
    api.fetchUspReleaseWorkOrders.mockResolvedValue({ items: [{ id: 'ORS-42', title: '新功能', status: '已验收' }] });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '搜索工单' }), { target: { value: '新功能' } });
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /新功能/ }));
    expect(api.fetchUspReleaseWorkOrders).toHaveBeenLastCalledWith('新功能');
    fireEvent.click(within(dialog).getByRole('button', { name: '生成草稿' }));
    await waitFor(() => expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('# AI 待审草稿'));
    expect(api.generateUspReleaseDraft).toHaveBeenCalledWith('2.11.0', ['001', 'ORS-42']);
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
    expect(within(dialog).getByRole('textbox', { name: '版本 tip' })).toHaveValue('原始 tip');
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '# 人工审阅后内容' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', { content: '# 人工审阅后内容', tip: '原始 tip', revision: 'rev-1' }));
  });

  it('生成失败不改写正文也不保存，保留选择以供重试', async () => {
    api.generateUspReleaseDraft.mockRejectedValueOnce(new Error('生成失败'));
    useAuthStore.setState({ permissions: ['frontend:develop'] });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    const tools = within(dialog).getByText('开发工具');
    expect(tools.closest('details')).not.toHaveAttribute('open');
    fireEvent.click(tools);
    fireEvent.click(within(dialog).getByRole('button', { name: '从工单生成 AI 草稿' }));
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /修复调度/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '生成草稿' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('生成失败');
    expect(within(dialog).getByRole('checkbox', { name: /修复调度/ })).toBeChecked();
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue(snapshot.content);
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: '生成草稿' }));
    await waitFor(() => expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('# AI 待审草稿'));
  });

  it('取消生成后迟到结果不能覆盖人工草稿或自动保存', async () => {
    let finish: (value: unknown) => void = () => undefined;
    api.generateUspReleaseDraft.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    useAuthStore.setState({ permissions: ['frontend:develop'] });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    const tools = within(dialog).getByText('开发工具');
    expect(tools.closest('details')).not.toHaveAttribute('open');
    fireEvent.click(tools);
    fireEvent.click(within(dialog).getByRole('button', { name: '从工单生成 AI 草稿' }));
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /修复调度/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '生成草稿' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '取消 AI 草稿' }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '保留人工草稿' } });
    await act(async () => { finish({ content: '迟到 AI', task_ids: ['001'] }); });
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('保留人工草稿');
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  it('只读或旧快照不提供编辑入口，仍正常渲染 Markdown', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ version_id: '2.11.0', content: '**兼容旧快照**' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findByText('兼容旧快照')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument();
  });

  it('暂无正文但可编辑的版本允许创建 Release，展示同步警告', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, content: null, sync_warning: '知识库同步待重试' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findByText('该版本暂无 Release 说明')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('知识库同步待重试');
    await openEditor();
    expect(screen.getByRole('textbox', { name: 'Release 内容' })).toHaveValue('');
  });

  it('待同步内容与磁盘正文同时可见，不静默丢弃，未知作者正确显示', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot, updated_by: null, updated_by_name: null, sync_warning: '磁盘冲突', pending_content: '# 已保存待同步内容' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    expect(await screen.findByText('原始说明')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('磁盘冲突');
    expect(screen.getByText('# 已保存待同步内容')).toBeInTheDocument();
    expect(screen.getByText(/外部修改（人员未知）/)).toBeInTheDocument();
    const dialog = await openEditor();
    expect(screen.getByRole('textbox', { name: 'Release 内容' })).toHaveValue('# 已保存待同步内容');
    expect(within(dialog).getByText('# 原始说明')).toBeInTheDocument();
    expect(within(dialog).getByText('# 已保存待同步内容', { selector: 'pre' })).toBeInTheDocument();
  });

  it('503 可能已保存，保留草稿并要求刷新确认，不自动重试保存', async () => {
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(Object.assign(new Error('sync failed'), { statusCode: 503 }));
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '可能已保存' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/可能已保存.*刷新/);
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('可能已保存');
    expect(within(dialog).getByRole('button', { name: '保存 Release' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '载入最新版本进行比较' })).toBeInTheDocument();
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledOnce();
  });

  it('知识库编辑只保存正文和 revision，不通过版本端点改写 tip', async () => {
    render(<UspKnowledgeRelease knowledgePath={snapshot.path} />);
    const dialog = await openEditor();
    expect(api.fetchUspKnowledgeReleaseByPath).toHaveBeenCalledWith(snapshot.path);
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalled();
    expect(within(dialog).queryByRole('textbox', { name: '版本 tip' })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '知识库修改' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(api.saveUspKnowledgeReleaseByPath).toHaveBeenCalledWith(snapshot.path, { content: '知识库修改', revision: 'rev-1' }));
    expect(api.saveUspKnowledgeRelease).not.toHaveBeenCalled();
    expect(await screen.findByText('知识库修改')).toBeInTheDocument();
  });
});
