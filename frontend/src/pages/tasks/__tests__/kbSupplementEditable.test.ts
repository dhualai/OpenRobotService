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

import { canReviewKbSupplementTicket } from '@/shared/utils/kbSupplement';

describe('canReviewKbSupplementTicket', () => {
  it('只有后端按单授权且审核中才显示审核按钮', () => {
    expect(canReviewKbSupplementTicket({ can_review_ticket: true }, 'reviewing', false)).toBe(true);
    expect(canReviewKbSupplementTicket({ can_review_ticket: false }, 'reviewing', false)).toBe(false);
    // 全局 can_review 不再直接控制工单详情审核按钮
    expect(canReviewKbSupplementTicket({ can_review_ticket: undefined }, 'reviewing', false)).toBe(false);
    expect(canReviewKbSupplementTicket({ can_review_ticket: true }, 'drafting', false)).toBe(false);
    expect(canReviewKbSupplementTicket({ can_review_ticket: true }, 'reviewing', true)).toBe(false);
    expect(canReviewKbSupplementTicket(null, 'reviewing', false)).toBe(false);
  });
});
