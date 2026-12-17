// 普通提单 / 非 USP 快速单 / USP 快速单的弹窗分流（ORS-1332）。
import { describe, it, expect } from 'vitest';
import { isQuickUspDraft } from '../quickTicket';

describe('isQuickUspDraft', () => {
  it('普通提单（无 quick_intake）→ 现有完整弹窗', () => {
    expect(isQuickUspDraft({ type: 'problem', project: '客户A' })).toBe(false);
    expect(isQuickUspDraft(null)).toBe(false);
  });

  it('非 USP 快速单（有 quick_intake、无版本）→ 现有完整弹窗', () => {
    expect(isQuickUspDraft({
      type: 'bug', quick_intake: true, project: '客户A', project_id: '1',
    })).toBe(false);
  });

  it('USP 快速单（版本已选）→ 简化弹窗', () => {
    expect(isQuickUspDraft({
      type: 'bug', quick_intake: true, project: 'USP产品',
      usp_version: { id: 'usp_v2111', semver: 'v2.11.1' },
    })).toBe(true);
  });

  it('USP 快速单（版本待定）→ 简化弹窗', () => {
    expect(isQuickUspDraft({
      type: 'feature', quick_intake: true, project: 'USP产品',
      usp_version: null, usp_version_pending: true,
    })).toBe(true);
  });
});
