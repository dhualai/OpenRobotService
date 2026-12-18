import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const mockSetAiParticipationMode = vi.fn();
const mockToast = vi.fn();

vi.mock('@/api/ticket', () => ({
  setAiParticipationMode: (...args: unknown[]) => mockSetAiParticipationMode(...args),
}));

vi.mock('tdesign-mobile-react', () => ({
  Toast: (...args: unknown[]) => mockToast(...args),
}));

import AiParticipationToggle from '../AiParticipationToggle';

describe('AiParticipationToggle', () => {
  beforeEach(() => {
    mockSetAiParticipationMode.mockReset();
    mockToast.mockReset();
  });

  it('开着时点击关闭：调用 manual 并回传新状态', async () => {
    mockSetAiParticipationMode.mockResolvedValue({
      code: 0,
      data: { task_id: 7, ai_participation_mode: 'manual' },
    });
    const onChange = vi.fn();
    render(<AiParticipationToggle taskId="7" mode="active" onChange={onChange} />);

    const sw = screen.getByRole('switch', { name: 'U老师主动回复' });
    expect(sw).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(sw);

    await waitFor(() => expect(mockSetAiParticipationMode).toHaveBeenCalledWith('7', 'manual'));
    expect(onChange).toHaveBeenCalledWith('manual');
  });

  it('关闭时点击开启：调用 active 并回传新状态', async () => {
    mockSetAiParticipationMode.mockResolvedValue({
      code: 0,
      data: { task_id: 7, ai_participation_mode: 'active' },
    });
    const onChange = vi.fn();
    render(<AiParticipationToggle taskId="7" mode="manual" onChange={onChange} />);

    const sw = screen.getByRole('switch', { name: 'U老师主动回复' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(sw);

    await waitFor(() => expect(mockSetAiParticipationMode).toHaveBeenCalledWith('7', 'active'));
    expect(onChange).toHaveBeenCalledWith('active');
  });

  it('接口失败不改变状态并提示错误', async () => {
    mockSetAiParticipationMode.mockRejectedValue(new Error('无权限'));
    const onChange = vi.fn();
    render(<AiParticipationToggle taskId="7" mode="active" onChange={onChange} />);

    fireEvent.click(screen.getByRole('switch', { name: 'U老师主动回复' }));

    await waitFor(() => expect(mockToast).toHaveBeenCalled());
    expect(onChange).not.toHaveBeenCalled();
    expect(mockToast.mock.calls[0][0]).toMatchObject({ theme: 'error' });
  });

  it('没有 taskId 时不渲染', () => {
    const { container } = render(<AiParticipationToggle taskId="" mode="active" />);
    expect(container.firstChild).toBeNull();
  });
});
