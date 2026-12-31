import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { clearCache, clearToken, setToken } from '@/api/client';
import { useAuthStore } from '@/stores/auth';
import TaskDetailPage from '../TaskDetailPage';

const steps = [
  { id: 1, step_name: '方案确认', sequence: 1 },
  { id: 2, step_name: '开发处理', sequence: 2 },
  { id: 3, step_name: '测试验收', sequence: 3 },
];

const baseTicket = {
  id: '1300',
  title: 'USP 快速单详情回归',
  description: '保留完整的工单描述',
  status: 'in_progress',
  priority: 'medium',
  project_name: 'USP产品',
  created_by: 'reporter',
  created_by_name: '提单同学',
  assigned_to: 'developer',
  assigned_to_name: '开发同学',
  created_at: '2026-12-09T01:00:00Z',
  curr_step_id: 2 as number | null,
  curr_step_name: '开发处理',
  curr_step_agreed: true,
  participants: [],
  comments: [],
};

function EditorLocation() {
  const location = useLocation();
  return <span>{location.pathname + location.search}</span>;
}

function renderDetail(ticketType: string, metadata: Record<string, unknown>, overrides: Partial<typeof baseTicket> = {}) {
  const ticket = { ...baseTicket, ...overrides, ticket_type: ticketType, metadata_info: metadata };
  const unexpectedRequests: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, 'http://localhost');
    const endpoint = url.pathname.replace('/api/tasks/1300', '');
    let data: unknown;
    switch (endpoint) {
      case '':
        data = ticket;
        break;
      case '/steps':
        data = { code: 0, data: { steps } };
        break;
      case '/proxy-relations':
      case '/project-members':
      case '/operation-logs':
      case '/relations':
      case '/comments':
      case '/view-end':
      case '/api/tasks/assignable-users':
        data = [];
        break;
      case '/relations/tree':
        data = { root_id: 1300, current_id: 1300, nodes: [], edges: [] };
        break;
      case '/spec-doc':
        data = { exists: false, task_id: 1300, content: '', source_files: [], revision: 0 };
        break;
      case '/api/admin/usp/versions/2.11.0/release/generation-status':
        if (url.searchParams.get('task_id') !== '1300') throw new Error('工单不匹配');
        data = { status: 'completed' };
        break;
      case '/api/admin/usp/versions':
        data = { items: [], current_version_id: null, can_edit: false };
        break;
      case '/api/admin/usp/member-options':
        data = { items: [{ id: 'developer', username: 'developer', name: '开发同学' }] };
        break;
      case '/draft':
        data = { code: 0 };
        break;
      case '/status':
        ticket.status = 'in_progress';
        data = ticket;
        break;
      case '/submit-draft':
        ticket.status = 'new';
        data = { code: 0 };
        break;
      default:
        unexpectedRequests.push(url.pathname);
        throw new Error(`Unexpected request: ${url.pathname}`);
    }
    return new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));

  render(
    <MemoryRouter initialEntries={['/tasks/1300']}>
      <Routes>
        <Route path="/tasks/:id" element={<TaskDetailPage />} />
        <Route path="/admin/usp" element={<EditorLocation />} />
      </Routes>
    </MemoryRouter>,
  );
  return unexpectedRequests;
}

beforeEach(() => {
  clearCache();
  setToken('test-token');
  useAuthStore.setState({ username: 'viewer', userId: 'viewer', name: '查看同学', isAdmin: false, permissions: [], roles: null, token: null });
  vi.stubGlobal('WebSocket', class {
    static OPEN = 1;
    readyState = 0;
    close() {}
    send() {}
  });
});

afterEach(() => {
  clearToken();
  vi.unstubAllGlobals();
});

it('USP 发布末阶段进入审核，旧 ORS 单保留普通完成入口', async () => {
  useAuthStore.setState({ username: 'developer', userId: 'developer' });
  renderDetail('release', { release_version: 'v2.11.0' }, { curr_step_id: 3, curr_step_name: '发布' });
  const enter = await screen.findByText('完成并发布 Release');
  expect(screen.queryByText('完成工单')).not.toBeInTheDocument();
  fireEvent.click(enter);
  expect(await screen.findByText('/admin/usp?version=2.11.0&editRelease=1')).toBeInTheDocument();
});

it('同号 ORS 版本单可以照常完成', async () => {
  useAuthStore.setState({ username: 'developer', userId: 'developer' });
  renderDetail('release', { release_version: '2.11.0', trigger: 'ors_manual' }, { curr_step_id: 3, curr_step_name: '发布' });
  expect(await screen.findByText('完成工单')).toBeInTheDocument();
  expect(screen.queryByText('完成并发布 Release')).not.toBeInTheDocument();
});

describe('USP 快速单复用原有工单详情', () => {
  describe.each([
    { versionState: '已选版本', versionMeta: { usp_version: { id: 'usp_v2111', semver: 'v2.11.1' } } },
    { versionState: '版本待定', versionMeta: { usp_version_pending: true } },
  ])('$versionState', ({ versionMeta }) => {
    it.each(['feature', 'bug', 'requirement', 'fix'])('%s 使用对应类型的完整详情', async (ticketType) => {
      const unexpectedRequests = renderDetail(ticketType, {
        quick_intake: true,
        ...versionMeta,
        steps_to_reproduce: '点击外设事件编辑',
        expected_result: '正常打开编辑页面',
        actual_result: '页面卡住',
      });

      expect(await screen.findByRole('heading', { name: baseTicket.title, level: 2 })).toBeInTheDocument();
      expect(screen.getByText('当前阶段截止时间', { selector: 'span' })).toBeInTheDocument();
      if (ticketType === 'feature' || ticketType === 'bug') {
        expect(screen.getByText('工单阶段性处理')).toBeInTheDocument();
        expect(screen.getByText('当前协商预期时间')).toBeInTheDocument();
      } else {
        expect(screen.getByText(ticketType === 'requirement' ? '需求进度' : '修复进度')).toBeInTheDocument();
        expect(await screen.findByText('测试验收')).toBeInTheDocument();
        expect(screen.queryByText('当前协商预期时间')).not.toBeInTheDocument();
        if (ticketType === 'requirement') {
          expect(screen.getByText('期望交付日期')).toBeInTheDocument();
        }
      }
      if (ticketType === 'bug' || ticketType === 'fix') {
        expect(screen.getByText('点击外设事件编辑')).toBeInTheDocument();
        expect(screen.getByText('正常打开编辑页面')).toBeInTheDocument();
        expect(screen.getByText('页面卡住')).toBeInTheDocument();
      }
      expect(unexpectedRequests).toEqual([]);
    });
  });

  it.each([
    { project: 'ORS服务号', metadata: { trigger: 'ors_manual', ors_version: { semver: '1.1.0' } }, tone: 'release' },
    { project: 'USP产品', metadata: { trigger: 'usp_weekly', usp_version: { id: 'usp_v2111', semver: 'v2.11.1' } }, tone: undefined },
  ])('$project 版本单保留共同进度布局并应用自己的主题', async ({ project, metadata, tone }) => {
    renderDetail('release', metadata, { project_name: project });

    const progress = await screen.findByText('版本进度');
    const page = progress.closest('.task-detail-page');
    if (tone) expect(page).toHaveAttribute('data-product-tone', tone);
    else expect(page).not.toHaveAttribute('data-product-tone');
    expect(await screen.findByText('测试验收')).toBeInTheDocument();
  });

  it('知识补充工单仍优先使用专属详情', async () => {
    renderDetail('feature', { ticket_kind: 'kb_supplement', quick_intake: true, usp_version_pending: true });

    expect(await screen.findByText('这张工单没有关联知识点（metadata 缺失）')).toBeInTheDocument();
    expect(screen.queryByText('工单阶段性处理')).not.toBeInTheDocument();
  });

  it.each(['feature', 'bug', 'requirement', 'fix'])('%s 的已有草稿可从完整详情继续填写并保存', async (ticketType) => {
    useAuthStore.setState({ username: 'reporter', userId: 'reporter' });
    const unexpectedRequests = renderDetail(ticketType, {
      quick_intake: true,
      usp_version_pending: true,
      steps_to_reproduce: '点击外设事件编辑',
      expected_result: '正常打开编辑页面',
      actual_result: '页面卡住',
    }, { status: 'draft', curr_step_id: null });

    fireEvent.click(await screen.findByRole('button', { name: '继续填写并提交' }));
    const isFeature = ticketType === 'feature' || ticketType === 'requirement';
    if (isFeature) {
      expect(screen.getByText('需求具体描述')).toBeInTheDocument();
    } else {
      expect(screen.getByPlaceholderText('期望看到的结果')).toHaveValue('正常打开编辑页面');
    }
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }));

    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/tasks/1300/draft', expect.objectContaining({ method: 'PUT' })));
    const savedRequest = vi.mocked(fetch).mock.calls.find(([url]) => url === '/api/tasks/1300/draft');
    expect(JSON.parse(String(savedRequest?.[1]?.body))).toMatchObject({ type: ticketType, usp_version_pending: true });
    expect(unexpectedRequests).toEqual([]);
  });

  it('已有缺陷草稿先保存再正式提交，成功后刷新完整详情', async () => {
    useAuthStore.setState({ username: 'reporter', userId: 'reporter' });
    renderDetail('fix', {
      quick_intake: true,
      usp_version_pending: true,
      steps_to_reproduce: '点击外设事件编辑',
      expected_result: '正常打开编辑页面',
      actual_result: '页面卡住',
    }, { status: 'draft', curr_step_id: null });

    fireEvent.click(await screen.findByRole('button', { name: '继续填写并提交' }));
    fireEvent.click(screen.getByRole('button', { name: '提交工单' }));

    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/tasks/1300/submit-draft', expect.objectContaining({ method: 'POST' })));
    const endpoints = vi.mocked(fetch).mock.calls.map(([url]) => url);
    expect(endpoints.indexOf('/api/tasks/1300/draft')).toBeLessThan(endpoints.indexOf('/api/tasks/1300/submit-draft'));
    await waitFor(() => expect(screen.queryByRole('button', { name: '继续填写并提交' })).not.toBeInTheDocument());
    expect(screen.getByText('修复进度')).toBeInTheDocument();
  });

  it('其他用户没有快速单草稿续填入口', async () => {
    renderDetail('requirement', { quick_intake: true, usp_version_pending: true }, { status: 'draft', curr_step_id: null });

    expect(await screen.findByRole('heading', { name: baseTicket.title, level: 2 })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '继续填写并提交' })).not.toBeInTheDocument();
  });

  it('普通草稿不使用快速单确认入口', async () => {
    useAuthStore.setState({ username: 'reporter', userId: 'reporter' });
    renderDetail('feature', {}, { status: 'draft', curr_step_id: null });

    expect(await screen.findByRole('heading', { name: baseTicket.title, level: 2 })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '继续填写并提交' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '编辑草稿' })).toBeInTheDocument();
  });
});


describe('工单解决方式展示', () => {
  it.each([
    ['done', false],
    ['confirmed', true],
    [undefined, true],
  ] as const)('生成状态 %s 的解决方式可见性', async (state, visible) => {
    renderDetail('bug', { resolution_gen_state: state, resolution_summary: '回归测试解决方式' }, { status: 'resolved' });
    await screen.findByRole('heading', { name: baseTicket.title, level: 2 });
    expect(Boolean(screen.queryByText('回归测试解决方式'))).toBe(visible);
  });
});

it.each(['bug', 'fix'])('%s 普通编辑只提交当前表单的扩展字段', async (kind) => {
  renderDetail(kind, {
    dispatch_version: 'old', ai_summary: 'obsolete', resolution_summary: 'old solution',
    review_feedbacks: { reporter: 5 }, severity: '一般', steps_to_reproduce: '复现步骤',
  }, { assigned_to: 'viewer' });
  fireEvent.click(await screen.findByText('修改工单', { selector: '.t-button__content' }));
  fireEvent.click(await screen.findByText('保存', { selector: '.ticket-edit-form .t-button__content' }));
  await waitFor(() => {
    const put = vi.mocked(fetch).mock.calls.find(([, options]) => options?.method === 'PUT');
    expect(put).toBeDefined();
    expect(JSON.parse(String(put![1]?.body)).metadata_info).toEqual({
      steps_to_reproduce: '复现步骤', severity: '一般',
      frequency: '', expected_result: '', actual_result: '',
    });
  });
});


it('启动时跳过选择处理人会显式请求自动派单', async () => {
  useAuthStore.setState({ permissions: ['backend:tasks:operate'] });
  renderDetail('bug', {}, {
    status: 'new', created_by: 'viewer', assigned_to: '', curr_step_id: null, curr_step_name: '',
  });
  fireEvent.click((await screen.findAllByText('启动工单'))[0]);
  fireEvent.click(await screen.findByText('跳过，自动派单'));
  await waitFor(() => {
    const patch = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith('/1300/status') && init?.method === 'PATCH');
    expect(JSON.parse(String(patch?.[1]?.body))).toEqual({ status: 'in_progress', auto_dispatch: true });
  });
});
