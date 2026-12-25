// USP产品快速提单简化确认弹窗（ORS-1332）：Bug/需求表单、类型切换、版本可改、待定。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';

const mockFetchVersions = vi.fn();
const mockFetchMemberOptions = vi.fn();
vi.mock('@/api/usp', () => ({
  fetchUspManagedVersions: () => mockFetchVersions(),
  fetchUspMemberOptions: () => mockFetchMemberOptions(),
}));

import QuickTicketConfirmModal from '../QuickTicketConfirmModal';
import type { TicketDraft } from '@/api/ai';
import { useAuthStore } from '@/stores/auth';
import { KB_DEPARTMENT_ID } from '@/shared/constants/kbDepartment';

const BUG_DRAFT: TicketDraft = {
  type: 'bug',
  title: '车在二楼不动',
  description: '车在二楼不动',
  project: 'USP产品',
  project_id: '000',
  quick_intake: true,
  usp_version: { id: 'usp_v2111', semver: 'v2.11.1' },
};

function fillBugFields() {
  fireEvent.change(screen.getByPlaceholderText('在什么设备/场景下，按什么步骤操作会触发'), {
    target: { value: '点击外设事件编辑' },
  });
  fireEvent.change(screen.getByPlaceholderText('期望看到的结果'), {
    target: { value: '正常打开编辑面板' },
  });
  fireEvent.change(screen.getByPlaceholderText('实际看到的结果'), {
    target: { value: '前端卡住' },
  });
}

describe('QuickTicketConfirmModal', () => {
  beforeEach(() => {
    cleanup();
    useAuthStore.setState({ departmentId: 'migrated-dept', uspProductAccess: true, canSubmitUspBaseline: false });
    mockFetchVersions.mockReset();
    mockFetchVersions.mockResolvedValue({
      items: [{ version_id: '2.11.1' }, { version_id: '2.10.3' }, { version_id: '2.10.2' }],
      current_version_id: '2.11.1',
      can_edit: true,
    });
    mockFetchMemberOptions.mockReset();
    mockFetchMemberOptions.mockResolvedValue({
      department_id: 'dept-1',
      department_name: '智能规划研究院',
      items: [
        { id: 'u9', username: 'wangjiu', name: '王九' },
        { id: 'u10', username: 'zhaoshi', name: '赵十' },
      ],
    });
  });

  it('Bug：版本可改，提交表单字段（不再生成文档）', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={onSubmit} onClose={() => {}} />,
    );
    expect(screen.getByText('版本：v2.11.1')).toBeTruthy();
    expect(screen.getByText('Bug（缺陷）')).toBeTruthy();
    await waitFor(() => expect(mockFetchVersions).toHaveBeenCalled());

    fillBugFields();
    fireEvent.click(screen.getByText('提交工单'));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const ov = onSubmit.mock.calls[0][0] as Record<string, unknown>;
    // 有具体 USP 版本自动升级为基线缺陷（fix）
    expect(ov.type).toBe('fix');
    expect(ov.steps_to_reproduce).toBe('点击外设事件编辑');
    expect(ov.expected_result).toBe('正常打开编辑面板');
    expect(ov.actual_result).toBe('前端卡住');
    expect(ov.severity).toBe('一般');
    expect(ov.frequency).toBe('必现');
    expect(ov.version).toBe('v2.11.1');
    expect(ov.spec_doc).toBeUndefined();
    expect(ov.usp_version).toEqual({ id: 'usp_v2111', semver: 'v2.11.1' });
    expect(ov.usp_version_pending).toBe(false);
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
    fillBugFields();
    fireEvent.click(screen.getByText('提交工单'));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const ov = onSubmit.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.version).toBe('待定');
    expect(ov.usp_version).toBeNull();
    expect(ov.usp_version_pending).toBe(true);
  });

  it('需求：展示需求具体描述/指派/参与人，不显示 Bug 字段', async () => {
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, type: 'feature', title: '支持夜间模式' }}
        onSubmit={vi.fn()}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('需求具体描述')).toBeTruthy();
    expect(screen.getByText('需求指派给谁')).toBeTruthy();
    expect(screen.getByText('相关参与人')).toBeTruthy();
    expect(screen.getByText('其他待补充信息')).toBeTruthy();
    expect(screen.queryByText('复现步骤')).toBeNull();
  });

  it('弹窗内可切换工单类型，表单模板随类型变化', async () => {
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={vi.fn()} onClose={() => {}} />,
    );
    const typeSelect = screen.getAllByRole('combobox')[0] as HTMLSelectElement;
    fireEvent.change(typeSelect, { target: { value: 'feature' } });
    expect(screen.getByText('需求具体描述')).toBeTruthy();
    expect(screen.queryByText('复现步骤')).toBeNull();
    fireEvent.change(typeSelect, { target: { value: 'bug' } });
    expect(screen.getByText('复现步骤')).toBeTruthy();
    expect(screen.queryByText('需求具体描述')).toBeNull();
  });

  it('弹窗内可改版本（不再只读）', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={onSubmit} onClose={() => {}} />,
    );
    await waitFor(() => expect(mockFetchVersions).toHaveBeenCalled());
    const versionSelect = screen.getAllByRole('combobox')[1] as HTMLSelectElement;
    fireEvent.change(versionSelect, { target: { value: '2.10.3' } });
    expect(screen.getByText('版本：v2.10.3')).toBeTruthy();
    fillBugFields();
    fireEvent.click(screen.getByText('提交工单'));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const ov = onSubmit.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.usp_version).toEqual({ id: '2.10.3', semver: '2.10.3' });
    expect(ov.version).toBe('2.10.3');
  });

  it('Bug：可选择指派人（部门名单），提交带 assigned_to', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={onSubmit} onClose={() => {}} />,
    );
    await waitFor(() => expect(mockFetchMemberOptions).toHaveBeenCalled());
    // 打开指派人下拉：只出现部门名单里的人
    fireEvent.click(screen.getByText('不选则自动派单'));
    expect(await screen.findByText('王九')).toBeTruthy();
    expect(screen.getByText('赵十')).toBeTruthy();
    fireEvent.click(screen.getByText('王九'));

    fillBugFields();
    fireEvent.click(screen.getByText('提交工单'));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const ov = onSubmit.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.assigned_to).toBe('u9');
  });

  it('保存草稿：不跑完整必填校验，直接把当前表单交给 onSaveDraft', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    const onSaveDraft = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={BUG_DRAFT}
        onSubmit={onSubmit}
        onSaveDraft={onSaveDraft}
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(mockFetchVersions).toHaveBeenCalled());
    // 不填复现/预期/实际也能保存草稿
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft).toHaveBeenCalled());
    expect(onSubmit).not.toHaveBeenCalled();
    const ov = onSaveDraft.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.type).toBe('fix'); // 有具体版本自动入基线
    expect(ov.priority).toBe('中');
  });

  it('未传 onSaveDraft 时不显示「保存草稿」', async () => {
    render(
      <QuickTicketConfirmModal visible draft={BUG_DRAFT} onSubmit={vi.fn()} onClose={() => {}} />,
    );
    await waitFor(() => expect(mockFetchVersions).toHaveBeenCalled());
    expect(screen.queryByText('保存草稿')).toBeNull();
  });

  it('有产品访问权限：具体版本自动升级 requirement/fix，版本待定保持普通单', async () => {
    const onSaveDraft = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, type: 'feature' }}
        onSubmit={vi.fn()}
        onSaveDraft={onSaveDraft}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('版本：v2.11.1')).toBeTruthy();
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft).toHaveBeenCalled());
    expect(onSaveDraft.mock.calls[0][0].type).toBe('requirement');

    cleanup();
    const onSaveDraft2 = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={BUG_DRAFT}
        onSubmit={vi.fn()}
        onSaveDraft={onSaveDraft2}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft2).toHaveBeenCalled());
    expect(onSaveDraft2.mock.calls[0][0].type).toBe('fix');

    cleanup();
    const onSaveDraft3 = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, type: 'feature', usp_version: null, usp_version_pending: true }}
        onSubmit={vi.fn()}
        onSaveDraft={onSaveDraft3}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft3).toHaveBeenCalled());
    expect(onSaveDraft3.mock.calls[0][0].type).toBe('feature');
    expect(onSaveDraft3.mock.calls[0][0].usp_version_pending).toBe(true);
  });

  it('无产品访问权限：只能版本待定，提交普通 bug/feature（不能入基线）', async () => {
    useAuthStore.setState({ departmentId: KB_DEPARTMENT_ID, uspProductAccess: false, canSubmitUspBaseline: true });
    const onSaveDraft = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={{ ...BUG_DRAFT, type: 'feature' }}
        onSubmit={vi.fn()}
        onSaveDraft={onSaveDraft}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('版本：待定')).toBeTruthy();
    expect(screen.getByText(/没有权限时可提交版本待定的普通工单/)).toBeTruthy();
    const versionSelect = screen.getAllByRole('combobox')[1] as HTMLSelectElement;
    // 版本下拉只有「版本待定」一个选项
    expect(Array.from(versionSelect.options).map((o) => o.value)).toEqual(['__pending__']);
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft).toHaveBeenCalled());
    const ov = onSaveDraft.mock.calls[0][0] as Record<string, unknown>;
    expect(ov.type).toBe('feature');
    expect(ov.usp_version).toBeNull();
    expect(ov.usp_version_pending).toBe(true);

    cleanup();
    const onSaveDraft2 = vi.fn().mockResolvedValue(true);
    render(
      <QuickTicketConfirmModal
        visible
        draft={BUG_DRAFT}
        onSubmit={vi.fn()}
        onSaveDraft={onSaveDraft2}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByText('保存草稿'));
    await waitFor(() => expect(onSaveDraft2).toHaveBeenCalled());
    const ov2 = onSaveDraft2.mock.calls[0][0] as Record<string, unknown>;
    expect(ov2.type).toBe('bug');
    expect(ov2.usp_version).toBeNull();
    expect(ov2.usp_version_pending).toBe(true);
    expect(ov2.version).toBe('待定');
  });
});
