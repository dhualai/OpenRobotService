import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import MainLayout from '@/shared/components/MainLayout';
import TaskCategoryTabs from '@/shared/components/TaskCategoryTabs';
import LearnerStudy from '../LearnerStudy';

const mocks = vi.hoisted(() => ({ getArticle: vi.fn(), submitAnswer: vi.fn(), questionCount: vi.fn(),
  request: vi.fn(), followupCount: vi.fn(), auth: { username: 'alice-account', userId: 'alice', projectIds: [] } }));
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }));
vi.mock('@/api/client', () => ({ createRequest: () => mocks.request }));
vi.mock('@/api/ticket', () => ({ getMyFollowupsCount: () => mocks.followupCount() }));
vi.mock('@/shared/components/AdminDataAssistant', () => ({ default: () => null }));
vi.mock('@/api/learner', () => ({
  getLearnerArticle: mocks.getArticle,
  submitLearnerAnswer: mocks.submitAnswer,
  getLearningQuestionCount: mocks.questionCount,
}));
vi.mock('tdesign-mobile-react', () => ({ Loading: () => <p>加载中</p>, Toast: vi.fn() }));

const article = {
  article: {
    id: 'article1', title: '供电检查规范', category: '维护', active_version: 1,
    content: {
      title: '供电检查规范', category: '维护', tags: [], summary: '', applicability: '',
      key_points: [{ text: '检查供电' }], method: '', cautions: '', example: '', media: [],
    },
  },
  questions: [{ id: 'question1', question_type: 'single_choice' as const,
    stem: '依据文章，首先检查什么？', options: [{ key: 'A', text: '供电' }], has_answer: false }],
  answers: [],
};

describe('学习答题角标刷新', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.request.mockResolvedValue({ total: 5 });
    mocks.questionCount.mockResolvedValue({ count: 1 });
    mocks.followupCount.mockResolvedValue({ count: 0 });
    mocks.getArticle.mockResolvedValue(article);
    mocks.submitAnswer.mockResolvedValue({
      is_correct: true, correct_answer: ['A'], explanation: '先检查供电。', source_excerpt: '检查供电。',
    });
  });

  function renderStudy() {
    return render(<MemoryRouter initialEntries={['/tasks/learning/articles/article1']}>
      <Routes><Route element={<MainLayout />}>
        <Route path="/tasks/learning/articles/:articleId" element={<LearnerStudy />} />
        <Route path="/tasks/learning" element={<TaskCategoryTabs />} />
      </Route></Routes>
    </MemoryRouter>);
  }

  it.each([
    { learningCount: 2, ticketCount: 5, correct: true },
    { learningCount: 1, ticketCount: 5, correct: true },
    { learningCount: 1, ticketCount: 0, correct: false },
  ])('答题后立即减少角标，归零隐藏：$learningCount 道待答 / $ticketCount 个工单 / 答对 $correct', async ({ learningCount, ticketCount, correct }) => {
    mocks.request.mockResolvedValue({ total: ticketCount });
    mocks.questionCount.mockResolvedValue({ count: learningCount });
    mocks.submitAnswer.mockImplementation(async () => {
      mocks.questionCount.mockResolvedValue({ count: learningCount - 1 });
      return { is_correct: correct, correct_answer: ['A'], explanation: '先检查供电。', source_excerpt: '检查供电。' };
    });
    renderStudy();

    await screen.findByText('依据文章，首先检查什么？');
    await waitFor(() => expect(screen.getByTestId('nav-badge-tasks')).toHaveTextContent(String(learningCount + ticketCount)));
    fireEvent.click(screen.getByRole('button', { name: /供电/ }));
    fireEvent.click(screen.getByRole('button', { name: '提交答案' }));

    const total = learningCount + ticketCount - 1;
    await waitFor(() => {
      if (total) expect(screen.getByTestId('nav-badge-tasks')).toHaveTextContent(String(total));
      else expect(screen.queryByTestId('nav-badge-tasks')).not.toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: '完成所有题目' }));
    if (learningCount > 1) expect(await screen.findByTestId('task-category-count-learning')).toHaveTextContent('1');
    else expect(screen.queryByTestId('task-category-count-learning')).not.toBeInTheDocument();
  });

  it('提交失败不清除未完成提醒', async () => {
    mocks.submitAnswer.mockRejectedValue(new Error('提交失败'));
    renderStudy();
    await screen.findByText('依据文章，首先检查什么？');
    await waitFor(() => expect(screen.getByTestId('nav-badge-tasks')).toHaveTextContent('6'));
    fireEvent.click(screen.getByRole('button', { name: /供电/ }));
    fireEvent.click(screen.getByRole('button', { name: '提交答案' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '提交答案' })).toBeEnabled());
    expect(screen.getByTestId('nav-badge-tasks')).toHaveTextContent('6');
  });
});
