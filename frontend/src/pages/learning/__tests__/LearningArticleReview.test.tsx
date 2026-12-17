import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/learningReviews';
import LearningReviewDetail from '../LearningReviewDetail';
import ReviewContentEditor from '../ReviewContentEditor';

vi.mock('@/api/learningReviews', async (original) => ({ ...await original<typeof import('@/api/learningReviews')>(), getLearningReview: vi.fn(), editLearningReview: vi.fn(), decideLearningReview: vi.fn() }));
vi.mock('@/shared/components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <p>{content}</p> }));

const payload = { question_type: 'single_choice' as const, stem: '第一道题', options: [{ key: 'A', text: '供电' }, { key: 'B', text: '触点' }],
  correct_answer: ['A'], explanation: '先检查供电。', source_excerpt: '先检查供电。', point_ids: ['KP1'], difficulty: 'medium' as const };
const detail = {
  id: '123', title: '题目审核：充电规范', status: 'in_progress', assigned_to: 'alice', created_at: '2026-12-02T01:00:00',
  outcome: null, reason: '', can_review: true, stale: false, revision: 4, article_revision: 3,
  article: { title: '充电规范', category: '维护', tags: [], summary: '先检查供电。', applicability: '断电后操作。',
    key_points: [{ id: 'KP1', text: '先供电后触点。' }], method: '', cautions: '', example: '' },
  question: payload,
  questions: [{ id: 'q1', revision: 2, payload }, { id: 'q2', revision: 2, payload: { ...payload, stem: '第二道题' } }],
};

const getComputedStyle = window.getComputedStyle;
beforeAll(() => { vi.spyOn(window, 'getComputedStyle').mockImplementation((element) => getComputedStyle(element)); });
afterAll(() => { vi.mocked(window.getComputedStyle).mockRestore(); });

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getLearningReview).mockResolvedValue(structuredClone(detail));
  vi.mocked(api.editLearningReview).mockResolvedValue(structuredClone(detail));
});

describe('文章级审核与集合编辑', () => {
  it('分节呈现文章并显示全部题目，文章编辑入口在题目之前', async () => {
    render(<MemoryRouter initialEntries={['/tasks/reviews/123']}><Routes>
      <Route path="/tasks/reviews/:taskId" element={<LearningReviewDetail />} />
    </Routes></MemoryRouter>);
    expect(await screen.findByText('第二道题', { exact: false })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '知识结论' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '适用条件' })).toBeInTheDocument();
    const questions = within(screen.getByRole('heading', { name: '待审核题目' }).closest('article')!);
    expect(questions.getAllByRole('group')).toHaveLength(2);
    const actions = within(screen.getByRole('region', { name: '审核操作' }));
    expect(actions.getByRole('button', { name: '编辑文章' }).compareDocumentPosition(actions.getByRole('button', { name: '编辑题目' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('题目集合支持新增和删除，保存携带保留题目的标识和修订号', async () => {
    render(<ReviewContentEditor detail={detail} initialTab="question" onClose={vi.fn()} onSaved={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog', { name: '编辑审核内容' }));
    expect(dialog.getAllByRole('textbox', { name: '题干' })).toHaveLength(2);
    fireEvent.click(dialog.getByRole('button', { name: '新增题目' }));
    expect(dialog.getAllByRole('textbox', { name: '题干' })).toHaveLength(3);
    fireEvent.click(dialog.getByRole('button', { name: '删除题目3' }));
    fireEvent.click(dialog.getByRole('button', { name: '删除题目2' }));
    fireEvent.click(dialog.getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(api.editLearningReview).toHaveBeenCalledWith('123', {
      revision: 4, article_revision: 3, questions: [{ id: 'q1', revision: 2, content: payload }],
    }));
  });

  it('审核文章编辑仍拒绝缺少必填字段的修改', async () => {
    render(<ReviewContentEditor detail={detail} initialTab="article" onClose={vi.fn()} onSaved={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog', { name: '编辑审核内容' }));
    const summary = dialog.getByRole('textbox', { name: '知识结论' });
    fireEvent.change(summary, { target: { value: '  ' } });
    fireEvent.click(dialog.getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(summary).toHaveAttribute('aria-invalid', 'true'));
    expect(api.editLearningReview).not.toHaveBeenCalled();
  });

  it('文章编辑只要求首条知识点，额外空知识点不阻塞保存', async () => {
    render(<ReviewContentEditor detail={detail} initialTab="article" onClose={vi.fn()} onSaved={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog', { name: '编辑审核内容' }));
    expect(dialog.getByRole('tab', { name: '知识点文章' }).compareDocumentPosition(dialog.getByRole('tab', { name: '题目内容' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(dialog.getByRole('button', { name: '添加知识点' }));
    fireEvent.change(dialog.getByRole('textbox', { name: '文章标题' }), { target: { value: '修订文章标题' } });
    fireEvent.click(dialog.getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(api.editLearningReview).toHaveBeenCalledWith('123', {
      revision: 4, article_revision: 3, article: { ...detail.article, title: '修订文章标题' },
    }));
  });
});
