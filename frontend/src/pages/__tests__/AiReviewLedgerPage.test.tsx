// AI 检视台账页：指标/明细渲染、筛选、✅/❌ 判定调用回写接口。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

vi.mock('tdesign-mobile-react', () => ({
  Loading: ({ text }: { text?: ReactNode }) => <div>{text}</div>,
  Toast: vi.fn(),
}));

vi.mock('@/shared/components/ReactECharts', () => ({
  default: () => <div data-testid="trend-chart" />,
}));

vi.mock('@/api/aiReviewLedger', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/aiReviewLedger')>();
  return {
    ...actual,
    getAiReviewLedger: vi.fn(),
    setAiReviewVerdict: vi.fn(),
  };
});

import AiReviewLedgerPage from '../admin/AiReviewLedgerPage';
import {
  getAiReviewLedger, setAiReviewVerdict, type LedgerData, type LedgerItem, type LedgerPR,
} from '@/api/aiReviewLedger';

const mockGet = vi.mocked(getAiReviewLedger);
const mockSet = vi.mocked(setAiReviewVerdict);

const PENDING_ITEM: LedgerItem = {
  id: 101, pr_number: 701, item_index: 1, level: 'AI',
  location: 'backend/a.py:12', line: 12, desc: 'SQL 拼接风险',
  comment_id: 11, comment_url: 'https://github.com/x#issuecomment-11',
  verdict: null, verdict_source: null, verdict_by: null, verdict_at: null, verdict_reason: null,
};

const ADOPTED_ITEM: LedgerItem = {
  id: 102, pr_number: 701, item_index: 2, level: '快筛',
  location: '.github/workflows/a.yml', line: null, desc: '工作流变更',
  comment_id: 11, comment_url: 'https://github.com/x#issuecomment-11',
  verdict: 'adopt', verdict_source: 'comment', verdict_by: 'alice',
  verdict_at: null, verdict_reason: null,
};

const PR_701: LedgerPR = {
  pr: 701, title: '修复台账', author: 'bob',
  url: 'https://github.com/dhualai/OpenRobotService/pull/701',
  state: 'MERGED', head_branch: 'feat/ledger',
  created_at: '2026-12-14T02:00:00Z', merged_at: null,
  week_start: '2026-12-14', runs: 1, sentinel: 0,
  quick_triggered: true, deep_review: true, review_layer: 'deep',
  comment_id: 11, comment_url: 'https://github.com/x#issuecomment-11',
  report_sha: 'abc1234', items: [PENDING_ITEM, ADOPTED_ITEM],
};

const PR_702: LedgerPR = {
  ...PR_701, pr: 702, title: '无意见 PR', author: 'carol', url: 'https://github.com/dhualai/pull/702',
  state: 'OPEN', quick_triggered: false, deep_review: false, review_layer: null,
  comment_id: null, comment_url: null, items: [],
};

const DATA: LedgerData = {
  scope: 'week',
  week_start: '2026-12-14',
  current_week_start: '2026-12-14',
  available_weeks: ['2026-12-14', '2026-12-07'],
  metrics: {
    prs: 2, covered: 1, coverage_rate: 50, deep: 1, items: 2,
    quick_items: 1, ai_items: 1, judged: 1, adopt: 1, reject: 0, pending: 1,
    adopt_rate: 100, gap_prs: [702],
  },
  trend: [{
    week_start: '2026-12-14', prs: 2, covered: 1, deep: 1,
    items: 2, judged: 1, adopt: 1, reject: 0, pending: 1, adopt_rate: 100,
  }],
  prs: [PR_701, PR_702],
  meta: { repo: 'dhualai/OpenRobotService', updated_at: '2026-12-18T01:00:00Z', total_prs: 2 },
};

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockResolvedValue(DATA);
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
});

describe('AiReviewLedgerPage', () => {
  it('渲染指标、PR 明细与跳转链接', async () => {
    render(<AiReviewLedgerPage />);
    expect(await screen.findByText('修复台账')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '#701' })).toHaveAttribute('href', PR_701.url);
    expect(screen.getByRole('link', { name: 'backend/a.py:12' })).toHaveAttribute(
      'href', 'https://github.com/x#issuecomment-11');
    expect(screen.getByText(/快筛触发 1\/2 · 50%/)).toBeInTheDocument();
    expect(screen.getByText(/未触发：#702/)).toBeInTheDocument();
    expect(screen.getByText(/采纳 1 · 不予采纳 0/)).toBeInTheDocument();
    expect(screen.getByTestId('trend-chart')).toBeInTheDocument();
  });

  it('按判定筛选只留待判定条目', async () => {
    render(<AiReviewLedgerPage />);
    await screen.findByText('修复台账');
    fireEvent.click(screen.getByRole('button', { name: '待判定' }));
    expect(screen.getByText('SQL 拼接风险')).toBeInTheDocument();
    expect(screen.queryByText('工作流变更')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '已判定' }));
    expect(screen.getByText('工作流变更')).toBeInTheDocument();
    expect(screen.queryByText('SQL 拼接风险')).not.toBeInTheDocument();
  });

  it('点不予采纳需填原因并调用回写接口', async () => {
    mockSet.mockResolvedValue({
      ...PENDING_ITEM, verdict: 'reject', verdict_source: 'page',
      verdict_by: 'bob', verdict_at: '2026-12-18T02:00:00Z', verdict_reason: '误报：误判',
    });
    render(<AiReviewLedgerPage />);
    await screen.findByText('修复台账');
    fireEvent.click(screen.getByRole('button', { name: '不予采纳 #701 backend/a.py:12' }));
    const input = screen.getByLabelText('不予采纳原因');
    fireEvent.change(input, { target: { value: '误报：误判' } });
    fireEvent.click(screen.getByRole('button', { name: '确认不予采纳' }));
    await waitFor(() => {
      expect(mockSet).toHaveBeenCalledWith(101, 'reject', '误报：误判');
    });
    expect(await screen.findByTestId('verdict-state-101')).toHaveTextContent('❌ 不予采纳');
    expect(screen.getByText('误报：误判')).toBeInTheDocument();
  });

  it('不予采纳快捷模板可填入、再次点击清空并可确认回写', async () => {
    const tpl = '误报：规则/环境不适用，该场景不会触发';
    mockSet.mockResolvedValue({
      ...PENDING_ITEM, verdict: 'reject', verdict_source: 'page',
      verdict_by: 'bob', verdict_at: '2026-12-18T02:00:00Z', verdict_reason: tpl,
    });
    render(<AiReviewLedgerPage />);
    await screen.findByText('修复台账');
    fireEvent.click(screen.getByRole('button', { name: '不予采纳 #701 backend/a.py:12' }));
    expect(
      screen.getByRole('button', { name: '报对但不改：快筛意见正确，但本次改动明确需要修改对应源文件，需要放行' }),
    ).toBeInTheDocument();
    const input = screen.getByLabelText('不予采纳原因');
    fireEvent.click(screen.getByRole('button', { name: tpl }));
    expect(input).toHaveValue(tpl);
    fireEvent.click(screen.getByRole('button', { name: tpl }));
    expect(input).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: tpl }));
    fireEvent.click(screen.getByRole('button', { name: '确认不予采纳' }));
    await waitFor(() => {
      expect(mockSet).toHaveBeenCalledWith(101, 'reject', tpl);
    });
  });

  it('点采纳直接调用回写接口', async () => {
    mockSet.mockResolvedValue({
      ...PENDING_ITEM, verdict: 'adopt', verdict_source: 'page', verdict_by: 'bob',
    });
    render(<AiReviewLedgerPage />);
    await screen.findByText('修复台账');
    fireEvent.click(screen.getByRole('button', { name: '采纳 #701 backend/a.py:12' }));
    await waitFor(() => {
      expect(mockSet).toHaveBeenCalledWith(101, 'adopt', '');
    });
  });
});
