import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import KnowledgeContribute from '../knowledge/KnowledgeContribute';
import { fetchAnswerPreview, submitKnowledge } from '@/api/kbSupplement';

vi.mock('@/api/kbSupplement', () => ({
  fetchAnswerPreview: vi.fn(),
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

const mockedPreview = vi.mocked(fetchAnswerPreview);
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
    mockedPreview.mockResolvedValue({
      answer: '检查锁区，确认没有互锁，然后重新下发任务。',
      sources: [{ title: '车不动' }],
      has_knowledge: true,
    });
    mockedSubmit.mockResolvedValue({ id: 'u_1', status: 'submitted' });
  });

  it('输入标题后自动生成 AI 回答预览，无需勾选确认即可提交', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByPlaceholderText('输入知识点标题'), '车不动怎么办');
    expect(await screen.findByText('AI 现在会这样回答：', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(mockedPreview).toHaveBeenCalledWith('车不动怎么办');
    expect(screen.queryByText(/已有相似知识/)).toBeNull();

    await user.type(screen.getByPlaceholderText('富文本内容'), '检查锁区，确认没有互锁，然后重新下发任务。');
    const submit = screen.getByRole('button', { name: '提交审核' });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);

    await waitFor(() => expect(mockedSubmit).toHaveBeenCalledTimes(1));
    expect(mockedSubmit).toHaveBeenCalledWith(expect.objectContaining({
      title: '车不动怎么办',
      content: '检查锁区，确认没有互锁，然后重新下发任务。',
    }));
    expect(await screen.findByText('我的投稿页')).toBeInTheDocument();
  });
});
