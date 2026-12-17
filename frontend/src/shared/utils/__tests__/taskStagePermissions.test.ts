import { describe, expect, it } from 'vitest';
import { canManageTaskStage } from '../taskStagePermissions';

describe('版本单阶段处理权限', () => {
  it('版本单当前处理人无需全局任务操作权限即可推进阶段', () => {
    expect(canManageTaskStage('release', true, false)).toBe(true);
  });

  it('非当前处理人不会因为是版本单就获得操作入口', () => {
    expect(canManageTaskStage('release', false, false)).toBe(false);
  });

  it('保留全局操作权限，不改变其他类型的原有入口规则', () => {
    expect(canManageTaskStage('release', false, true)).toBe(true);
    expect(canManageTaskStage('requirement', true, false)).toBe(false);
    expect(canManageTaskStage('fix', true, false)).toBe(false);
    expect(canManageTaskStage('requirement', false, true)).toBe(true);
  });
});
