import { describe, expect, it } from 'vitest';
import { isWaitingTicketStep, normalizeTicketSteps, pickDefaultTicketStep } from '../ticketSteps';

const step = (id: number, step_name: string, sequence: number) => ({ id, step_name, sequence });

describe('ticketSteps 处理阶段规整', () => {
  it('默认阶段优先选择正常业务起始阶段，而不是 sequence 为负的等待阶段', () => {
    const steps = [
      step(23, '等待外部条件', -2),
      step(24, '等待前置工单', -1),
      step(16, '初步响应', 0),
      step(17, '现场/远程支持', 1),
    ];
    expect(pickDefaultTicketStep(steps)).toEqual(step(16, '初步响应', 0));
    expect(isWaitingTicketStep(step(23, '等待外部条件', -2))).toBe(true);
    expect(isWaitingTicketStep(step(16, '初步响应', 0))).toBe(false);
  });

  it('同名重复阶段（测试库脏数据）合并，正常阶段排前、等待阶段排后', () => {
    const steps = [
      step(25, '等待外部条件', -2),
      step(26, '等待前置工单', -1),
      step(35, '等待外部条件', -2),
      step(36, '等待前置工单', -1),
      step(4, '问题确认', 0),
      step(5, '修复方案', 1),
    ];
    const normalized = normalizeTicketSteps(steps);
    expect(normalized.map((s) => s.step_name)).toEqual([
      '问题确认', '修复方案', '等待外部条件', '等待前置工单',
    ]);
    expect(normalized.map((s) => s.id)).toEqual([4, 5, 25, 26]);
    expect(pickDefaultTicketStep(steps)).toEqual(step(4, '问题确认', 0));
  });

  it('只有等待阶段或无 sequence 的旧数据时仍能安全回退', () => {
    expect(pickDefaultTicketStep([step(23, '等待外部条件', -2)])).toEqual(step(23, '等待外部条件', -2));
    expect(pickDefaultTicketStep([{ id: 101, step_name: '远程排查' } as never])).toEqual({
      id: 101, step_name: '远程排查',
    });
    expect(pickDefaultTicketStep([])).toBeNull();
  });
});
