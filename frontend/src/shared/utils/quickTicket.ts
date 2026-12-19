import type { TicketDraft } from '@/api/ai';
import { KB_DEPARTMENT_ID } from '@/shared/constants/kbDepartment';

/**
 * 快速提单的 USP产品 草稿 → 走简化确认弹窗（QuickTicketConfirmModal）。
 *
 * 只有「快速提单」且「关联了 USP 版本（含版本待定）」才走简化弹窗：
 * - 普通提单（无 quick_intake）→ 现有完整弹窗；
 * - 非 USP 快速单（quick_intake=true、无 usp_version）→ 现有完整弹窗（含协商阶段）；
 * - USP 快速单（版本已选 / 待定）→ 简化弹窗。
 */
export function isQuickUspDraft(draft?: TicketDraft | null): boolean {
  return !!draft?.quick_intake && (!!draft.usp_version || !!draft.usp_version_pending);
}

/** USP 能进基线的需求（requirement）/ 基线缺陷（fix）仅智能规划研究院成员可提。 */
export function canSubmitUspBaseline(departmentId?: string | null): boolean {
  return (departmentId || '').trim() === KB_DEPARTMENT_ID;
}
