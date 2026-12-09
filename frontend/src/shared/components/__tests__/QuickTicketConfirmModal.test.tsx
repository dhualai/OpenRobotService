// USP产品快速提单简化确认弹窗（ORS-1332）：Bug 文档字段 / 需求指派+参与人 / 版本待定。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';

import QuickTicketConfirmModal from '../QuickTicketConfirmModal';
import type { TicketDraft } from '@/api/ai';

const BUG_DRAFT: TicketDraft = {
  type: 'bug',
  title: '车在二楼不动',
  description: '车在二楼不动',
  project: 'USP产品',
  project_id: '000',
  quick_intake: true,
  usp_version: { id: 'usp_v2111', semver: 'v2.11.1' },
};

describe('QuickTicketConfirmModal', () => {
  beforeEach(() => cleanup());

  it('Bug：版本预填展示，提交生成文档字段', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={onSubmit} onClose={() => {}} />,
    );
    expect(screen.getByText('版本：v2.11.1')).toBeTruthy();
    expect(screen.getByText('Bug（缺陷）')).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText('在什么设备/场景下，按什么步骤操作会触发'), {
      target: { value: '点击外设事件编辑' },
    });
    fireEvent.change(screen.getByPlaceholderText('期望看到的结果'), {
      target: { value: '正常打开编辑面板' },
    });
    fireEvent.change(screen.getByPlaceholderText('实际看到的结果'), {
      target: { value: '前端卡住' },
    });
    fireEvent.click(screen.getByText('提交工单'));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const ov = onSubmit.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.type).toBe('bug');
    expect(ov.steps_to_reproduce).toBe('点击外设事件编辑');
    expect(ov.expected_result).toBe('正常打开编辑面板');
    expect(ov.actual_result).toBe('前端卡住');
    expect(ov.severity).toBe('主要');
    expect(ov.frequency).toBe('必现');
    expect(ov.version).toBe('v2.11.1');
    const doc = ov.spec_doc as { content: string; source: string };
    expect(doc.source).toBe('inline');
    expect(doc.content).toContain('## 复现步骤');
    expect(doc.content).toContain('## 实际结果');
    expect(doc.content).toContain('前端卡住');
  });

  it('Bug：版本待定展示「待定」，提交 version=待定', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, usp_version: null, usp_version_pending: true, version: '待定' }}
        onSubmit={onSubmit}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('版本：待定')).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText('在什么设备/场景下，按什么步骤操作会触发'), { target: { value: 's' } });
    fireEvent.change(screen.getByPlaceholderText('期望看到的结果'), { target: { value: 'e' } });
    fireEvent.change(screen.getByPlaceholderText('实际看到的结果'), { target: { value: 'a' } });
    fireEvent.click(screen.getByText('提交工单'));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect((onSubmit.mock.calls[0][0] as Record<string, unknown>).version).toBe('待定');
  });

  it('需求：展示指派/参与人/文档，不显示 Bug 文档字段', () => {
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, type: 'feature', title: '支持夜间模式' }}
        onSubmit={vi.fn()}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('需求')).toBeTruthy();
    expect(screen.getByText('需求指派给谁')).toBeTruthy();
    expect(screen.getByText('相关参与人')).toBeTruthy();
    expect(screen.getByText('需求文档（选填）')).toBeTruthy();
    expect(screen.queryByText('复现步骤')).toBeNull();
  });
});
