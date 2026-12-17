// 补充单可编辑状态（1163）：保存草稿后状态变 drafting，刷新/关机重开仍必须可写。
import { describe, it, expect } from 'vitest';
import { isKbSupplementEditable } from '@/shared/utils/kbSupplement';

describe('isKbSupplementEditable', () => {
  it('ticketed / drafting / merged / rejected 可编辑', () => {
    for (const s of ['ticketed', 'drafting', 'merged', 'rejected']) {
      expect(isKbSupplementEditable(s, true, false)).toBe(true);
    }
  });

  it('reviewing / approved / open 不可编辑', () => {
    for (const s of ['reviewing', 'approved', 'open', '']) {
      expect(isKbSupplementEditable(s, true, false)).toBe(false);
    }
  });

  it('无写权限或工单已关闭 → 不可编辑', () => {
    expect(isKbSupplementEditable('drafting', false, false)).toBe(false);
    expect(isKbSupplementEditable('drafting', true, true)).toBe(false);
  });
});
