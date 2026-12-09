// USP产品快速提单专属详情（ORS-1332）：展示提单字段、参与人，无协商节点。
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

import UspQuickTicketView from '../UspQuickTicketView';
import { useAuthStore } from '@/stores/auth';

const BASE = {
  id: '1300',
  title: '编辑外设事件前端卡住',
  description: '点击外设事件编辑时前端卡住',
  status: 'in_progress',
  priority: 'high',
  ticket_type: 'bug',
  project_name: 'USP产品',
  created_by_name: '耿洪秀',
  assigned_to_name: '胡健楠',
  created_at: '2026-12-09T01:00:00Z',
  participants: [{ username: 'tester', name: '测试同学' }],
  comments: [],
};

describe('UspQuickTicketView', () => {
  beforeEach(() => cleanup());

  it('Bug：展示版本/复现/预期/实际/严重程度/频率/其他信息/参与人', () => {
    render(
      <UspQuickTicketView
        ticket={{
          ...BASE,
          metadata_info: {
            quick_intake: true,
            usp_version: { id: 'usp_v2111', semver: 'v2.11.1' },
            steps_to_reproduce: '点击外设事件编辑',
            expected_result: '正常打开',
            actual_result: '前端卡住',
            severity: '严重',
            frequency: '必现',
            special_notes: '现场必现',
          },
        }}
        onBack={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(screen.getByText('v2.11.1')).toBeTruthy();
    expect(screen.getByText('点击外设事件编辑')).toBeTruthy();
    expect(screen.getByText('正常打开')).toBeTruthy();
    expect(screen.getByText('前端卡住')).toBeTruthy();
    expect(screen.getByText('严重程度：严重')).toBeTruthy();
    expect(screen.getByText('出现频率：必现')).toBeTruthy();
    expect(screen.getByText('现场必现')).toBeTruthy();
    expect(screen.getByText('测试同学')).toBeTruthy();
    expect(screen.queryByText(/协商/)).toBeNull();
  });

  it('草稿：创建人看到「继续填写并提交」，不显示处理完成/讨论区', () => {
    useAuthStore.setState({ userId: 'u1', username: 'u1' });
    render(
      <UspQuickTicketView
        ticket={{
          ...BASE,
          status: 'draft',
          created_by: 'u1',
          metadata_info: { usp_version_pending: true },
        }}
        onBack={vi.fn()}
        onRefresh={vi.fn()}
        discussion={<div>共享讨论区</div>}
      />,
    );
    expect(screen.getByText('继续填写并提交')).toBeTruthy();
    expect(screen.queryByText('处理完成')).toBeNull();
    expect(screen.queryByText('共享讨论区')).toBeNull();
  });

  it('讨论区复用 DiscussionPanel 插槽，不再自绘沟通记录', () => {
    render(
      <UspQuickTicketView
        ticket={{ ...BASE, metadata_info: { usp_version_pending: true } }}
        onBack={vi.fn()}
        onRefresh={vi.fn()}
        discussion={<div data-testid="discussion-slot">共享讨论区</div>}
      />,
    );
    expect(screen.getByTestId('discussion-slot')).toBeTruthy();
    expect(screen.queryByText('沟通记录')).toBeNull();
    expect(screen.queryByPlaceholderText('补充说明或回复处理人…')).toBeNull();
  });

  it('需求：展示需求具体描述/指派处理人/参与人', () => {
    render(
      <UspQuickTicketView
        ticket={{
          ...BASE,
          ticket_type: 'feature',
          description: '希望支持夜间模式，减少夜间作业眩光',
          metadata_info: {
            quick_intake: true,
            usp_version_pending: true,
          },
        }}
        onBack={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(screen.getByText('需求具体描述')).toBeTruthy();
    expect(screen.getByText('希望支持夜间模式，减少夜间作业眩光')).toBeTruthy();
    expect(screen.getByText('待定')).toBeTruthy();
    expect(screen.getByText('胡健楠')).toBeTruthy();
    expect(screen.queryByText('复现步骤')).toBeNull();
  });
});
