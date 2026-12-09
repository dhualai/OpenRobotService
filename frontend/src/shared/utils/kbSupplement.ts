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
