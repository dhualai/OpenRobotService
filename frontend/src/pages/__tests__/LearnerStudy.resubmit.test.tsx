import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { getLearnerArticle, submitLearnerAnswer } from '@/api/learner';
import LearnerStudy from '../learning/LearnerStudy';

vi.mock('@/api/learner', () => ({
  getLearnerArticle: vi.fn(),
  submitLearnerAnswer: vi.fn(),
}));

vi.mock('tdesign-mobile-react', () => ({
  Loading: () => null,
  Toast: vi.fn(),
}));

it('allows another selection and submission on an already answered question', async () => {
  vi.mocked(getLearnerArticle).mockResolvedValue({
    article: {
      id: 'course-1',
      title: '测试课程',
      category: '测试',
      active_version: 1,
      content: {
        title: '测试课程', category: '测试', tags: [], summary: '', applicability: '',
        key_points: [], method: '', cautions: '', example: '',
      },
    },
    questions: [{
      id: 'q-1',
      question_type: 'single_choice',
      stem: '选择正确答案',
      options: [{ key: 'A', text: '选项甲' }, { key: 'B', text: '选项乙' }],
      has_answer: true,
    }],
    answers: [{ question_id: 'q-1', answers: ['A'], is_correct: false, created_at: '' }],
  });
  vi.mocked(submitLearnerAnswer).mockResolvedValueOnce({
    is_correct: true, correct_answer: ['B'], explanation: '正确解析', source_excerpt: '',
  }).mockResolvedValueOnce({
    is_correct: false, correct_answer: ['B'], explanation: '错误解析', source_excerpt: '',
  });
  const user = userEvent.setup();

  render(
    <MemoryRouter initialEntries={['/tasks/learning/course-1']}>
      <Routes>
        <Route path="/tasks/learning/:articleId" element={<LearnerStudy />} />
      </Routes>
    </MemoryRouter>,
  );

  const submit = await screen.findByRole('button', { name: '重新提交' });
  expect(submit).toBeDisabled();
  await user.click(screen.getByRole('button', { name: /选项乙/ }));
  expect(submit).toBeEnabled();
  await user.click(submit);
  expect(submitLearnerAnswer).toHaveBeenNthCalledWith(1, 'course-1', 'q-1', ['B']);
  expect(await screen.findByText('正确解析')).toBeInTheDocument();

  await user.click(screen.getByRole('button', { name: /选项甲/ }));
  expect(screen.queryByText('正确解析')).not.toBeInTheDocument();
  await user.click(submit);
  expect(submitLearnerAnswer).toHaveBeenNthCalledWith(2, 'course-1', 'q-1', ['A']);
  expect(await screen.findByText('错误解析')).toBeInTheDocument();
});
