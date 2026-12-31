import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useAuthStore } from '@/stores/auth';
import UspProduct from '../admin/UspProduct';
import UspFeatures from '../admin/UspFeatures';
import { ProductContext } from '../admin/components/productApi';
import { assignFeatureCandidate, createFeatureChange, loadFeatureCandidates, loadFeatureSources, loadUspFeaturePreview, reviewFeatureChange, saveUspFeature } from '../admin/components/uspFeaturePreview';

vi.mock('../admin/components/uspFeaturePreview', () => ({
  loadUspFeaturePreview: vi.fn(),
  saveUspFeature: vi.fn(),
  loadFeatureSources: vi.fn(),
  createFeatureChange: vi.fn(),
  reviewFeatureChange: vi.fn(),
  loadFeatureCandidates: vi.fn(async () => ({ items: [], versions: [], can_edit: true })),
  syncFeatureCandidates: vi.fn(),
  assignFeatureCandidate: vi.fn(),
  createFeatureFromCandidate: vi.fn(),
  ignoreFeatureCandidate: vi.fn(),
}));

vi.mock('@/api/productDocuments', () => ({
  fetchProductDocuments: async () => ({ items: [], can_edit: false }),
  saveProductDocument: vi.fn(), importProductDocument: vi.fn(), summarizeProductDocument: vi.fn(), downloadProductDocumentSource: vi.fn(),
}));

vi.mock('@/api/productTestReports', () => ({
  fetchProductTestReports: async () => ({ items: [], next_cursor: null, environments: [] }),
}));

const api = vi.hoisted(() => ({
  fetchUspVersions: vi.fn(), fetchUspRelease: vi.fn(), fetchUspKnowledgeRelease: vi.fn(), fetchUspRequirements: vi.fn(),
  fetchUspGraph: vi.fn(), fetchUspMembers: vi.fn(), fetchUspMemberOptions: vi.fn(), saveUspMembers: vi.fn(),
  fetchUspDocuments: vi.fn(), saveUspDocuments: vi.fn(),
  fetchUspManagedVersions: vi.fn(), createUspVersion: vi.fn(), renameUspVersion: vi.fn(), skipUspCurrentVersion: vi.fn(),
  saveUspKnowledgeRelease: vi.fn(), fetchUspReleaseHistory: vi.fn(), fetchUspReleaseWorkOrders: vi.fn(), generateUspReleaseDraft: vi.fn(),
  fetchUspKnowledgeReleaseByPath: vi.fn(), saveUspKnowledgeReleaseByPath: vi.fn(),
  fetchUspReleaseTask: vi.fn(), triggerUspReleaseTask: vi.fn(),
}));
const orsReleaseTaskApi = vi.hoisted(() => ({ fetchUspReleaseTask: vi.fn(), triggerUspReleaseTask: vi.fn() }));

vi.mock('@/api/usp', () => ({
  DEFAULT_FOR_TASK_TYPES: ['requirement', 'fix'],
  ...api,
  USP_MEMBER_ROLES: ['负责人', '产品经理', '研发', '测试'],
  USP_DEVELOPMENT_ROLES: ['前端', '后端', '算法', '数据'],
  uspPortalUrl: (resource = 'usp') => `/t/app/kb/${resource}`,
}));
vi.mock('@/api/ors', () => ({
  orsProductApi: { ...api, ...orsReleaseTaskApi, uspPortalUrl: (resource = 'ors') => `/t/app/kb/${resource}` },
  setOrsCurrentVersion: vi.fn(),
}));

vi.mock('tdesign-mobile-react', () => ({
  Navbar: ({ title }: { title: string }) => <header>{title}</header>,
}));

function renderPage(url = '/admin/usp', product: 'usp' | 'ors' = 'usp') {
  return render(<MemoryRouter initialEntries={[url]}><ProductContext.Provider value={product}><UspProduct releaseOnly={url.startsWith('/version-management/release')} /></ProductContext.Provider></MemoryRouter>);
}

function HistoryControls() {
  const navigate = useNavigate();
  const { search } = useLocation();
  return <><button onClick={() => navigate(-1)}>返回</button><span>{search}</span></>;
}

function renderProductHistory(previousPage: string) {
  return render(<MemoryRouter initialEntries={[previousPage, '/admin/usp?from=dashboard']}>
    <HistoryControls />
    <Routes>
      <Route path="/admin" element={<span>后台管理</span>} />
      <Route path="/admin/usp" element={<UspProduct />} />
      <Route path="/tasks/:id" element={<span>工单详情</span>} />
    </Routes>
  </MemoryRouter>);
}

const releaseUrl = '/version-management/release';
const tester = { user_id: 'usp-tester', role: '测试', name: '测试同事', username: 'tester', default_for: [] };
const weeklyVersions = {
  items: [
    { version_id: '2.11.8', status: '计划中', development_start: '2026-12-14T09:00:00+08:00' },
    { version_id: '2.11.0', status: '当前', development_start: '2026-12-07T09:00:00+08:00' },
    { version_id: '2.10.0', status: '历史', development_start: '2026-11-30T09:00:00+08:00' },
    { version_id: '2.10.7', status: '历史', development_start: '2026-11-23T09:00:00+08:00' },
  ],
  current_version_id: '2.11.0', next_refresh_at: '2026-12-14T09:00:00+08:00', can_edit: true,
};
const releaseTaskOptions = { can_edit: true, product_manager: { id: 'pm', name: '产品经理' }, using_default_steps: false,
  steps: [{ id: '101', step_name: '版本规划' }, { id: '102', step_name: '发布验证' }] };

const editableRelease = { version_id: '2.11.0', content: '当前 Release', tip: '当前 tip', revision: 'r1', can_edit: true };
const renamedVersions = { items: [{ version_id: '2.11.3', status: '当前' }, { version_id: '2.10.0', status: '历史' }], current_version_id: '2.11.3', next_refresh_at: '2026-12-21T09:00:00+08:00', can_edit: true };

async function openReleaseDraft() {
  fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑 Release 与 tip' });
  fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '未保存正文' } });
  fireEvent.change(within(dialog).getByRole('textbox', { name: '版本 tip' }), { target: { value: '未保存 tip' } });
  return dialog;
}

describe('USP 产品页', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-07T04:00:00Z'));
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0' }, { version_id: '2.10.0' }], current_version_id: '2.11.0', can_edit: true });
    api.fetchUspReleaseTask.mockImplementation(async (versionId: string) => ({ ...releaseTaskOptions, version_id: versionId, task: null, can_generate: versionId === '2.11.0', message: '系统会自动生成本周版本单' }));
    api.createUspVersion.mockResolvedValue({ version_id: '2.11.3', items: [{ version_id: '2.11.3' }, { version_id: '2.11.0' }], current_version_id: '2.11.3', can_edit: true });
    api.renameUspVersion.mockResolvedValue({ version_id: '2.11.3', items: [{ version_id: '2.11.3' }, { version_id: '2.10.0' }], current_version_id: '2.11.3', can_edit: true });
    api.fetchUspVersions.mockResolvedValue({
      versions: [{ id: 'release-1', semver: '2.11.0', tags: ['dev'], published: false }, { id: 'release-2', semver: '2.10.0', tags: ['stable'], published: true }],
      tags: { dev: { id: 'release-1' } },
    });
    api.fetchUspRelease.mockImplementation(async (versionId: string) => ({ id: versionId, added: versionId === 'release-1' ? '真实新增内容' : '历史版本说明', fixed: '', remark: '' }));
    api.fetchUspKnowledgeRelease.mockImplementation(async (versionId: string) => ({ version_id: versionId, path: 'team/USP/release_notes/版本历史/release.md', date: '2026-12-04', title: '知识库版本说明', content: versionId === '2.11.0' ? '真实新增内容' : versionId === '2.10.0' ? '历史版本说明' : null }));
    api.fetchUspRequirements.mockResolvedValue([{ id: 'req-1', title: '真实需求文档' }, { id: 'req-2', title: '可选第二份文档' }]);
    api.fetchUspDocuments.mockResolvedValue({ document_ids: ['req-1'], can_edit: true });
    api.saveUspDocuments.mockImplementation(async (_versionId: string, documentIds: string[]) => ({ document_ids: documentIds, can_edit: true }));
    api.fetchUspGraph.mockResolvedValue({ board: 'board.json', node_w: 180, node_h: 60, domains: [{ id: 'algo', title: '算法', rel_path: 'board.json' }], nodes: [{ id: 'planning', title: '真实路径规划', x: 20, y: 20, version: 'v1.2' }], groups: [], edges: [] });
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: true });
    api.fetchUspMemberOptions.mockResolvedValue({ department_name: '智能规划研究院', items: [{ id: 'u1', name: '张工', username: 'alice' }, { id: 'u2', name: '李工', username: 'bob' }] });
    api.saveUspMembers.mockResolvedValue({ items: [{ role: '负责人', user_id: 'u1', name: '张工', username: 'alice' }], can_edit: true });
    api.saveUspKnowledgeRelease.mockReset();
    api.saveUspKnowledgeRelease.mockImplementation(async (versionId: string, payload: object) => ({ ...editableRelease, ...payload, version_id: versionId, revision: 'r2' }));
  });
  it('从讨论区卡片直达指定版本的编辑器，关闭后不重复弹出', async () => {
    api.fetchUspKnowledgeRelease.mockImplementation(async (version_id: string) => ({ ...editableRelease, version_id }));
    renderPage('/admin/usp?version=2.10.0&editRelease=1');
    const dialog = await screen.findByRole('dialog', { name: '编辑 Release 与 tip' });
    expect(dialog).toHaveTextContent('v2.10.0');
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑 Release 与 tip' })).toBeNull());
    const select = screen.getByRole('combobox', { name: '选择版本' });
    await act(async () => { fireEvent.change(select, { target: { value: '2.11.0' } }); });
    expect(api.fetchUspKnowledgeRelease).toHaveBeenLastCalledWith('2.11.0');
    await act(async () => { fireEvent.change(select, { target: { value: '2.10.0' } }); });
    expect(api.fetchUspKnowledgeRelease).toHaveBeenLastCalledWith('2.10.0');
    expect(screen.queryByRole('dialog', { name: '编辑 Release 与 tip' })).toBeNull();
  });

  it('无权编辑的卡片访客仍按只读权限展示', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ ...editableRelease, can_edit: false });
    renderPage('/admin/usp?version=2.11.0&editRelease=1');
    expect(await screen.findByText(/没有 Release 编辑权限/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('卡片版本不存在时不能回落到另一个版本的编辑器', async () => {
    renderPage('/admin/usp?version=2.3.1&editRelease=1');
    expect(await screen.findByText(/卡片对应的版本不存在或已改号/)).toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalled();
  });

  afterEach(() => { cleanup(); useAuthStore.setState({ userId: '' }); vi.useRealTimers(); });

  it('手动选版后从需求单返回仍显示所选版本，再返回不会逐个回退选版记录', async () => {
    api.fetchUspReleaseTask.mockImplementation(async (versionId: string) => ({
      version_id: versionId,
      task: versionId === '2.10.0' ? { id: '42', title: '历史版本单', status: 'in_progress', subtasks: [
        { id: '43', title: '路径优化', ticket_type: 'requirement', status: 'pending' },
      ] } : null,
    }));
    renderProductHistory('/admin');

    fireEvent.change(await screen.findByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } });
    fireEvent.click(await screen.findByRole('link', { name: /路径优化/ }));
    expect(await screen.findByText('工单详情')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');
    expect(await screen.findByText('历史版本说明')).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /路径优化/ })).toBeInTheDocument();
    expect(screen.getByText(/from=dashboard/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(await screen.findByText('后台管理')).toBeInTheDocument();
  });

  it('跳过版本后立即返回工单，迟到的保存结果不覆盖工单地址', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(true);
    api.fetchUspManagedVersions.mockResolvedValue({ ...weeklyVersions, next_planned_version_id: '2.11.8' });
    let finishSkip!: () => void;
    api.skipUspCurrentVersion.mockReturnValueOnce(new Promise((resolve) => {
      finishSkip = () => resolve({ ...weeklyVersions, version_id: '2.11.8', current_version_id: '2.11.8' });
    }));
    try {
      renderProductHistory('/tasks/43?focus=discussion&commentId=123');
      fireEvent.click(await screen.findByRole('button', { name: '跳过当前版本' }));
      expect(api.skipUspCurrentVersion).toHaveBeenCalledWith('2.11.0', '2.11.8');
      fireEvent.click(screen.getByRole('button', { name: '返回' }));
      await screen.findByText('工单详情');
      await act(async () => { finishSkip(); });
      expect(screen.getByText('工单详情')).toBeInTheDocument();
      expect(screen.getByText('?focus=discussion&commentId=123')).toBeInTheDocument();
    } finally {
      confirm.mockRestore();
    }
  });

  it('版本排期：切换版本时，开发周和下一测试周跟随所选版本', async () => {
    api.fetchUspManagedVersions.mockResolvedValue(weeklyVersions);
    renderPage();
    const selector = await screen.findByRole('combobox', { name: '选择版本' });
    const banner = screen.getByRole('region', { name: '当前查看版本' });
    expect(banner).toHaveTextContent('开发时间：2026.12.07 ～ 2026.12.13');
    expect(banner).toHaveTextContent('测试时间：2026.12.14 ～ 2026.12.20');

    fireEvent.change(selector, { target: { value: '2.10.0' } });
    await screen.findByText('历史版本说明');
    expect(banner).toHaveTextContent('开发时间：2026.11.30 ～ 2026.12.06');
    expect(banner).toHaveTextContent('测试时间：2026.12.07 ～ 2026.12.13');
    expect(banner).not.toHaveTextContent('2026.12.20');
  });

  it('版本排期：历史版本没有开发起始时间时不从版本号推算', async () => {
    renderPage('/admin/usp?version=2.10.0');
    await screen.findByText('历史版本说明');
    expect(screen.getByRole('region', { name: '当前查看版本' })).toHaveTextContent('暂无排期');
  });

  it('默认选版：按当前版本的测试角色打开准确的上周版本，手动选回当前不会跳走', async () => {
    useAuthStore.setState({ userId: tester.user_id });
    api.fetchUspManagedVersions.mockResolvedValue(weeklyVersions);
    api.fetchUspMembers.mockResolvedValueOnce({ items: [tester], can_edit: true });
    renderPage();
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.0', 'release-1');
    expect(await screen.findByText('历史版本说明')).toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalledWith('2.11.0');

    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.11.0' } });
    expect(await screen.findByText('真实新增内容')).toBeInTheDocument();
    await act(async () => { fireEvent.focus(window); });
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
  });

  it.each(['/admin/usp?version=2.11.0', '/admin/usp?version=2.10.7', releaseUrl, '/admin/ors'])('默认选版：不覆盖直达版本，也不影响其他页面 %s', async (url) => {
    useAuthStore.setState({ userId: tester.user_id });
    api.fetchUspManagedVersions.mockResolvedValue(weeklyVersions);
    api.fetchUspMembers.mockResolvedValue({ items: [tester], can_edit: true });
    const product = url === '/admin/ors' ? 'ors' : 'usp';
    if (product === 'ors') orsReleaseTaskApi.fetchUspReleaseTask.mockImplementationOnce(api.fetchUspReleaseTask);
    renderPage(url, product);
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue(url.endsWith('2.10.7') ? '2.10.7' : '2.11.0');
    if (product === 'ors' || url === releaseUrl) {
      expect(screen.getByRole('region', { name: '当前查看版本' })).not.toHaveTextContent(/开发时间|测试时间|暂无排期/);
    }
  });

  it('默认选版：跨周刷新后按新当前版本重新确认测试角色', async () => {
    useAuthStore.setState({ userId: tester.user_id });
    api.fetchUspManagedVersions.mockResolvedValueOnce(weeklyVersions).mockResolvedValue({
      ...weeklyVersions, current_version_id: '2.11.8', next_refresh_at: '2026-12-21T09:00:00+08:00',
      items: weeklyVersions.items.map((version) => version.version_id === '2.11.8'
        ? { ...version, status: '当前' } : { ...version, status: '历史' }),
    });
    api.fetchUspMembers.mockImplementation(async (versionId: string) => ({ items: versionId === '2.11.0' ? [tester] : [], can_edit: true }));
    renderPage();
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');

    vi.setSystemTime(new Date('2026-12-14T01:00:00Z'));
    await act(async () => { fireEvent.focus(window); });
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.8');
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.8', undefined);
  });

  it.each(['非测试角色', '其他测试账号', '角色读取失败', '上周缺少版本'])('默认选版：%s 时仍打开当前开发版本', async (scenario) => {
    useAuthStore.setState({ userId: tester.user_id });
    api.fetchUspManagedVersions.mockResolvedValue(scenario === '上周缺少版本'
      ? { ...weeklyVersions, items: weeklyVersions.items.filter(({ version_id }) => version_id !== '2.10.0') }
      : weeklyVersions);
    if (scenario === '角色读取失败') api.fetchUspMembers.mockRejectedValueOnce(new Error('人员请求失败'));
    else api.fetchUspMembers.mockResolvedValue({ items: [scenario === '非测试角色' ? { ...tester, role: '前端' }
      : scenario === '其他测试账号' ? { ...tester, user_id: 'different-user' } : tester], can_edit: true });
    renderPage();
    expect(await screen.findByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
  });

  it('确认跳过后打开被提前的版本，取消时不修改排期', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    api.fetchUspManagedVersions.mockResolvedValue({ ...weeklyVersions, next_planned_version_id: '2.11.8' });
    api.skipUspCurrentVersion.mockResolvedValue({ ...weeklyVersions, version_id: '2.11.8', current_version_id: '2.11.8', next_planned_version_id: null,
      items: weeklyVersions.items.map((item) => ({ ...item, status: item.version_id === '2.11.8' ? '当前' : '历史' })),
    });
    try {
      renderPage();
      const skip = await screen.findByRole('button', { name: '跳过当前版本' });
      fireEvent.click(skip);
      expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/v2\.11\.0.*v2\.11\.8/));
      expect(api.skipUspCurrentVersion).not.toHaveBeenCalled();
      fireEvent.click(skip);
      expect(api.skipUspCurrentVersion).toHaveBeenCalledWith('2.11.0', '2.11.8');
      await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.8'));
      expect(screen.getByRole('option', { name: 'v2.11.0（历史）' })).toBeInTheDocument();
    } finally {
      confirm.mockRestore();
    }
  });

  it.each([
    ['/admin/usp', 'usp', { can_edit: false }],
    ['/admin/usp', 'usp', { next_planned_version_id: null }],
    ['/admin/usp?version=2.10.0', 'usp', {}],
    ['/admin/ors', 'ors', {}],
    [releaseUrl, 'usp', {}],
  ] as const)('不在不支持跳过的视图中显示按钮：%s', async (url, product, overrides) => {
    api.fetchUspManagedVersions.mockResolvedValue({ ...weeklyVersions, next_planned_version_id: '2.11.8', ...overrides });
    if (product === 'ors') orsReleaseTaskApi.fetchUspReleaseTask.mockImplementationOnce(api.fetchUspReleaseTask);
    renderPage(url, product);
    await screen.findByRole('combobox', { name: '选择版本' });
    expect(screen.queryByRole('button', { name: '跳过当前版本' })).not.toBeInTheDocument();
  });

  it('版本加载后不展示版本定制分支卡片', async () => {
    renderPage();
    expect(await screen.findByRole('region', { name: 'Release 与版本 tip' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '版本定制分支' })).not.toBeInTheDocument();
    expect(screen.queryByText('定制分支本次暂不接入')).not.toBeInTheDocument();
  });

  it('通过链接直达指定版本并展示待发布草稿', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValueOnce({
      version_id: '2.10.0', content: null, can_edit: true, draft_content: '# 可查看的 AI 草稿',
    });
    renderPage('/admin/usp?version=2.10.0');
    expect(await screen.findByRole('heading', { name: '可查看的 AI 草稿' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');
    expect(screen.getByText('该版本暂无已发布的 Release')).toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).toHaveBeenCalledWith('2.10.0');
  });

  it('卡片标题旁发送版本单，选择阶段确认后复用系统任务详情入口', async () => {
    api.triggerUspReleaseTask.mockResolvedValue({ version_id: '2.11.0', can_generate: false, message: '已关联系统任务中的版本单', task: {
      id: '9007199254740993', title: 'USP 本周版本单 · 2.11.0', status: 'in_progress', step_name: '版本规划', assignee_name: '产品经理',
    } });
    renderPage();
    const button = await screen.findByRole('button', { name: '发送版本单' });
    expect(button.closest('.usp-card__header')).toHaveTextContent('开发进度与工单');
    expect(button.closest('.usp-card__header')).toHaveTextContent('每周自动建单');
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog', { name: '发送版本单' });
    expect(dialog).toHaveTextContent('v2.11.0');
    expect(dialog).toHaveTextContent('产品经理');
    expect(api.triggerUspReleaseTask).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByRole('combobox', { name: '起始阶段' }), { target: { value: '102' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认发送' }));
    expect(api.triggerUspReleaseTask).toHaveBeenCalledWith('2.11.0', '102');
    expect(await screen.findByRole('link', { name: /USP 本周版本单/ })).toHaveAttribute('href', '/tasks/9007199254740993');
    expect(screen.getByText(/版本规划.*产品经理/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送版本单' })).not.toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: '版本单' })).getAllByRole('link')).toHaveLength(1);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('ORS 服务号使用马卡龙蓝版本单卡片并支持手动发送', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '1.1.0' }], current_version_id: '1.1.0', can_edit: true });
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '1.1.0', can_generate: false, message: '历史版本不补建，当前版本仍按周一 09:00 切换', task: null });
    orsReleaseTaskApi.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '1.1.0', can_generate: true, message: '可选择起始阶段立即发送版本单并通知产品经理', task: null });
    orsReleaseTaskApi.triggerUspReleaseTask.mockResolvedValue({ version_id: '1.1.0', can_generate: false, message: '已关联系统任务中的版本单', task: {
      id: '9007199254740994', title: 'ORS 版本单 · 1.1.0', status: 'in_progress', step_name: '发布验证', assignee_name: '产品经理',
    } });
    renderPage('/admin/ors', 'ors');
    expect(await screen.findByText('ORS 服务号')).toBeInTheDocument();
    const button = await screen.findByRole('button', { name: '发送版本单' });
    expect(button.closest('.mac-card')).toBeInTheDocument();
    expect(screen.queryByText('待接入')).not.toBeInTheDocument();
    expect(screen.getByText('手动建单')).toBeInTheDocument();
    expect(button).toBeEnabled();
    expect(screen.queryByText(/周一 09:00|每周自动建单/)).not.toBeInTheDocument();
    expect(orsReleaseTaskApi.fetchUspReleaseTask).toHaveBeenCalledWith('1.1.0');
    expect(api.fetchUspReleaseTask).not.toHaveBeenCalled();
    expect(orsReleaseTaskApi.triggerUspReleaseTask).not.toHaveBeenCalled();
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog', { name: '发送版本单' });
    expect(dialog).not.toHaveTextContent('已由系统创建');
    fireEvent.change(within(dialog).getByRole('combobox', { name: '起始阶段' }), { target: { value: '102' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认发送' }));
    expect(orsReleaseTaskApi.triggerUspReleaseTask).toHaveBeenCalledWith('1.1.0', '102');
    expect(api.triggerUspReleaseTask).not.toHaveBeenCalled();
    const ticketLink = await screen.findByRole('link', { name: /ORS 版本单/ });
    expect(ticketLink).toHaveAttribute('href', '/tasks/9007199254740994');
    expect(ticketLink.closest('.usp-release-ticket')).toHaveAttribute('data-product-tone', 'release');
  });

  it('版本单触发失败可重试，历史版本不能生成新版本单', async () => {
    api.triggerUspReleaseTask.mockRejectedValue(new Error('产品经理配置已变更，请刷新重试'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '发送版本单' }));
    fireEvent.click(screen.getByRole('button', { name: '确认发送' }));
    expect(await screen.findByText('产品经理配置已变更，请刷新重试')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认发送' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } });
    await waitFor(() => expect(api.fetchUspReleaseTask).toHaveBeenCalledWith('2.10.0'));
    expect(screen.queryByRole('button', { name: '发送版本单' })).toBeDisabled();
  });

  it('计划版本可生成版本单，并说明人员配置默认向后继承', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0', status: '当前' }, { version_id: '2.11.1', status: '计划中' }], current_version_id: '2.11.0', can_edit: true });
    api.fetchUspReleaseTask.mockImplementation(async (versionId: string) => ({ ...releaseTaskOptions, version_id: versionId, task: null, can_generate: true, message: '系统会自动生成该版本的版本单并通知产品经理' }));
    api.triggerUspReleaseTask.mockResolvedValue({ version_id: '2.11.1', can_generate: false, message: '已关联系统任务中的版本单', task: {
      id: '42', title: 'USP 版本单 · 2.11.1', status: 'in_progress', step_name: '版本规划', assignee_name: '产品经理',
    } });
    renderPage();
    await screen.findByRole('button', { name: '编辑参与人员' });
    expect(screen.getByText(/后续未单独配置的版本默认沿用此人员配置/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.11.1' } });
    fireEvent.click(await screen.findByRole('button', { name: '发送版本单' }));
    fireEvent.click(screen.getByRole('button', { name: '确认发送' }));
    const ticketLink = await screen.findByRole('link', { name: /USP 版本单 · 2.11.1/ });
    expect(ticketLink).toHaveAttribute('href', '/tasks/42');
    expect(ticketLink.closest('.usp-release-ticket')).not.toHaveAttribute('data-product-tone');
    expect(api.triggerUspReleaseTask).toHaveBeenCalledWith('2.11.1', '101');

  });

  it('缺少模板时可选择默认阶段，并提示发送时才初始化', async () => {
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '2.11.0', task: null, can_generate: true,
      using_default_steps: true, steps: [{ id: 'default:1', step_name: '规划' }, { id: 'default:2', step_name: '构建' }, { id: 'default:3', step_name: '测试' }, { id: 'default:4', step_name: '发布' }], message: '可发送版本单' });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '发送版本单' }));
    const dialog = screen.getByRole('dialog', { name: '发送版本单' });
    expect(within(dialog).getByRole('combobox', { name: '起始阶段' })).toHaveValue('default:1');
    expect(dialog).toHaveTextContent('确认发送时初始化');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.triggerUspReleaseTask).not.toHaveBeenCalled();
  });

  it('未配置产品经理禁止发送，无编辑权限不展示发送入口', async () => {
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '2.11.0', task: null,
      product_manager: null, can_generate: false, message: '请配置且仅配置一位产品经理' });
    const page = renderPage();
    expect(await screen.findByRole('button', { name: '发送版本单' })).toBeDisabled();
    expect(screen.getByText('请配置且仅配置一位产品经理')).toBeInTheDocument();
    page.unmount();
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, can_edit: false, version_id: '2.11.0', task: null, can_generate: false, message: '只读' });
    renderPage();
    await screen.findByText('只读');
    expect(screen.queryByRole('button', { name: '发送版本单' })).not.toBeInTheDocument();
  });

  it('发送期间禁止重复提交或关闭，自动建单抢先完成也只显示原单', async () => {
    let complete!: (value: unknown) => void;
    api.triggerUspReleaseTask.mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '发送版本单' }));
    const dialog = screen.getByRole('dialog', { name: '发送版本单' });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认发送' }));
    expect(within(dialog).getByRole('button', { name: '正在发送…' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: '正在发送…' }));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(api.triggerUspReleaseTask).toHaveBeenCalledTimes(1);
    await act(async () => complete({ ...releaseTaskOptions, version_id: '2.11.0', can_generate: false, message: '已有版本单', task: {
      id: '42', title: 'USP 版本单 · 2.11.0', status: 'pending', step_name: '构建', assignee_name: '后续处理人',
    } }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /USP 版本单 · 2.11.0/ })).toHaveAttribute('href', '/tasks/42');
    expect(screen.getByText(/构建.*后续处理人/)).toBeInTheDocument();
  });

  it('按需求和 Bug 展示当前版本的子工单、详情链接及各自状态，切换版本后清空旧数据', async () => {
    const task = { id: '42', title: 'USP 版本单', status: 'in_progress', step_name: '规划', assignee_name: '产品经理' };
    api.fetchUspReleaseTask.mockImplementation(async (versionId: string) => ({
      ...releaseTaskOptions, version_id: versionId, can_generate: false, message: '已关联',
      task: versionId === '2.11.0' ? { ...task, subtasks: [
        { id: '43', title: '路径优化', ticket_type: 'requirement', status: 'pending' },
        { id: '44', title: '地图闪退', ticket_type: 'bug', status: 'resolved' },
        { id: '45', title: '基线修复', ticket_type: 'fix', status: 'closed' },
      ] } : { ...task, id: '41', subtasks: [] },
    }));
    renderPage();
    const card = within(await screen.findByRole('region', { name: '开发进度与工单' }));
    const requirement = await card.findByRole('link', { name: /路径优化/ });
    expect(requirement).toHaveAttribute('href', '/tasks/43');
    expect(requirement.closest('li')).toHaveTextContent('已挂起');
    expect(card.getByRole('button', { name: '需求单 1', pressed: true })).toBeInTheDocument();
    expect(card.queryByText(/地图闪退/)).not.toBeInTheDocument();
    fireEvent.click(card.getByRole('button', { name: 'Bug 单 2' }));
    expect(card.queryByText(/路径优化/)).not.toBeInTheDocument();
    const bug = card.getByRole('link', { name: /地图闪退/ });
    expect(bug).toHaveAttribute('href', '/tasks/44');
    expect(bug.closest('li')).toHaveTextContent('已解决');
    expect(card.getByRole('link', { name: /基线修复/ }).closest('li')).toHaveTextContent('已关闭');

    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } });
    expect(await screen.findByText('暂无需求单')).toBeInTheDocument();
    expect(screen.queryByText(/地图闪退/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Bug 单 0' }));
    expect(screen.getByText('暂无 Bug 单')).toBeInTheDocument();
  });

  it('未建版本单时也显示已选定版本的工单，不影响发送版本单', async () => {
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '2.11.0', task: null,
      can_generate: true, message: '待建单', subtasks: [
        { id: '56', title: '提前绑定的缺陷', ticket_type: 'fix', status: 'in_progress' },
      ] });
    renderPage();
    const bug = await screen.findByRole('link', { name: /提前绑定的缺陷/ });
    expect(bug).toHaveAttribute('href', '/tasks/56');
    expect(bug.closest('li')).toHaveTextContent('进行中');
    expect(screen.getByRole('button', { name: 'Bug 单 1', pressed: true })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '发送版本单' })).toBeEnabled();
    expect(within(screen.getByRole('region', { name: '版本单' })).queryByRole('link')).not.toBeInTheDocument();
  });

  it('置顶版本单，展示各单百分比，以及同栏层级与跨栏关系', async () => {
    const parentId = '9007199254740993';
    api.fetchUspReleaseTask.mockResolvedValue({ ...releaseTaskOptions, version_id: '2.11.0', can_generate: false,
      task: { id: '42', title: 'USP 发布', status: 'in_progress', subtasks: [
        { id: '43', title: '子需求', ticket_type: 'requirement', status: 'in_progress', step_name: '开发',
          assignee_name: '张三', progress_percent: 33, relations: [
            { kind: 'parent', task_id: parentId }, { kind: 'successor', task_id: '44' },
          ] },
        { id: '44', title: '地图闪退', ticket_type: 'bug', status: 'resolved', progress_percent: 100,
          relations: [{ kind: 'predecessor', task_id: '43' }] },
        { id: '45', title: '暂停的缺陷', ticket_type: 'fix', status: 'pending', progress_percent: null, relations: [] },
        { id: parentId, title: '父需求', ticket_type: 'requirement', status: 'new', progress_percent: 0,
          relations: [{ kind: 'child', task_id: '43' }] },
      ] },
    });
    renderPage();
    const version = await screen.findByRole('link', { name: /#42.*USP 发布/ });
    const parent = screen.getByRole('link', { name: /父需求/ });
    const child = screen.getByRole('link', { name: /子需求/ });
    expect(version).toHaveAttribute('href', '/tasks/42');
    expect(version.compareDocumentPosition(parent) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(parent.compareDocumentPosition(child) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const childCard = within(child.closest('li')!);
    expect(childCard.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '33');
    expect(childCard.getByText('33%')).toBeInTheDocument();
    expect(childCard.getByText('开发')).toBeInTheDocument();
    expect(childCard.getByText('张三')).toBeInTheDocument();
    expect(childCard.getByRole('link', { name: `父工单 #${parentId}` })).toHaveAttribute('href', `/tasks/${parentId}`);
    expect(childCard.getByRole('link', { name: '后置 #44' })).toHaveAttribute('href', '/tasks/44');
    expect(within(parent.closest('li')!).getByRole('progressbar', { name: /父需求/ })).toHaveAttribute('aria-valuenow', '0');

    fireEvent.click(screen.getByRole('button', { name: 'Bug 单 2' }));
    expect(screen.getByRole('progressbar', { name: /地图闪退/ })).toHaveAttribute('aria-valuenow', '100');
    expect(screen.getByRole('link', { name: '前置 #43' })).toHaveAttribute('href', '/tasks/43');
    const paused = screen.getByRole('link', { name: /暂停的缺陷/ }).closest('li')!;
    expect(paused).toHaveTextContent('已挂起');
    expect(within(paused).queryByRole('progressbar')).not.toBeInTheDocument();
    expect(within(paused).getByText('—')).toBeInTheDocument();
  });

  it('每分钟刷新子工单状态并保持正在查看的 Bug 列表', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let status = 'new';
    api.fetchUspReleaseTask.mockImplementation(async () => ({
      ...releaseTaskOptions, version_id: '2.11.0', can_generate: false, message: '已关联',
      task: { id: '42', title: 'USP 版本单', status: 'pending', subtasks: [
        { id: '43', title: '路径优化', ticket_type: 'requirement', status: 'closed' },
        { id: '44', title: '地图闪退', ticket_type: 'bug', status },
      ] },
    }));
    renderPage();
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: 'Bug 单 1' }));
    const row = () => screen.getByRole('link', { name: /地图闪退/ }).closest('li');
    expect(row()).toHaveTextContent('待处理');
    status = 'in_progress';
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(row()).toHaveTextContent('进行中');
  });

  it('展示真实数据和需求链接，不显示示例工单、进度或测试数据', async () => {
    renderPage();
    expect(await screen.findByText('真实路径规划')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /查看全部 Release|查看版本 Release/ })).not.toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /真实需求文档/ })).toHaveAttribute('href', '/t/app/kb/usp/requirements/req-1');
    expect(screen.queryByRole('link', { name: /可选第二份文档/ })).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(screen.queryByRole('option', { name: 'v3.0.0（计划中）' })).not.toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    expect(screen.queryByText(/64%|312|#901|Rose Luo|点击模块查看功能描述/)).not.toBeInTheDocument();
    expect(screen.queryByText('需求单和 Bug 单明细暂未接入')).not.toBeInTheDocument();
    expect(screen.queryByRole('group', { name: '版本子工单' })).not.toBeInTheDocument();
    expect(await screen.findByText('暂无测试报告')).toBeInTheDocument();
    expect(screen.getByText('通知暂未接入')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /新增分支|添加 tip/ })).not.toBeInTheDocument();
  });

  it.each(['usp', 'ors'] as const)('%s 产品页在版本文档正上方展示自动化测试与通知', async (product) => {
    if (product === 'ors') orsReleaseTaskApi.fetchUspReleaseTask.mockImplementationOnce(api.fetchUspReleaseTask);
    renderPage(`/admin/${product}`, product);
    const reports = await screen.findByRole('region', { name: '自动化测试与通知' });
    expect(reports.nextElementSibling).toHaveAttribute('aria-label', '版本文档');
  });

  it('产品页切换版本时重新读取人员和 Release，不再显示旧的 Release 入口', async () => {
    renderPage();
    await screen.findByRole('combobox', { name: '选择版本' });
    await act(async () => { fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } }); });
    expect(screen.queryByRole('link', { name: /查看全部 Release|查看版本 Release/ })).not.toBeInTheDocument();
    expect(await screen.findByText('历史版本说明')).toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).toHaveBeenLastCalledWith('2.10.0');
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.10.0', 'release-2');
  });

  it('独立功能目录展示跨版本功能并默认隐藏待审变化', async () => {
    vi.mocked(loadUspFeaturePreview).mockResolvedValue({ can_edit: true, local_pilot: true, items: [
      {
        feature_id: 'MAP-01', platform: '算法服务', name: '地图预处理', scope: '在应用地图前完成预处理。',
        changes: [{
          change_id: 'change-202', version_id: '2.11.0', change_type: '增强',
          summary: '增量预处理', review_note: '实际发布状态待确认', role: 'primary', confirmed: false,
          sources: [{ source_id: '202', original_status: '测试通过', source_type: 'requirement' }],
        }],
      },
      {
        feature_id: 'FLW-04', platform: '流程编排', name: '回调管理', scope: '查看回调结果。',
        changes: [{
          change_id: 'change-1433', version_id: '2.10.0', change_type: '增强',
          summary: '展示回调响应码', review_note: '', role: 'primary', confirmed: true,
          sources: [{ source_id: '1433', original_status: '已发布', source_type: 'requirement' }],
        }],
      },
    ] });
    render(<MemoryRouter initialEntries={['/admin/usp-features?version=2.11.0']}><UspFeatures /></MemoryRouter>);
    const catalog = await screen.findByRole('region', { name: '功能表' });
    expect(screen.queryByRole('combobox', { name: '选择版本' })).not.toBeInTheDocument();
    expect(api.fetchUspManagedVersions).not.toHaveBeenCalled();
    expect(await within(catalog).findByRole('table', { name: 'USP 功能清单' })).toBeInTheDocument();
    fireEvent.click(await within(catalog).findByText('地图预处理'));
    const planning = screen.getByRole('dialog', { name: '地图预处理' });
    expect(within(planning).queryByText('增量预处理')).not.toBeInTheDocument();
    fireEvent.click(within(planning).getByRole('button', { name: '待审' }));
    expect(within(planning).getByText('需求 #202 · 测试通过')).toBeInTheDocument();
    fireEvent.click(within(planning).getByRole('button', { name: '关闭' }));
    fireEvent.change(within(catalog).getByRole('searchbox'), { target: { value: '流程编排' } });
    expect(within(catalog).queryByText('地图预处理')).not.toBeInTheDocument();
    fireEvent.click(within(catalog).getByText('回调管理'));
    expect(within(screen.getByRole('dialog', { name: '回调管理' })).getByText('需求 #1433 · 已发布')).toBeInTheDocument();
  });

  it('功能表同时展示多个平台，将每组功能按四列排布', async () => {
    vi.mocked(loadUspFeaturePreview).mockResolvedValue({
      can_edit: false, local_pilot: true,
      items: Array.from({ length: 25 }, (_, index) => ({
        feature_id: `FEATURE-${index + 1}`, name: `功能 ${index + 1}`,
        platform: index < 20 ? '地图平台' : '流程编排', scope: '', changes: [],
      })),
    });
    render(<MemoryRouter><UspFeatures /></MemoryRouter>);
    const table = await screen.findByRole('table', { name: 'USP 功能清单' });
    expect(within(table).getAllByRole('row')).toHaveLength(8);
    expect(within(table).getByText('地图平台')).toBeInTheDocument();
    expect(within(table).getByText('流程编排')).toBeInTheDocument();
    expect(within(table).getByRole('button', { name: '功能 1' })).toBeInTheDocument();
    expect(within(table).getByRole('button', { name: '功能 21' })).toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: '所属平台' }), { target: { value: '地图平台' } });
    expect(within(table).getAllByRole('row')).toHaveLength(6);
    expect(within(table).getByRole('button', { name: '功能 1' })).toBeInTheDocument();
    expect(within(table).queryByRole('button', { name: '功能 21' })).not.toBeInTheDocument();
  });

  it('在平台主表直接展示和搜索每条具体功能', async () => {
    vi.mocked(loadUspFeaturePreview).mockResolvedValue({
      can_edit: false, local_pilot: true, items: [{
        feature_id: 'SUP-02', platform: '通用/平台支持', name: '数据库兼容与迁移',
        scope: 'PostgreSQL 兼容\n达梦数据库兼容\n数据库迁移兼容。资料：历史工单', changes: [],
      }],
    });
    render(<MemoryRouter><UspFeatures /></MemoryRouter>);
    const table = await screen.findByRole('table', { name: 'USP 功能清单' });
    const capabilities = within(table).getByRole('list', { name: '数据库兼容与迁移具体功能' });
    expect(within(capabilities).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'PostgreSQL 兼容', '达梦数据库兼容', '数据库迁移兼容',
    ]);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'PostgreSQL' } });
    expect(within(table).getByRole('button', { name: '数据库兼容与迁移' })).toBeInTheDocument();
    expect(within(table).queryByText('历史工单')).not.toBeInTheDocument();
  });

  it('编辑功能、登记来源工单和审核变化均调用持久化接口', async () => {
    vi.mocked(loadUspFeaturePreview).mockResolvedValue({
      can_edit: true, local_pilot: true, items: [{
        feature_id: 'MAP-01', platform: '算法服务', name: '地图预处理', scope: '', implementation_evidence: '产品手册 §8.10',
        changes: [{
          change_id: 'change-2382', version_id: '2.11.1', change_type: '修复',
          summary: '进度兼容修复', review_note: '', role: 'primary', confirmed: false, can_approve: true,
          sources: [{ source_id: '2382', original_status: '已修复', source_type: 'bug' }],
        }],
      }],
    });
    vi.mocked(loadFeatureSources).mockResolvedValue({
      items: [{ id: 'bug:2382', number: '2382', type: 'bug', title: '进度兼容修复', status: '已修复' }],
    });
    render(<MemoryRouter><UspFeatures /></MemoryRouter>);
    fireEvent.click(await screen.findByText('地图预处理'));
    fireEvent.click(screen.getByRole('button', { name: '编辑功能' }));
    fireEvent.change(screen.getByLabelText('功能名'), { target: { value: '地图预处理计算' } });
    fireEvent.click(screen.getByRole('button', { name: '保存功能' }));
    await waitFor(() => expect(saveUspFeature).toHaveBeenCalledWith(expect.objectContaining({ name: '地图预处理计算' }), true));

    fireEvent.click(screen.getByRole('button', { name: '新增版本变化' }));
    fireEvent.change(screen.getByLabelText('变化版本'), { target: { value: '2.11.1' } });
    fireEvent.click(screen.getByRole('button', { name: '读取来源工单' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: /#2382/ }));
    fireEvent.change(screen.getByLabelText('变化说明'), { target: { value: '修复预处理进度' } });
    fireEvent.click(screen.getByRole('button', { name: '保存待审变化' }));
    await waitFor(() => expect(createFeatureChange).toHaveBeenCalledWith(expect.objectContaining({
      version_id: '2.11.1', source_ids: ['bug:2382'], feature_id: 'MAP-01',
    })));
    fireEvent.click(screen.getByRole('button', { name: '通过' }));
    await waitFor(() => expect(reviewFeatureChange).toHaveBeenCalledWith('change-2382', 'approved', ''));
  });

  it('待归类工单可关联已有功能并保存为待审变化', async () => {
    vi.mocked(loadUspFeaturePreview).mockResolvedValue({ can_edit: true, local_pilot: true, items: [{
      feature_id: 'MAP-01', platform: '算法服务', name: '地图预处理', scope: '', changes: [],
    }] });
    vi.mocked(loadFeatureCandidates).mockResolvedValueOnce({
      can_edit: true,
      versions: [{ version_id: '2.11.2', pending: 1, total: 1 }],
      items: [{
        id: 7, version_id: '2.11.2', source_type: 'requirement', source_id: '1461',
        source_title: '循环节点退出', source_status: 'resolved', platform: '流程编排',
        status: 'pending', change_id: null, feature_id: null, reason: '', created_at: '', handled_by: '', handled_at: '',
      }],
    });
    vi.mocked(assignFeatureCandidate).mockResolvedValue({});
    render(<MemoryRouter><UspFeatures /></MemoryRouter>);
    expect(await screen.findByText('循环节点退出')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关联已有功能' }));
    fireEvent.click(screen.getByRole('button', { name: '保存待审变化' }));
    await waitFor(() => expect(assignFeatureCandidate).toHaveBeenCalledWith(7, expect.objectContaining({
      feature_id: 'MAP-01', summary: '循环节点退出',
    })));
  });

  it('无 Release 时仍展示已维护版本，允许配置文档和人员', async () => {
    api.fetchUspVersions.mockResolvedValue({ versions: [], tags: {} });
    api.fetchUspKnowledgeRelease.mockResolvedValue({ content: null });
    renderPage();
    expect(await screen.findByText('真实路径规划')).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /真实需求文档/ })).toBeInTheDocument();
    expect(api.fetchUspRelease).not.toHaveBeenCalled();
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.0', undefined);
    expect(await screen.findByRole('button', { name: '编辑参与人员' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: '配置产品文档' })).toBeInTheDocument();
  });

  it('只读用户不显示人员编辑按钮', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: false });
    api.fetchUspDocuments.mockResolvedValue({ document_ids: [], can_edit: false });
    renderPage();
    await screen.findByRole('combobox', { name: '选择版本' });
    expect(screen.queryByRole('link', { name: /查看全部 Release|查看版本 Release/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑参与人员' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '配置产品文档' })).not.toBeInTheDocument();
  });

  it('按当前版本保存研究院候选人及默认工单类型', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本参与人员' });
    expect(within(dialog).getByText('仅可选择智能规划研究院在职人员')).toBeInTheDocument();
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /张工/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', [{ role: '负责人', user_id: 'u1', default_for: [] }]));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByText('张工')).toBeInTheDocument();
  });

  it('保存失败保留编辑选择并展示错误', async () => {
    api.saveUspMembers.mockRejectedValue(new Error('人员部门已变更'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /张工/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('人员部门已变更');
    expect(within(dialog).getByRole('checkbox', { name: /张工/ })).toBeChecked();
  });

  it('拓扑支持缩放和复位', async () => {
    renderPage();
    await screen.findByText('真实路径规划');
    await screen.findByRole('button', { name: '编辑参与人员' });
    fireEvent.click(screen.getByRole('button', { name: '放大拓扑' }));
    expect(screen.getByText('110%')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '复位拓扑' }));
    expect(screen.getByText('100%')).toBeInTheDocument();
  });

  it('文档失败不影响拓扑，支持独立重试', async () => {
    api.fetchUspRequirements.mockRejectedValueOnce(new Error('需求接口不可用'));
    renderPage();
    expect(await screen.findByText('需求接口不可用')).toBeInTheDocument();
    expect(await screen.findByText('真实路径规划')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试产品文档' }));
    expect(await screen.findByRole('link', { name: /真实需求文档/ })).toBeInTheDocument();
  });

  it('领域切换读取对应拓扑，子拓扑可以返回根图', async () => {
    api.fetchUspGraph.mockResolvedValue({ board: 'board.json', node_w: 180, node_h: 60, domains: [{ id: 'algo', title: '算法', rel_path: 'board.json' }, { id: 'backend', title: '后端', rel_path: 'boards/usp_backend.json' }], nodes: [{ id: 'planning', title: '真实路径规划', x: 20, y: 20 }], groups: [], edges: [] });
    renderPage();
    await screen.findByText('真实路径规划');
    fireEvent.change(screen.getByRole('combobox', { name: '功能领域' }), { target: { value: 'boards/usp_backend.json' } });
    await waitFor(() => expect(api.fetchUspGraph).toHaveBeenLastCalledWith('boards/usp_backend.json'));
    fireEvent.click(screen.getByRole('button', { name: '返回根图' }));
    await waitFor(() => expect(api.fetchUspGraph).toHaveBeenLastCalledWith(undefined));
  });

  it('更换角色和搜索只筛选研究院候选人，取消不保存', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByRole('checkbox', { name: /张工/ });
    fireEvent.change(within(dialog).getByRole('combobox', { name: '配置角色' }), { target: { value: '研发' } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '搜索人员' }), { target: { value: 'bob' } });
    expect(within(dialog).queryByRole('checkbox', { name: /张工/ })).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('checkbox', { name: /李工/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(api.saveUspMembers).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('迟到的旧版本请求不覆盖当前版本', async () => {
    let resolveOld: (value: unknown) => void = () => undefined;
    api.fetchUspKnowledgeRelease.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    renderPage(releaseUrl);
    await waitFor(() => expect(api.fetchUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0'));
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } });
    await screen.findByText('历史版本说明');
    await act(async () => { resolveOld({ version_id: '2.11.0', content: '过期内容' }); });
    expect(screen.queryByText('过期内容')).not.toBeInTheDocument();
    expect(screen.getByText('历史版本说明')).toBeInTheDocument();
  });

  it('未配置文档时展示空态，不能直接全部显示', async () => {
    api.fetchUspDocuments.mockResolvedValue({ document_ids: [], can_edit: true });
    renderPage();
    expect(await screen.findByText('当前版本未配置产品文档')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /真实需求文档/ })).not.toBeInTheDocument();
  });

  it('从拓扑需求列表搜索多选并保存到当前版本', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '配置产品文档' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本产品文档' });
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /真实需求文档/ }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: '搜索需求文档' }), { target: { value: '第二' } });
    expect(within(dialog).queryByRole('checkbox', { name: /真实需求文档/ })).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('checkbox', { name: /可选第二份文档/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档配置' }));
    await waitFor(() => expect(api.saveUspDocuments).toHaveBeenCalledWith('2.11.0', ['req-2']));
    expect(await screen.findByRole('link', { name: /可选第二份文档/ })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /真实需求文档/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('文档保存失败保留选择，取消不会写入', async () => {
    api.saveUspDocuments.mockRejectedValue(new Error('文档保存失败'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '配置产品文档' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本产品文档' });
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /可选第二份文档/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档配置' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('文档保存失败');
    expect(within(dialog).getByRole('checkbox', { name: /可选第二份文档/ })).toBeChecked();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(api.saveUspDocuments).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('link', { name: /可选第二份文档/ })).not.toBeInTheDocument();
  });

  it('切换到计划版本独立读取文档，不请求不存在的 Release', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0' }, { version_id: '3.0.0' }], current_version_id: '2.11.0', can_edit: true });
    api.fetchUspDocuments.mockImplementation(async (versionId: string) => ({ document_ids: versionId === '2.11.0' ? ['req-1'] : [], can_edit: true }));
    renderPage();
    await screen.findByRole('link', { name: /真实需求文档/ });
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '3.0.0' } });
    expect(await screen.findByText('当前版本未配置产品文档')).toBeInTheDocument();
    expect(screen.getByText('计划中')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /真实需求文档/ })).not.toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).toHaveBeenLastCalledWith('3.0.0');
    expect(api.fetchUspRelease).not.toHaveBeenCalled();
    expect(api.fetchUspDocuments).toHaveBeenLastCalledWith('3.0.0');
    expect(await screen.findByRole('button', { name: '编辑参与人员' })).toBeInTheDocument();
  });

  it('Release 接口失败不影响日期版本和配置入口', async () => {
    api.fetchUspVersions.mockRejectedValue(new Error('Release 暂不可用'));
    renderPage();
    expect(await screen.findByRole('button', { name: '重试人员版本映射' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(await screen.findByRole('button', { name: '配置产品文档' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: '编辑参与人员' })).toBeInTheDocument();
  });

  it('跨周刷新服务端列表时仍保留手动选择的历史版本', async () => {
    renderPage();
    await screen.findByRole('button', { name: '配置产品文档' });
    vi.setSystemTime(new Date('2026-12-07T16:00:00Z'));
    await act(async () => { fireEvent(document, new Event('visibilitychange')); });
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    await act(async () => { fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } }); });
    vi.setSystemTime(new Date('2026-12-14T16:00:00Z'));
    await act(async () => { fireEvent(document, new Event('visibilitychange')); });
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');
    expect(screen.queryByRole('link', { name: /查看全部 Release|查看版本 Release/ })).not.toBeInTheDocument();
  });

  it('Release 正文来自后台知识库，不使用拓扑平台的发布说明', async () => {
    api.fetchUspRelease.mockResolvedValue({ added: '不应显示的拓扑发布内容' });
    api.fetchUspKnowledgeRelease.mockResolvedValue({ version_id: '2.11.0', path: 'team/USP/release_notes/release.md', content: '# 知识库 Release\n\n知识库原始正文' });
    renderPage(releaseUrl);
    expect(await screen.findByText('知识库原始正文')).toBeInTheDocument();
    expect(screen.queryByText('不应显示的拓扑发布内容')).not.toBeInTheDocument();
    expect(api.fetchUspRelease).not.toHaveBeenCalled();
  });

  it('独立 Release 页面可重试失败的正文请求', async () => {
    api.fetchUspKnowledgeRelease.mockRejectedValueOnce(new Error('知识库说明暂不可用'));
    renderPage(releaseUrl);
    expect(await screen.findByText('知识库说明暂不可用')).toBeInTheDocument();
    expect(api.fetchUspGraph).not.toHaveBeenCalled();
    expect(api.fetchUspDocuments).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '重试知识库版本说明' }));
    expect(await screen.findByText('真实新增内容')).toBeInTheDocument();
    expect(api.fetchUspKnowledgeRelease).toHaveBeenCalledTimes(2);
  });

  it('知识库 Release 的相对图片使用同源签名地址，不执行原始 HTML', async () => {
    const imagePath = 'team/USP/release_notes/版本历史/media/diagram.png';
    api.fetchUspKnowledgeRelease.mockResolvedValue({ version_id: '2.11.0', path: 'team/USP/release_notes/版本历史/release.md', content: '![版本示意](./media/diagram.png)\n\n<script>badCode()</script>', media_sigs: { [imagePath]: 'exp=123&sig=release-signature' } });
    renderPage(releaseUrl);
    const image = await screen.findByRole('img', { name: '版本示意' });
    expect(image.getAttribute('src')).toContain(`/kb/media?path=${encodeURIComponent(imagePath)}&exp=123&sig=release-signature`);
    expect(document.querySelector('.usp-markdown script')).toBeNull();
  });

  it('人工编号的当前状态以服务端排期为准，不按编号大小改成计划中', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.8', status: '当前' }, { version_id: '3.0.0', status: '计划中' }], current_version_id: '2.11.8', next_refresh_at: '2026-12-14T09:00:00+08:00', can_edit: true });
    renderPage();
    expect(await screen.findByRole('option', { name: 'v2.11.8（当前）' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.8');
    expect(screen.getByText(/每周一.*09:00/)).toBeInTheDocument();
  });

  it('周一北京时间九点自动刷新并跟随新的当前开发版本', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-14T00:59:59Z'));
    api.fetchUspManagedVersions.mockResolvedValueOnce({ items: [{ version_id: '2.11.0', status: '当前' }, { version_id: '2.11.1', status: '计划中' }], current_version_id: '2.11.0', next_refresh_at: '2026-12-14T09:00:00+08:00', can_edit: true });
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0', status: '历史' }, { version_id: '2.11.1', status: '当前' }, { version_id: '3.0.0', status: '计划中' }], current_version_id: '2.11.1', next_refresh_at: '2026-12-21T09:00:00+08:00', can_edit: true });
    renderPage();
    await act(async () => {});
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.1');
    expect(screen.getByRole('option', { name: 'v3.0.0（计划中）' })).toBeInTheDocument();
  });

  it('Release 编辑锁定当前版本并暂停刷新，取消后恢复刷新', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue({ version_id: '2.11.0', content: '当前 Release', tip: '当前 tip', revision: 'r1', can_edit: true });
    renderPage(releaseUrl);
    fireEvent.click(await screen.findByRole('button', { name: '编辑 Release 与 tip' }));
    const dialog = await screen.findByRole('dialog', { name: '编辑 Release 与 tip' });
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '固定版本的草稿' } });
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.1', status: '当前' }, { version_id: '2.11.0', status: '历史' }], current_version_id: '2.11.1', can_edit: true });
    fireEvent(window, new Event('focus'));
    await act(async () => {});
    expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('固定版本的草稿');
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2));
  });

  it('远端改号后 focus 不切走 Release 草稿，旧版本保存 404 保留正文和 tip，取消后切到新号', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue(editableRelease);
    api.saveUspKnowledgeRelease.mockRejectedValueOnce(Object.assign(new Error('版本不存在或已改号，请刷新版本列表后重试'), { statusCode: 404 }));
    renderPage();
    const dialog = await openReleaseDraft();
    api.fetchUspManagedVersions.mockResolvedValue(renamedVersions);
    fireEvent(window, new Event('focus'));
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => {});
    expect(screen.getByRole('dialog', { name: '编辑 Release 与 tip' })).toBe(dialog);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(screen.getByRole('combobox', { name: '选择版本' })).toBeDisabled();
    expect(screen.getByRole('option', { name: 'v2.11.0（当前）' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新增版本' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '修改版本号' })).toBeDisabled();
    expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('版本不存在或已改号，请刷新版本列表后重试');
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('未保存正文');
    expect(within(dialog).getByRole('textbox', { name: '版本 tip' })).toHaveValue('未保存 tip');
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', { content: '未保存正文', tip: '未保存 tip', revision: 'r1' });
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3'));
    expect(screen.queryByRole('option', { name: /v2.11.0/ })).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '选择版本' })).not.toBeDisabled();
  });

  it('编辑开始前的版本列表请求迟到且旧号已移除，仍保留编辑上下文和旧版本选项', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue(editableRelease);
    renderPage(releaseUrl);
    await screen.findByRole('button', { name: '编辑 Release 与 tip' });
    let finishRefresh: (value: typeof renamedVersions) => void = () => undefined;
    api.fetchUspManagedVersions.mockImplementationOnce(() => new Promise((resolve) => { finishRefresh = resolve; }));
    api.fetchUspManagedVersions.mockResolvedValue(renamedVersions);
    fireEvent(window, new Event('focus'));
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2));
    const dialog = await openReleaseDraft();
    await act(async () => { finishRefresh(renamedVersions); });
    expect(screen.getByRole('dialog', { name: '编辑 Release 与 tip' })).toBe(dialog);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(screen.getByRole('option', { name: 'v2.11.0（当前）' })).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('未保存正文');
    expect(within(dialog).getByRole('textbox', { name: '版本 tip' })).toHaveValue('未保存 tip');
    expect(api.fetchUspKnowledgeRelease).not.toHaveBeenCalledWith('2.11.3');
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3'));
  });

  it('Release 草稿编辑期间暂停周一自动刷新，取消后立即获取远端改号结果', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-14T00:59:59Z'));
    api.fetchUspManagedVersions.mockResolvedValueOnce({ items: [{ version_id: '2.11.0', status: '当前' }], current_version_id: '2.11.0', next_refresh_at: '2026-12-14T09:00:00+08:00', can_edit: true });
    api.fetchUspManagedVersions.mockResolvedValue(renamedVersions);
    api.fetchUspKnowledgeRelease.mockResolvedValue(editableRelease);
    renderPage(releaseUrl);
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: '编辑 Release 与 tip' }));
    const dialog = screen.getByRole('dialog', { name: '编辑 Release 与 tip' });
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Release 内容' }), { target: { value: '跨周未保存正文' } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '版本 tip' }), { target: { value: '跨周未保存 tip' } });
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000); });
    expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(within(dialog).getByRole('textbox', { name: 'Release 内容' })).toHaveValue('跨周未保存正文');
    expect(within(dialog).getByRole('textbox', { name: '版本 tip' })).toHaveValue('跨周未保存 tip');
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '取消' })); });
    expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3');
  });

  it('人工保存成功解除 Release 编辑锁并恢复列表刷新', async () => {
    api.fetchUspKnowledgeRelease.mockResolvedValue(editableRelease);
    renderPage(releaseUrl);
    const dialog = await openReleaseDraft();
    api.fetchUspManagedVersions.mockResolvedValue(renamedVersions);
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Release' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑 Release 与 tip' })).not.toBeInTheDocument());
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3');
    expect(api.saveUspKnowledgeRelease).toHaveBeenCalledWith('2.11.0', { content: '未保存正文', tip: '未保存 tip', revision: 'r1' });
    fireEvent(window, new Event('focus'));
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(3));
  });

  it('页面恢复可见时获取新版本，但不改变正在查看的历史版本', async () => {
    renderPage(releaseUrl);
    await screen.findByText('真实新增内容');
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '2.10.0' } });
    await screen.findByText('历史版本说明');
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.1', status: '当前' }, { version_id: '2.11.0', status: '历史' }, { version_id: '2.10.0', status: '历史' }], current_version_id: '2.11.1', next_refresh_at: '2026-12-21T09:00:00+08:00', can_edit: true });
    vi.setSystemTime(new Date('2026-12-14T01:00:00Z'));
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.10.0');
    expect(await screen.findByText('历史版本说明')).toBeInTheDocument();
  });

  it('失效文档不生成链接，移除后可保存为空配置', async () => {
    api.fetchUspDocuments.mockResolvedValue({ document_ids: ['deleted-req'], can_edit: true });
    renderPage();
    expect(await screen.findByText('文档已删除或不可访问（deleted-req）')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '配置产品文档' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本产品文档' });
    expect(within(dialog).getByRole('button', { name: '保存文档配置' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: '移除文档deleted-req' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存文档配置' }));
    await waitFor(() => expect(api.saveUspDocuments).toHaveBeenCalledWith('2.11.0', []));
    expect(await screen.findByText('当前版本未配置产品文档')).toBeInTheDocument();
  });

  it('旧版本迟到的文档配置不会覆盖新版本', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0' }, { version_id: '3.0.0' }], current_version_id: '2.11.0', can_edit: true });
    let resolveOld: (value: unknown) => void = () => undefined;
    api.fetchUspDocuments.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    api.fetchUspDocuments.mockResolvedValue({ document_ids: ['req-2'], can_edit: true });
    renderPage();
    await waitFor(() => expect(api.fetchUspDocuments).toHaveBeenCalledWith('2.11.0'));
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: '3.0.0' } });
    await screen.findByRole('link', { name: /可选第二份文档/ });
    await act(async () => { resolveOld({ document_ids: ['req-1'], can_edit: true }); });
    expect(screen.queryByRole('link', { name: /真实需求文档/ })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /可选第二份文档/ })).toBeInTheDocument();
  });

  it('等待 Release 映射后再加载人员，避免将旧配置误显示为空', async () => {
    let resolveReleases: (value: unknown) => void = () => undefined;
    api.fetchUspVersions.mockImplementationOnce(() => new Promise((resolve) => { resolveReleases = resolve; }));
    renderPage();
    await screen.findByText('真实路径规划');
    expect(api.fetchUspMembers).not.toHaveBeenCalled();
    expect(await screen.findByRole('button', { name: '配置产品文档' })).toBeInTheDocument();
    await act(async () => { resolveReleases({ versions: [{ id: 'legacy', semver: 'v2.11.0' }], tags: {} }); });
    await waitFor(() => expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.0', 'legacy'));
  });

  it('Release 查询失败时保存人员必须明确确认覆盖未知旧配置', async () => {
    api.fetchUspVersions.mockRejectedValue(new Error('Release 暂不可用'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本参与人员' });
    expect(within(dialog).getByRole('alert')).toHaveTextContent('旧版参与人员可能未完整加载');
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /张工/ }));
    expect(within(dialog).getByRole('button', { name: '保存配置' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '我已了解，按当前选择覆盖人员配置' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', [{ role: '负责人', user_id: 'u1', default_for: [] }]));
  });

  it('重试 Release 映射后恢复其他角色人员，不展示历史研发或写入空配置', async () => {
    api.fetchUspVersions.mockRejectedValueOnce(new Error('Release 暂不可用'));
    api.fetchUspMembers.mockImplementation(async (_versionId: string, fallbackId?: string) => ({ items: fallbackId ? [
      { role: '负责人', user_id: 'u1', name: '旧版已配人员', username: 'alice' },
      { role: '研发', user_id: 'u2', name: '旧研发人员', username: 'bob' },
    ] : [], can_edit: true }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '重试人员版本映射' }));
    expect(await screen.findByText('旧版已配人员')).toBeInTheDocument();
    expect(screen.queryByText('旧研发人员')).not.toBeInTheDocument();
    expect(api.saveUspMembers).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '重试人员版本映射' })).not.toBeInTheDocument();
  });

  it('只展示实际维护的版本，允许跳号且不补齐日期版本', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.3' }, { version_id: '2.11.1' }], current_version_id: '2.11.3', can_edit: true });
    renderPage();
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3'));
    const selector = screen.getByRole('combobox', { name: '选择版本' });
    expect(within(selector).getAllByRole('option')).toHaveLength(2);
    expect(within(selector).queryByRole('option', { name: /2\.11\.2/ })).not.toBeInTheDocument();
  });

  it('空列表不隐式创建版本，新增时日期仅提供建议并允许跳号', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [], current_version_id: null, can_edit: true });
    renderPage();
    expect(await screen.findByText('尚未维护版本，请新增版本')).toBeInTheDocument();
    expect(api.fetchUspMembers).not.toHaveBeenCalled();
    expect(api.fetchUspDocuments).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '新增版本' }));
    const editor = await screen.findByRole('dialog', { name: '新增版本' });
    expect(within(editor).getByRole('textbox', { name: '版本号' })).toHaveValue('2.11.0');
    fireEvent.change(within(editor).getByRole('textbox', { name: '版本号' }), { target: { value: '2.11.3' } });
    fireEvent.click(within(editor).getByRole('button', { name: '保存版本' }));
    await waitFor(() => expect(api.createUspVersion).toHaveBeenCalledWith('2.11.3'));
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3'));
    expect(api.fetchUspDocuments).toHaveBeenCalledWith('2.11.3');
  });

  it('修改版本号后切换到新版本并重新加载迁移后的配置', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '修改版本号' }));
    const editor = await screen.findByRole('dialog', { name: '修改版本号' });
    fireEvent.change(within(editor).getByRole('textbox', { name: '版本号' }), { target: { value: '2.11.3' } });
    fireEvent.click(within(editor).getByRole('button', { name: '保存版本' }));
    await waitFor(() => expect(api.renameUspVersion).toHaveBeenCalledWith('2.11.0', '2.11.3', 'release-1'));
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.3'));
    expect(api.fetchUspDocuments).toHaveBeenCalledWith('2.11.3');
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.3', undefined);
  });

  it('改号冲突时保留输入与原版本，取消不保存', async () => {
    api.renameUspVersion.mockRejectedValue(new Error('目标版本已存在'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '修改版本号' }));
    const editor = await screen.findByRole('dialog', { name: '修改版本号' });
    fireEvent.change(within(editor).getByRole('textbox', { name: '版本号' }), { target: { value: '2.10.0' } });
    fireEvent.click(within(editor).getByRole('button', { name: '保存版本' }));
    expect(await within(editor).findByRole('alert')).toHaveTextContent('目标版本已存在');
    expect(within(editor).getByRole('textbox', { name: '版本号' })).toHaveValue('2.10.0');
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    fireEvent.click(within(editor).getByRole('button', { name: '取消' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.renameUspVersion).toHaveBeenCalledTimes(1);
  });

  it('版本列表失败时可重试，不回退生成日期版本', async () => {
    api.fetchUspManagedVersions.mockRejectedValueOnce(new Error('版本列表不可用'));
    renderPage();
    expect(await screen.findByText('版本列表不可用')).toBeInTheDocument();
    expect(api.fetchUspDocuments).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '重试版本列表' }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0'));
  });

  it('只读用户看不到版本维护按钮', async () => {
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.0' }], current_version_id: '2.11.0', can_edit: false });
    renderPage();
    await screen.findByRole('combobox', { name: '选择版本' });
    expect(screen.queryByRole('link', { name: /查看全部 Release|查看版本 Release/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '新增版本' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '修改版本号' })).not.toBeInTheDocument();
  });

  it.each(['forbidden', 'Release 暂不可用'])('Release 映射失败（%s）时在人员卡片提示，避免额外生成历史人员关联卡片', async (message) => {
    api.fetchUspVersions.mockRejectedValue(new Error(message));
    renderPage();
    const members = await screen.findByRole('region', { name: '版本参与人员' });
    expect(await within(members).findByRole('button', { name: '重试人员版本映射' })).toBeInTheDocument();
    expect(within(members).getByText(/旧版人员配置可能未完整读取/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '历史人员关联' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试历史人员映射' })).not.toBeInTheDocument();
    expect(screen.queryByText(message)).not.toBeInTheDocument();
    expect(api.fetchUspMembers).toHaveBeenCalledWith('2.11.0', undefined);
    expect(screen.getByRole('button', { name: '修改版本号' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '新增版本' })).toBeEnabled();
  });

  it.each([
    { button: '配置产品文档', dialog: '配置版本产品文档', checkbox: /可选第二份文档/ },
    { button: '编辑参与人员', dialog: '配置版本参与人员', checkbox: /张工/ },
  ])('编辑 $button 时跨周不切换版本或丢失草稿', async ({ button, dialog, checkbox }) => {
    vi.setSystemTime(new Date('2026-12-14T00:59:00Z'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: button }));
    const editor = await screen.findByRole('dialog', { name: dialog });
    fireEvent.click(await within(editor).findByRole('checkbox', { name: checkbox }));
    api.fetchUspManagedVersions.mockResolvedValue({ items: [{ version_id: '2.11.1', status: '当前' }, { version_id: '2.11.0', status: '历史' }], current_version_id: '2.11.1', can_edit: true });
    vi.setSystemTime(new Date('2026-12-14T01:00:00Z'));
    await act(async () => { fireEvent(document, new Event('visibilitychange')); });
    await waitFor(() => expect(api.fetchUspManagedVersions).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('combobox', { name: '选择版本' })).toHaveValue('2.11.0');
    expect(within(screen.getByRole('dialog', { name: dialog })).getByRole('checkbox', { name: checkbox })).toBeChecked();
  });
});
