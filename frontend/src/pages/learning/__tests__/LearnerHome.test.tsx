import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getLearnerProgress, listLearnerArticles, listLearningLeaderboard } from '@/api/learner';
import { TaskCountsContext } from '@/shared/components/TaskCountsContext';
import { useAuthStore } from '@/stores/auth';
import LearnerHome from '../LearnerHome';
import LearnerLeaderboard from '../LearnerLeaderboard';

vi.mock('@/api/learner', () => ({
  listLearnerArticles: vi.fn().mockResolvedValue({ items: [{ id: 'article1', title: '供电检查规范', category: '维护',
    active_version: 2, total_count: 3, answered_count: 1, correct_count: 1, completed: false }], total: 1 }),
  getLearnerProgress: vi.fn().mockResolvedValue({ total_articles: 1, completed_articles: 0,
    total_questions: 3, answered_questions: 1, correct_questions: 1 }),
  listLearningLeaderboard: vi.fn(),
}));
vi.mock('tdesign-mobile-react', () => ({ Navbar: () => <header>学习中心</header>, Loading: () => <p>加载中</p>, Toast: vi.fn() }));

describe('学习任务内容范围', () => {
  it('排行榜入口在错题本前，点击后按服务端名次展示完成时间并可翻页', async () => {
    vi.mocked(listLearningLeaderboard).mockResolvedValueOnce({ items: [
      { rank: 1, name: '小陈', completed_at: '2026-12-29T06:05:00Z' },
      { rank: 2, name: '小王', completed_at: '2026-12-29T06:10:00Z' },
    ], has_next: true }).mockResolvedValueOnce({ items: [
      { rank: 51, name: '小李', completed_at: '2026-12-29T08:00:00Z' },
    ], has_next: false });
    render(<MemoryRouter initialEntries={['/tasks/learning']}>
      <Routes>
        <Route path="/tasks/learning" element={<LearnerHome />} />
        <Route path="/tasks/learning/leaderboard" element={<LearnerLeaderboard />} />
      </Routes>
    </MemoryRouter>);
    const leaderboard = await screen.findByRole('link', { name: /排行榜/ });
    const wrongbook = screen.getByRole('link', { name: /错题本/ });
    expect(leaderboard.compareDocumentPosition(wrongbook) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(leaderboard);
    expect(await screen.findByRole('heading', { name: '学习排行榜' })).toBeInTheDocument();
    const first = await screen.findByRole('row', { name: /^1 小陈/ });
    const second = screen.getByRole('row', { name: /^2 小王/ });
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(first).getByText(/2026/)).toHaveAttribute('dateTime', '2026-12-29T06:05:00Z');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    expect(await screen.findByRole('row', { name: /^51 小李/ })).toBeInTheDocument();
    expect(listLearningLeaderboard).toHaveBeenLastCalledWith(2);
  });

  it('仅展示知识点答题内容，不再展示审核工单或我提交的审核', async () => {
    render(<MemoryRouter><LearnerHome /></MemoryRouter>);
    expect(await screen.findByText('供电检查规范')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '工单任务' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '学习任务' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '题目审核工单' })).not.toBeInTheDocument();
    expect(screen.queryByText(/我提交的审核/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '刷新审核工单' })).not.toBeInTheDocument();
    // 内部文章版本号不展示给学员（避免误以为是课程版本/关卡）
    expect(screen.queryByText('v2')).not.toBeInTheDocument();
  });
});

describe('AGV 阳光保卫战入口仅管理员可见', () => {
  afterEach(() => {
    useAuthStore.setState({ isAdmin: false });
  });

  it('非管理员不展示游戏入口', async () => {
    render(<MemoryRouter><LearnerHome /></MemoryRouter>);
    await screen.findByText('供电检查规范');
    expect(screen.queryByRole('link', { name: /AGV 阳光保卫战/ })).not.toBeInTheDocument();
  });

  it('管理员展示游戏入口', async () => {
    useAuthStore.setState({ isAdmin: true });
    render(<MemoryRouter><LearnerHome /></MemoryRouter>);
    expect(await screen.findByRole('link', { name: /AGV 阳光保卫战/ })).toBeInTheDocument();
  });
});

describe('学习中心同类课程折叠', () => {
  it('按分类分组展示，点击分类标题可折叠和展开课程', async () => {
    vi.mocked(listLearnerArticles).mockResolvedValueOnce({ items: [
      { id: 'a1', title: '车辆空闲自动回休息点的关闭', category: '充电与休息', summary: '空闲回休息点配置',
        active_version: 1, updated_at: '2026-12-24T05:54:09', total_count: 2, answered_count: 0, correct_count: 0, completed: false },
      { id: 'a2', title: '车辆与充电桩不在同一楼层时闲时充电不触发', category: '充电与休息', summary: '跨楼层充电排查',
        active_version: 1, updated_at: '2026-12-23T02:32:27', total_count: 3, answered_count: 1, correct_count: 1, completed: false },
      { id: 'b1', title: '取放货任务中AGV故障处理', category: '取放货作业', summary: '故障处理',
        active_version: 3, updated_at: '2026-12-10T08:14:20', total_count: 2, answered_count: 2, correct_count: 2, completed: true },
    ], total: 3 });
    render(<MemoryRouter><LearnerHome /></MemoryRouter>);

    expect(await screen.findByText('车辆空闲自动回休息点的关闭')).toBeInTheDocument();
    const restHeader = screen.getByRole('button', { name: /充电与休息/ });
    expect(restHeader).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: /取放货作业/ })).toBeInTheDocument();
    expect(screen.getByText('已完成 0/2')).toBeInTheDocument();
    expect(screen.getByText('已完成 1/1')).toBeInTheDocument();

    fireEvent.click(restHeader);
    expect(restHeader).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('车辆空闲自动回休息点的关闭')).not.toBeInTheDocument();
    expect(screen.getByText('取放货任务中AGV故障处理')).toBeInTheDocument();

    fireEvent.click(restHeader);
    expect(await screen.findByText('车辆空闲自动回休息点的关闭')).toBeInTheDocument();
  });
});

describe('学习中心答题统计', () => {
  it.each([15, 0, null])('在累计答对后显示与学习任务角标同源的未答数 %s', async (learningCount) => {
    vi.mocked(getLearnerProgress).mockResolvedValueOnce({ total_articles: 7, completed_articles: 2,
      total_questions: 24, answered_questions: 9, correct_questions: 6 });
    render(<MemoryRouter initialEntries={['/tasks/learning']}>
      <TaskCountsContext.Provider value={{ ticketCount: 10, learningCount, refresh: vi.fn() }}>
        <LearnerHome />
      </TaskCountsContext.Provider>
    </MemoryRouter>);

    const tally = learningCount == null ? '累计答对 6 题' : `累计答对 6 题 · 还有 ${learningCount} 题未答`;
    expect(await screen.findByText(tally)).toBeInTheDocument();
    if (learningCount === 15) {
      expect(screen.getByTestId('task-category-count-learning')).toHaveTextContent('15');
    } else {
      expect(screen.queryByTestId('task-category-count-learning')).not.toBeInTheDocument();
    }
  });
});
