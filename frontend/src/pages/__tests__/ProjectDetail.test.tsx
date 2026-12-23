import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';

const { mockCreateRequest, mockFetchInfoTree } = vi.hoisted(() => ({
  mockCreateRequest: vi.fn(),
  mockFetchInfoTree: vi.fn(() => new Promise<import('@/api/infoNodes').ApiInfoNode[]>(() => {})),
}));
const mockToast = vi.fn();

// 网络边界：只换掉 client 的「请求工厂」，其余导出（真 ApiError 等）原样透传 ——
// 组件/子组件多 import 一个名字时就不会报 "No export is defined on the mock"
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  createRequest: () => mockCreateRequest,
}));

// AI 子请求挂载即打，保持挂起避免测试期触网
vi.mock('@/api/ai', () => ({ aiGet: () => new Promise(() => {}) }));

// 项目信息管理卡 / 项目动态卡挂载后会异步拉取：这里保持挂起（不 resolve），
// 既不触发 act 警告，也不占用下面 mockCreateRequest 的请求桩与调用次数断言
vi.mock('@/api/infoNodes', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/infoNodes')>()),
  fetchInfoTree: mockFetchInfoTree,
  fetchInfoNodeMarksApi: () => new Promise(() => {}),
  fetchProjectActivityApi: () => new Promise(() => {}),
  fetchInfoNodeChangeSummaryApi: () => new Promise(() => {}),
}));

// 项目工单卡同样挂载即拉取：保持挂起，避免占用下方 mockCreateRequest 的请求桩
vi.mock('@/api/projectTickets', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/projectTickets')>()),
  fetchProjectTicketsOverviewApi: () => new Promise(() => {}),
}));

vi.mock('tdesign-mobile-react', () => {
  interface FieldProps {
    value?: string;
    onChange?: (v: string) => void;
    onBlur?: () => void;
    placeholder?: string;
    autofocus?: boolean;
  }
  const Navbar = ({ title, right }: { title?: ReactNode; right?: ReactNode }) => (
    <div data-testid="navbar">
      <span>{title}</span>
      <div>{right}</div>
    </div>
  );
  const Loading = () => <div data-testid="loading" />;
  const Popup = ({ children, visible }: { children?: ReactNode; visible?: boolean }) =>
    visible ? <div data-testid="popup">{children}</div> : null;
  const Upload = () => <div data-testid="upload" />;
  const Checkbox = () => <div data-testid="checkbox" />;
  const Input = (props: FieldProps) => (
    <input
      value={props.value ?? ''}
      onChange={(e) => props.onChange?.(e.target.value)}
      onBlur={props.onBlur}
      placeholder={props.placeholder}
      autoFocus={props.autofocus}
    />
  );
  const Textarea = (props: FieldProps) => (
    <textarea
      value={props.value ?? ''}
      onChange={(e) => props.onChange?.(e.target.value)}
      onBlur={props.onBlur}
      placeholder={props.placeholder}
    />
  );
  // 一键回到顶部按钮：无交互逻辑可测，渲染占位即可
  const BackTop = () => <div data-testid="backtop" />;
  return {
    Navbar,
    Loading,
    Toast: (opts: { message?: string; theme?: string }) => {
      mockToast(opts);
      return null;
    },
    Popup,
    Upload,
    Checkbox,
    Input,
    Textarea,
    BackTop,
  };
});

import ProjectDetail from '../admin/ProjectDetail';
import { ApiError } from '@/api/client';
import { useAuthStore } from '@/stores/auth';
import type { ApiInfoNode } from '@/api/infoNodes';

const infoNode = (partial: Partial<ApiInfoNode> & { id: string }): ApiInfoNode => ({
  project_id: null, parent_id: null, title: '节点', content_type: 'text',
  value: null, sort_order: 0, created_at: '', updated_at: '', ...partial,
});

/** 真路由进页面：id 来自地址（新建走 'new'），不替身 useParams —— 换路由参数来源时用例跟着真实行为走 */
const renderView = (id = 'new') =>
  render(
    <MemoryRouter initialEntries={[`/admin/project-detail/${id}`]}>
      <Routes>
        <Route path="/admin/project-detail/:id" element={<ProjectDetail />} />
      </Routes>
    </MemoryRouter>
  );

describe('ProjectDetail（USP 项目新建）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // 子卡（项目信息管理 / 项目工单）读真 auth store：admin 权限码直通
    useAuthStore.setState({ username: 'admin', permissions: ['admin'] });
  });

  it('新建模式展示必填标记（项目名称/项目编号/项目状态）', () => {
    renderView();
    expect(screen.getAllByText('*')).toHaveLength(3);
  });

  it('未填必填字段点「创建」→ 提示先填写项目名称，且不发请求', () => {
    renderView();
    fireEvent.click(screen.getByText('创建'));
    expect(mockToast).toHaveBeenCalledWith({ message: '请填写项目名称', theme: 'warning' });
    expect(mockCreateRequest).not.toHaveBeenCalled();
  });

  it('项目编号重复（后端 409）→ 提示用户项目已存在请重新输入', async () => {
    mockCreateRequest.mockRejectedValueOnce(
      new ApiError('项目编号「CODE-1」已存在，请重新输入', 409)
    );
    renderView();

    // 填写项目名称
    fireEvent.click(screen.getByText('未命名项目'));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '项目A' } });
    fireEvent.blur(screen.getByRole('textbox'));

    // 填写项目编号（项目概况卡「项目编号」行：点值进入编辑，标签自身不可点）
    const codeRow = screen.getAllByTestId('meta-row').find((row) => row.textContent?.startsWith('项目编号'));
    expect(codeRow).toBeTruthy();
    fireEvent.click(within(codeRow as HTMLElement).getByText('未填写'));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'CODE-1' } });
    fireEvent.blur(screen.getByRole('textbox'));

    fireEvent.click(screen.getByText('创建'));
    // 409 由 createRequest 的 rejected promise 触发，catch 在微任务里跑，需等待
    await waitFor(() => {
      expect(mockToast).toHaveBeenCalledWith({ message: '项目编号「CODE-1」已存在，请重新输入', theme: 'warning' });
    });
  });
});

describe('ProjectDetail（卡片裁剪）', () => {
  const baseProject = {
    id: 'p1',
    project_code: 'P-001',
    name: '测试项目A',
    status: '正在实施',
    category_basis: '重要紧急',
    issues: 0,
    risks: 0,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({ username: 'admin', permissions: ['admin'] });
    mockCreateRequest.mockReset();
    mockCreateRequest.mockResolvedValue({ ...baseProject });
    mockFetchInfoTree.mockReset();
    mockFetchInfoTree.mockImplementation(() => new Promise(() => {}));
  });

  it('从研究院成员下拉选择项目对接人，按用户 ID 保存', async () => {
    mockCreateRequest.mockResolvedValueOnce({ ...baseProject, contact_person: '历史对接人' });
    mockCreateRequest.mockResolvedValueOnce({ items: [{ id: 'user-2', username: 'lisi', name: '李四' }] });
    mockCreateRequest.mockResolvedValueOnce({ ...baseProject, contact_person_id: 'user-2', contact_person: '李四' });
    renderView('p1');

    const edit = await screen.findByRole('button', { name: '编辑项目对接人' });
    expect(edit).toHaveTextContent('历史对接人');
    fireEvent.click(edit);
    const select = screen.getByRole('combobox', { name: '项目对接人' });
    await within(select).findByRole('option', { name: /李四/ });
    expect(mockCreateRequest).toHaveBeenCalledWith('/usp/member-options', { skipCache: true });
    fireEvent.change(select, { target: { value: 'user-2' } });

    await waitFor(() => expect(mockCreateRequest).toHaveBeenCalledWith('/projects/p1', {
      method: 'PUT', body: JSON.stringify({ manual_contact_person_id: 'user-2' }),
    }));
    expect(await screen.findByRole('button', { name: '编辑项目对接人' })).toHaveTextContent('李四');
  });

  it.each([
    ['12', 'v3.2.1', '12', 'v3.2.1'],
    ['0', 'v0.0.0', '0', 'v0.0.0'],
    [null, '', '未填写', '未填写'],
  ])('概况从信息树读取车总数 %s 和调度版本 %s，且只读展示', async (count, version, expectedCount, expectedVersion) => {
    mockFetchInfoTree.mockResolvedValueOnce([
      infoNode({ id: 'hardware', title: '硬件', children: [
        infoNode({ id: 'vehicle', title: '车型信息', children: [
          infoNode({ id: 'count', title: '总车数', node_key: 'hardware.vehicle.total_count', value: count }),
        ] }),
      ] }),
      infoNode({ id: 'dispatch', title: '调度软件', children: [
        infoNode({ id: 'version', title: '版本', children: [
          infoNode({ id: 'number', title: '版本号', node_key: 'dispatch_software.version.number', value: version }),
        ] }),
      ] }),
    ]);
    renderView('p1');
    const overview = (await screen.findByText('项目概况')).closest('section')!;
    await waitFor(() => expect(mockFetchInfoTree).toHaveBeenCalledWith('p1'));
    for (const [label, expected] of [['AGV 数量', expectedCount], ['USP 版本', expectedVersion]]) {
      const cell = within(overview).getByText(label!).closest('.mac-ov-cell') as HTMLElement;
      expect(within(cell).getByText(expected!)).toBeTruthy();
      expect(within(cell).queryByRole('button')).toBeNull();
      expect(within(cell).queryByText('待接入')).toBeNull();
    }
    expect(mockFetchInfoTree).toHaveBeenCalledTimes(1);
  });

  it('信息节点缺失时不回退到项目表旧值或其他同名节点', async () => {
    mockCreateRequest.mockResolvedValueOnce({ ...baseProject, total_vehicle_count: 99, deployment_version: 'old' });
    mockFetchInfoTree.mockResolvedValueOnce([
      infoNode({ id: 'other-count', title: '总车数', node_key: 'custom.count', value: '88' }),
      infoNode({ id: 'other-version', title: '版本号', node_key: 'custom.version', value: 'other' }),
    ]);
    renderView('p1');
    const overview = (await screen.findByText('项目概况')).closest('section')!;
    for (const label of ['AGV 数量', 'USP 版本']) {
      const cell = within(overview).getByText(label).closest('.mac-ov-cell') as HTMLElement;
      expect(within(cell).getByText('未填写')).toBeTruthy();
      expect(within(cell).queryByRole('button')).toBeNull();
    }
    expect(within(overview).queryByText('99')).toBeNull();
    expect(within(overview).queryByText('old')).toBeNull();
  });

  it('信息树加载失败后重试，概况使用重试成功的数据', async () => {
    mockFetchInfoTree.mockRejectedValueOnce(new Error('network'));
    renderView('p1');
    const retry = await screen.findByRole('button', { name: '重新加载' });
    mockFetchInfoTree.mockResolvedValueOnce([
      infoNode({ id: 'count', node_key: 'hardware.vehicle.total_count', value: '24' }),
      infoNode({ id: 'version', node_key: 'dispatch_software.version.number', value: 'v4.0' }),
    ]);
    fireEvent.click(retry);
    const overview = screen.getByText('项目概况').closest('section')!;
    expect(await within(overview).findByText('24')).toBeTruthy();
    expect(within(overview).getByText('v4.0')).toBeTruthy();
  });

  it('只保留项目概况 / 项目信息管理 / 项目工单 / 项目动态四张卡，其余卡片不再渲染', async () => {
    renderView('p1');
    expect(await screen.findByText('项目概况')).toBeTruthy();
    expect(screen.getByText('项目信息管理')).toBeTruthy();
    expect(screen.getByText('项目工单')).toBeTruthy();
    expect(screen.getByText('项目动态')).toBeTruthy();
    expect(screen.getByText('关注节点变动')).toBeTruthy();

    ['项目基础画像', '项目生命周期', '风险管理', '责任体系'].forEach((title) => {
      expect(screen.queryByText(title)).toBeNull();
    });
    // 项目阶段编辑入口随「项目生命周期」卡挪进概况（由它决定进度），仍在
    expect(screen.getByText('项目阶段')).toBeTruthy();
  });

  it('新建模式不渲染「项目工单」与「项目动态」（项目尚未落库）', () => {
    renderView('new');
    expect(screen.getByText('项目概况')).toBeTruthy();
    expect(screen.queryByText('项目工单')).toBeNull();
    expect(screen.queryByText('项目动态')).toBeNull();
  });
});

describe('ProjectDetail（AI 项目摘要）', () => {
  // 非新建模式的最小项目：只要渲染路径不崩即可，字段多走可选链/兜底
  const baseProject = {
    id: 'p1',
    project_code: 'P-001',
    name: '测试项目A',
    status: '正在实施',
    category_basis: '重要紧急',
    issues: 0,
    risks: 0,
  };
  const genCall = ['/projects/p1/ai-summary', { method: 'POST', timeout: 180000 }];

  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({ username: 'admin', permissions: ['admin'] });
  });

  it('已有摘要：渲染 ext_info 里的 AI 摘要（纯文本旧数据也兼容），点「重新生成」用新摘要刷新', async () => {
    mockCreateRequest
      .mockResolvedValueOnce({ ...baseProject, ext_info: { overview: { ai_summary: '旧的摘要内容' } } })
      .mockResolvedValueOnce({ summary: '全新的摘要内容', ext_info: { overview: { ai_summary: '全新的摘要内容' } } });

    renderView('p1');
    // 首次 GET 项目详情（含 include_risks 查询串），摘要来自 ext_info.overview.ai_summary
    expect(await screen.findByText('旧的摘要内容')).toBeTruthy();
    expect(mockCreateRequest).toHaveBeenCalledWith('/projects/p1?include_risks=true');

    fireEvent.click(screen.getByText('重新生成'));
    expect(await screen.findByText('全新的摘要内容')).toBeTruthy();
    expect(mockCreateRequest).toHaveBeenLastCalledWith(...genCall);
    expect(mockToast).toHaveBeenCalledWith({ message: '摘要已生成并保存', theme: 'success' });
  });

  it('Markdown 摘要渲染为标题 / 列表 / 加粗结构', async () => {
    const md = '## 项目概况\n\n- **项目类型**：试点项目\n- 车数：6 台';
    mockCreateRequest.mockResolvedValueOnce({
      ...baseProject,
      ext_info: { overview: { ai_summary: md } },
    });

    renderView('p1');
    // 页面上「项目概况」标题、类型标签等文案在其他区块也有，断言一律限定在摘要卡内
    const mdBox = await screen.findByTestId('ai-summary-md');
    expect(within(mdBox).getByRole('heading', { name: '项目概况' })).toBeTruthy();
    expect(within(mdBox).getByText('项目类型')).toBeTruthy(); // **加粗**字段名
    expect(within(mdBox).getByText('车数：6 台')).toBeTruthy();
    expect(within(mdBox).getAllByRole('listitem')).toHaveLength(2);
  });

  it('无摘要：按钮为「点击生成」，生成中禁用并显示加载文案，完成后展示摘要', async () => {
    // 用受控 Promise 卡住生成请求，观察按钮的「生成中...」禁用态
    let resolvePost: (value: unknown) => void = () => {};
    mockCreateRequest
      .mockResolvedValueOnce({ ...baseProject, ext_info: null })
      .mockImplementationOnce(() => new Promise((resolve) => { resolvePost = resolve; }));

    renderView('p1');
    const generateBtn = await screen.findByRole('button', { name: '点击生成' });
    expect(screen.getByTestId('ai-summary-body').textContent).toBe('暂无数据');

    fireEvent.click(generateBtn);
    const pendingBtn = screen.getByRole('button', { name: '生成中...' }) as HTMLButtonElement;
    expect(pendingBtn.disabled).toBe(true);
    expect(mockCreateRequest).toHaveBeenLastCalledWith(...genCall);

    await act(async () => {
      resolvePost({ summary: '第一次生成的摘要', ext_info: { overview: { ai_summary: '第一次生成的摘要' } } });
    });
    expect(screen.getByText('第一次生成的摘要')).toBeTruthy();
    // 生成完成后按钮变为「重新生成」
    expect(screen.getByRole('button', { name: '重新生成' })).toBeTruthy();
    expect(mockToast).toHaveBeenCalledWith({ message: '摘要已生成并保存', theme: 'success' });
  });
});
