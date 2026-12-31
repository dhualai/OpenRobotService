import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { clearCache, clearToken, setToken } from '@/api/client';
import { useAuthStore } from '@/stores/auth';
import TasksView from '../TasksView';

vi.mock('../TaskDetailPage', () => ({ default: () => null }));
vi.mock('../OperationLogsPage', () => ({ default: () => null }));

function Location() {
  return <output>{useLocation().search}</output>;
}

afterEach(() => {
  cleanup();
  clearToken();
  vi.unstubAllGlobals();
  useAuthStore.setState(useAuthStore.getInitialState());
});

function renderTasks(url: string) {
  clearCache();
  setToken('test-token');
  useAuthStore.setState({ username: 'alice', userId: '42', projectIds: ['project-a'] });
  const filters: string[] = [];
  const count = (query: { filters: unknown[] }) => {
    const fields = JSON.stringify(query.filters);
    if (fields.includes('assigneeAction') && fields.includes('reviewParticipantBy')) return 9;
    if (fields.includes('addedParticipantBy')) return 3;
    return 0;
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const body = JSON.parse(String(init?.body || '{}'));
    let data: unknown = [];
    if (path.endsWith('/filter/counts')) data = body.queries.map(count);
    if (path.endsWith('/filter')) {
      filters.push(JSON.stringify(body.filters));
      data = { items: [], total: count(body) };
    }
    return new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
  render(<MemoryRouter initialEntries={[url]}><TasksView /><Location /></MemoryRouter>);
  return filters;
}

it('切换细分不覆盖待办总数，零角标隐藏，指定参与人列表和角标使用同一条件', async () => {
  const filters = renderTasks('/tasks?cycle=all');
  const mine = screen.getByRole('tab', { name: /^待我处理/ });
  await waitFor(() => expect(mine.textContent).toBe('待我处理9'));
  const groups = within(screen.getByRole('tablist', { name: '待我处理细分' }));
  expect(groups.getAllByRole('tab')).toHaveLength(5);
  expect(groups.getByRole('tab', { selected: true }).textContent).toBe('全部9');
  fireEvent.click(groups.getByRole('tab', { name: '草稿' }));
  await waitFor(() => expect(filters.at(-1)).not.toContain('assigneeAction'));
  expect(filters.at(-1)).toContain('createdBy');
  expect(mine.textContent).toBe('待我处理9');
  expect(screen.getByRole('status').textContent).toContain('sub=draft');
  const related = screen.getByRole('tab', { name: '与我有关' });
  fireEvent.click(related);
  const sub = within(screen.getByRole('tablist', { name: '与我有关细分' }));
  expect(sub.getAllByRole('tab')).toHaveLength(6);
  expect(sub.getByRole('tab', { selected: true }).textContent).toBe('我项目的');
  const participant = sub.getByRole('tab', { name: /^我参与的/ });
  await waitFor(() => expect(participant.textContent).toBe('我参与的3'));
  fireEvent.click(participant);
  await waitFor(() => expect(filters.at(-1)).toContain('addedParticipantBy'));
  expect(related.textContent).toBe('与我有关');
  expect(screen.getByRole('status').textContent).toContain('sub=participant');
});

it('恢复链接中的评审子分类时只查该类待办', async () => {
  const filters = renderTasks('/tasks?sub=review');
  await waitFor(() => expect(filters.at(-1)).toContain('reviewParticipantBy'));
  expect(filters.at(-1)).not.toContain('assigneeAction');
  expect(screen.getByRole('tab', { name: '待评审', selected: true })).toBeTruthy();
});
