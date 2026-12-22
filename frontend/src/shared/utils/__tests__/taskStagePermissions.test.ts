import { describe, expect, it } from 'vitest';
import { canManageTaskStage } from '../taskStagePermissions';

describe('专属阶段型工单（requirement / fix / release）阶段处理权限', () => {
  it('三种类型的当前处理人无需全局任务操作权限即可推进阶段', () => {
    expect(canManageTaskStage('release', true, false)).toBe(true);
    expect(canManageTaskStage('requirement', true, false)).toBe(true);
    expect(canManageTaskStage('fix', true, false)).toBe(true);
  });

  it('非当前处理人不会因为是专属阶段型工单就获得操作入口', () => {
    expect(canManageTaskStage('release', false, false)).toBe(false);
    expect(canManageTaskStage('requirement', false, false)).toBe(false);
    expect(canManageTaskStage('fix', false, false)).toBe(false);
  });

  it('全局任务操作权限仍然对所有类型生效', () => {
    expect(canManageTaskStage('release', false, true)).toBe(true);
    expect(canManageTaskStage('requirement', false, true)).toBe(true);
    expect(canManageTaskStage('fix', false, true)).toBe(true);
    expect(canManageTaskStage('feature', false, true)).toBe(true);
  });

  it('普通工单（feature / bug）的当前处理人不能绕过全局权限', () => {
    expect(canManageTaskStage('feature', true, false)).toBe(false);
    expect(canManageTaskStage('bug', true, false)).toBe(false);
  });
});
