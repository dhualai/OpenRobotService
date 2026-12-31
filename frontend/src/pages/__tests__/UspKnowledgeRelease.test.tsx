import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import UspKnowledgeRelease from '../admin/components/UspKnowledgeRelease';

const api = vi.hoisted(() => ({
  fetchUspKnowledgeRelease: vi.fn(), saveUspKnowledgeRelease: vi.fn(), fetchUspKnowledgeReleaseByPath: vi.fn(),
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

async function openEditor() {
  fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
  return screen.findByRole('dialog', { name: '编辑 Release 与 tip' });
}

describe('Release 人工编辑与审阅草稿', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...snapshot });
    api.fetchUspKnowledgeReleaseByPath.mockResolvedValue({ ...snapshot });
    api.saveUspKnowledgeRelease.mockImplementation(async (_versionId, payload) => ({ ...snapshot, ...payload, revision: 'rev-2', updated_by_name: '李工' }));
    api.saveUspKnowledgeReleaseByPath.mockImplementation(async (_path, payload) => ({ ...snapshot, ...payload, revision: 'rev-2' }));
    api.fetchUspReleaseHistory.mockResolvedValue({ items: [{ id: 'old-1', parent_id: null, content: '# 历史说明', tip: '历史 tip', updated_by_name: '历史作者', updated_at: '2026-12-09T10:00:00+08:00', source: 'usp' }], next_before: 'old-1' });
    api.fetchUspReleaseWorkOrders.mockResolvedValue({ items: [{ id: '001', title: '修复调度', status: '已完成' }] });
    api.generateUspReleaseDraft.mockResolvedValue({ content: '# AI 待审草稿', task_ids: ['001'] });
  });

  it('关联版本单必须审核后一起发布两版，成功才显示处理完成', async () => {
    const linked = { ...snapshot, draft_supported: true, release_task_id: '1590',
      previous_drafts: { content: '旧研发内容', customer_content: '旧客户内容' },
      review_items: [{ source: '18', outcome: '证据不足', reason: '需要核实车型' }],
      draft_content: '审核后研发版', customer_draft_content: '客户稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(linked);
    api.saveUspKnowledgeRelease.mockResolvedValue({ ...snapshot, completed_release_task_id: '1590' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑并发布 Release' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/#18 · 证据不足 · 需要核实车型/)).toBeInTheDocument();
    const publish = dialog.getByRole('button', { name: '发布两版并完成工单' });
    expect(dialog.queryByRole('button', { name: /仅发布/ })).toBeNull();
    fireEvent.click(dialog.getByText(/查看上一轮草稿/));
    expect(dialog.getByText('旧研发内容')).toBeVisible();
    expect(dialog.getByText('旧客户内容')).toBeVisible();
    expect(dialog.getByRole('textbox', { name: '客户版发布说明' })).toHaveValue('客户稿');
    expect(publish).toBeDisabled();
    const checked = dialog.getByRole('checkbox', { name: /我已审核客户版/ });
    fireEvent.click(checked);
    expect(publish).toBeEnabled();
    fireEvent.change(dialog.getByRole('textbox', { name: '客户版发布说明' }), { target: { value: '已核对客户稿' } });
    expect(publish).toBeDisabled();
    fireEvent.click(checked);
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

  it('loads the stored AI draft and keeps the published content until explicit publication', async () => {
    const stored = { ...snapshot, draft_supported: true, draft_content: '# AI 已落库草稿' };
    api.fetchUspKnowledgeRelease.mockResolvedValue(stored);
    api.saveUspKnowledgeRelease.mockImplementation(async (_versionId, payload) => payload.publish
      ? { ...stored, content: payload.content, draft_content: null, revision: 'rev-3' }
      : { ...stored, draft_content: payload.content, revision: 'rev-2' });
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
    const textarea = within(dialog).getByRole('textbox', { name: 'Release 内容' });
    expect(textarea).toHaveValue('# AI 已落库草稿');
    fireEvent.change(textarea, { target: { value: '# 已审核新版' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存草稿' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByText('原始说明')).toBeInTheDocument();
    const review = await openEditor();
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
    const editor = within(await openEditor());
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

  it('跨搜索选择字符串工单 ID，AI 仅填充可编辑草稿，必须人工保存', async () => {
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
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
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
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
    render(<UspKnowledgeRelease versionId="2.11.0" />);
    const dialog = await openEditor();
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
