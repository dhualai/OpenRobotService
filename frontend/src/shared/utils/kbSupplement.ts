/**
 * 知识补充单的可编辑状态（与后端 save_draft 的拦截口径对齐：仅 approved/reviewing 冻结）。
 * - ticketed：刚派单，还没保存草稿
 * - drafting：已保存过草稿（**电脑关机/刷新后必须仍可继续写**）
 * - merged：AI 已汇总，接单人仍可改
 * - rejected：审核驳回，可改后重提
 */
export const KB_SUPPLEMENT_EDITABLE_STATUSES = ['ticketed', 'drafting', 'merged', 'rejected'];

export function isKbSupplementEditable(
  status: string | null | undefined,
  canWrite: boolean | null | undefined,
  closed: boolean,
): boolean {
  return !!canWrite && !closed
    && KB_SUPPLEMENT_EDITABLE_STATUSES.includes(String(status || ''));
}

/**
 * 补充工单详情页是否展示「通过并入库 / 驳回」。
 * 只认后端按单算出的 can_review_ticket：提交后工单转到的审核人（提单人）且非原接单人；
 * 自己给自己派单时提单人=原接单人，后端会放行本人审核避免死局；
 * 不能只看全局 can_review（审核名单里的人被派单后不能自审）。
 */
export function canReviewKbSupplementTicket(
  me: { can_review_ticket?: boolean | null } | null | undefined,
  status: string | null | undefined,
  closed: boolean,
): boolean {
  return !!me?.can_review_ticket && status === 'reviewing' && !closed;
}
