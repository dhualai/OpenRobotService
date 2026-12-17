import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useResolveTicket } from './useResolveTicket';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({ createRequest: () => request }));
vi.mock('tdesign-mobile-react', () => ({ Toast: vi.fn() }));

beforeEach(() => {
  vi.useFakeTimers();
  request.mockReset();
});
afterEach(() => vi.useRealTimers());

function open() {
  return renderHook(() => useResolveTicket('1520', { id: '1520' }, async () => {})).result;
}

it('只触发一次，轮询收到失败立即停止', async () => {
  request.mockResolvedValueOnce({ status: 'pending' }).mockResolvedValueOnce({ status: 'failed' });
  const result = open();
  await act(async () => {
    void result.current.handleGenerateResolution();
    await vi.advanceTimersByTimeAsync(1600);
  });
  expect(request.mock.calls[1][1].body).toBeUndefined();
  expect(result.current.resolutionFailed).toBe(true);
  expect(result.current.resolutionPolling).toBe(false);
  expect(result.current.resolutionLoading).toBe(false);
});

it('请求挂起时 30 秒结束等待，重试后的结果不被旧响应覆盖', async () => {
  let finish!: (value: unknown) => void;
  request.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  const result = open();
  await act(async () => {
    void result.current.handleGenerateResolution();
    await vi.advanceTimersByTimeAsync(30001);
  });
  expect(result.current.resolutionFailed).toBe(true);
  expect(result.current.resolutionLoading).toBe(false);
  request.mockResolvedValueOnce({ status: 'done', resolution_summary: '新结果' });
  await act(async () => { await result.current.handleRetryResolution(); });
  await act(async () => { finish({ status: 'done', resolution_summary: '旧结果' }); });
  expect(result.current.resolutionText).toBe('新结果');
});

it('取消后即使重新打开也不回填旧响应', async () => {
  let finish!: (value: unknown) => void;
  request.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  const result = open();
  act(() => { void result.current.handleGenerateResolution(); });
  await act(async () => { await result.current.handleResolveCancel(); });
  act(() => result.current.handleResolveClick());
  await act(async () => { finish({ status: 'done', resolution_summary: '旧结果' }); });
  expect(result.current.resolutionText).toBe('');
});
