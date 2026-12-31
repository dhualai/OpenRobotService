import { act, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { fetchReleaseGenerationStatus } from '@/api/usp';
import ReleaseEntry from '../ReleaseEntry';

vi.mock('@/api/usp', () => ({ fetchReleaseGenerationStatus: vi.fn() }));
const status = vi.mocked(fetchReleaseGenerationStatus);
afterEach(() => {
  vi.useRealTimers();
  status.mockReset();
});

function show() {
  return render(<MemoryRouter><ReleaseEntry version="2.11.96" taskId="1591" /></MemoryRouter>);
}

it('按当前工单轮询，生成时保留编辑入口，就绪后停止轮询', async () => {
  vi.useFakeTimers();
  status.mockResolvedValueOnce({ status: 'pending' }).mockResolvedValueOnce({ status: 'running' })
    .mockResolvedValueOnce({ status: 'completed' });
  await act(async () => { show(); });
  expect(status).toHaveBeenCalledWith('2.11.96', '1591');
  expect(screen.getByRole('button')).toBeEnabled();
  expect(screen.getByText('Release 生成中…')).toBeInTheDocument();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(screen.getByText('Release 生成中…')).toBeInTheDocument();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(screen.queryByRole('status')).toBeNull();
  expect(screen.getByText('完成并发布 Release')).toBeInTheDocument();
  await act(() => vi.advanceTimersByTimeAsync(10000));
  expect(status).toHaveBeenCalledTimes(3);
});

it('生成失败时仍可进入编辑页手动处理', async () => {
  status.mockResolvedValue({ status: 'failed' });
  show();
  expect(await screen.findByText('生成失败，可手动编辑')).toBeInTheDocument();
  expect(screen.getByRole('button')).toBeEnabled();
});

it('状态请求失败不误报生成失败，也不锁住入口', async () => {
  status.mockRejectedValue(new Error('offline'));
  await act(async () => { show(); });
  expect(screen.queryByRole('status')).toBeNull();
  expect(screen.getByRole('button')).toBeEnabled();
});
