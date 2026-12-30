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

it.each([
  { questionType: 'single_choice', wrongAnswers: ['A'], correctAnswers: ['B'], hasPriorAttempt: true },
  { questionType: 'multiple_choice', wrongAnswers: ['A', 'B'], correctAnswers: ['B', 'C'], hasPriorAttempt: false },
] as const)('hides the solution after an incorrect $questionType submission and allows a retry', async ({ questionType, wrongAnswers, correctAnswers, hasPriorAttempt }) => {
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
      question_type: questionType,
      stem: '选择正确答案',
      options: [{ key: 'A', text: '选项甲' }, { key: 'B', text: '选项乙' }, { key: 'C', text: '选项丙' }],
      has_answer: hasPriorAttempt,
    }],
    answers: hasPriorAttempt ? [{ question_id: 'q-1', answers: [...wrongAnswers], is_correct: false, created_at: '' }] : [],
  });
  vi.mocked(submitLearnerAnswer).mockResolvedValueOnce({
    is_correct: false, correct_answer: [...correctAnswers], explanation: '答案解析内容', source_excerpt: '答题依据内容',
  }).mockResolvedValueOnce({
    is_correct: true, correct_answer: [...correctAnswers], explanation: '答案解析内容', source_excerpt: '答题依据内容',
  });
  const user = userEvent.setup();

  render(
    <MemoryRouter initialEntries={['/tasks/learning/course-1']}>
      <Routes>
        <Route path="/tasks/learning/:articleId" element={<LearnerStudy />} />
      </Routes>
    </MemoryRouter>,
  );

  const submit = await screen.findByRole('button', { name: hasPriorAttempt ? '重新提交' : '提交答案' });
  if (hasPriorAttempt) expect(screen.getByText('上次答错了，试试能不能改对')).toBeInTheDocument();
  const firstOption = screen.getByRole('button', { name: /选项甲/ });
  const secondOption = screen.getByRole('button', { name: /选项乙/ });
  const thirdOption = screen.getByRole('button', { name: /选项丙/ });
  expect(submit).toBeDisabled();
  await user.click(firstOption);
  if (questionType === 'multiple_choice') await user.click(secondOption);
  expect(submit).toBeEnabled();
  await user.click(submit);
  expect(submitLearnerAnswer).toHaveBeenNthCalledWith(1, 'course-1', 'q-1', wrongAnswers);
  expect(await screen.findByText('回答错误，请重新作答')).toBeInTheDocument();
  expect(screen.queryByText('正确答案：')).not.toBeInTheDocument();
  expect(screen.queryByText('答案解析内容')).not.toBeInTheDocument();
  expect(screen.queryByText(/答题依据内容/)).not.toBeInTheDocument();
  for (const option of [firstOption, secondOption, thirdOption]) {
    expect(option).not.toHaveClass('is-correct');
    expect(option).not.toHaveClass('is-wrong');
  }

  if (questionType === 'multiple_choice') {
    await user.click(firstOption);
    await user.click(thirdOption);
  } else {
    await user.click(secondOption);
  }
  await user.click(screen.getByRole('button', { name: '重新提交' }));
  expect(submitLearnerAnswer).toHaveBeenNthCalledWith(2, 'course-1', 'q-1', correctAnswers);
  expect(await screen.findByText('🎉 回答正确！')).toBeInTheDocument();
  expect(screen.queryByText('回答错误，请重新作答')).not.toBeInTheDocument();
  expect(screen.getByText('答案解析内容')).toBeInTheDocument();
  expect(secondOption).toHaveClass('is-correct');
});
