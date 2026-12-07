import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import UspProduct from '../admin/UspProduct';

const api = vi.hoisted(() => ({
  fetchUspVersions: vi.fn(), fetchUspRelease: vi.fn(), fetchUspRequirements: vi.fn(),
  fetchUspGraph: vi.fn(), fetchUspMembers: vi.fn(), fetchUspMemberOptions: vi.fn(), saveUspMembers: vi.fn(),
}));

vi.mock('@/api/usp', () => ({
  ...api,
  USP_MEMBER_ROLES: ['负责人', '产品经理', '研发', '测试'],
  uspPortalUrl: (resource = 'usp') => `/t/app/kb/${resource}`,
}));
vi.mock('tdesign-mobile-react', () => ({
  Navbar: ({ title }: { title: string }) => <header>{title}</header>,
}));

function renderPage() {
  return render(<MemoryRouter><UspProduct /></MemoryRouter>);
}

describe('USP 产品页', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchUspVersions.mockResolvedValue({
      versions: [{ id: 'release-1', semver: '2.11.0', tags: ['dev'], published: false }, { id: 'release-2', semver: '2.10.0', tags: ['stable'], published: true }],
      tags: { dev: { id: 'release-1' } },
    });
    api.fetchUspRelease.mockImplementation(async (versionId: string) => ({ id: versionId, added: versionId === 'release-1' ? '真实新增内容' : '历史版本说明', fixed: '', remark: '' }));
    api.fetchUspRequirements.mockResolvedValue([{ id: 'req-1', title: '真实需求文档' }]);
    api.fetchUspGraph.mockResolvedValue({ board: 'board.json', node_w: 180, node_h: 60, domains: [{ id: 'algo', title: '算法', rel_path: 'board.json' }], nodes: [{ id: 'planning', title: '真实路径规划', x: 20, y: 20, version: 'v1.2' }], groups: [], edges: [] });
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: true });
    api.fetchUspMemberOptions.mockResolvedValue({ department_name: '智能规划研究院', items: [{ id: 'u1', name: '张工', username: 'alice' }, { id: 'u2', name: '李工', username: 'bob' }] });
    api.saveUspMembers.mockResolvedValue({ items: [{ role: '负责人', user_id: 'u1', name: '张工', username: 'alice' }], can_edit: true });
  });

  it('展示真实数据和需求链接，不显示示例工单、进度或测试数据', async () => {
    renderPage();
    expect(await screen.findByText('真实新增内容')).toBeInTheDocument();
    expect(await screen.findByText('真实路径规划')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /真实需求文档/ })).toHaveAttribute('href', '/t/app/kb/usp/requirements/req-1');
    expect(screen.getByText('USP 全部需求文档，暂未按版本关联')).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    expect(screen.queryByText(/64%|312|#901|Rose Luo|点击模块查看功能描述/)).not.toBeInTheDocument();
    expect(screen.getByText('暂无版本工单，待接入“版本”类型工单')).toBeInTheDocument();
    expect(screen.getByText('自动化测试与通知尚未接入')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /新增分支|添加 tip/ })).not.toBeInTheDocument();
  });

  it('切换版本重新读取 Release 和人员，不沿用旧内容', async () => {
    renderPage();
    await screen.findByText('真实新增内容');
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: 'release-2' } });
    expect(await screen.findByText('历史版本说明')).toBeInTheDocument();
    expect(screen.queryByText('真实新增内容')).not.toBeInTheDocument();
    expect(api.fetchUspMembers).toHaveBeenCalledWith('release-2');
  });

  it('无版本时仍展示拓扑和文档，且不能配置人员', async () => {
    api.fetchUspVersions.mockResolvedValue({ versions: [], tags: {} });
    renderPage();
    expect(await screen.findByText('暂无发布版本')).toBeInTheDocument();
    expect(await screen.findByText('真实路径规划')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /真实需求文档/ })).toBeInTheDocument();
    expect(api.fetchUspMembers).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '编辑参与人员' })).not.toBeInTheDocument();
  });

  it('只读用户不显示人员编辑按钮', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: false });
    renderPage();
    await screen.findByText('真实新增内容');
    expect(screen.queryByRole('button', { name: '编辑参与人员' })).not.toBeInTheDocument();
  });

  it('按当前版本保存研究院候选人，只传角色和用户 ID', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = await screen.findByRole('dialog', { name: '配置版本参与人员' });
    expect(within(dialog).getByText('仅可选择智能规划研究院在职人员')).toBeInTheDocument();
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: /张工/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('release-1', [{ role: '负责人', user_id: 'u1' }]));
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
    await screen.findByText('真实新增内容');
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
    api.fetchUspRelease.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    renderPage();
    await waitFor(() => expect(api.fetchUspRelease).toHaveBeenCalledWith('release-1'));
    fireEvent.change(screen.getByRole('combobox', { name: '选择版本' }), { target: { value: 'release-2' } });
    await screen.findByText('历史版本说明');
    await act(async () => { resolveOld({ id: 'release-1', added: '过期内容' }); });
    expect(screen.queryByText('过期内容')).not.toBeInTheDocument();
    expect(screen.getByText('历史版本说明')).toBeInTheDocument();
  });
});
