import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import KnowledgeContribute from '../knowledge/KnowledgeContribute';
import { fetchSimilarKnowledge, submitKnowledge } from '@/api/kbSupplement';

vi.mock('@/api/kbSupplement', () => ({
  fetchAnswerPreview: vi.fn(),
  fetchSimilarKnowledge: vi.fn(),
  submitKnowledge: vi.fn(),
  fetchMyKnowledgeDetail: vi.fn(),
  updateMyKnowledge: vi.fn(),
}));

vi.mock('@/api/usp', () => ({
  fetchUspManagedVersions: vi.fn(),
}));

// 富文本编辑器单独由知识补充现有组件测试覆盖；这里用 textarea 替身验证页面逻辑
vi.mock('@/shared/components/KbSupplementEditor', () => ({
  default: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea placeholder="富文本内容" value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

const mockedSimilar = vi.mocked(fetchSimilarKnowledge);
const mockedSubmit = vi.mocked(submitKnowledge);

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/knowledge/contribute']}>
      <Routes>
        <Route path="/knowledge/contribute" element={<KnowledgeContribute />} />
        <Route path="/knowledge/mine" element={<div>我的投稿页</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('KnowledgeContribute', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedSimilar.mockResolvedValue({
      items: [{ kind: 'kb', id: 'c1', title: '车不动', snippet: '检查锁区', score: 0.82 }],
      high_similarity: true,
      threshold: 0.55,
    });
    mockedSubmit.mockResolvedValue({ id: 'u_1', status: 'submitted' });
  });

  it('高相似时要求勾选确认，确认后才提交', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByPlaceholderText('输入标题，自动检索相似知识'), '车不动怎么办');
    expect(await screen.findByText(/已有相似知识/)).toBeInTheDocument();

    const submit = screen.getByRole('button', { name: /提交审核|请先勾选确认/ });
    expect(submit).toBeDisabled();

    await user.type(screen.getByPlaceholderText('富文本内容'), '检查锁区，确认没有互锁，然后重新下发任务。');
    await user.click(screen.getByLabelText(/我已确认，仍要补充/));
    await waitFor(() => expect(screen.getByRole('button', { name: '提交审核' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: '提交审核' }));

    await waitFor(() => expect(mockedSubmit).toHaveBeenCalledTimes(1));
    expect(mockedSubmit).toHaveBeenCalledWith(expect.objectContaining({
      title: '车不动怎么办',
      content: '检查锁区，确认没有互锁，然后重新下发任务。',
      duplicate_ack: true,
    }));
    expect(await screen.findByText('我的投稿页')).toBeInTheDocument();
  });
});
