import type { TicketDraft } from '@/api/ai';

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

/**
 * 工单详情页是否走 USP产品快速提单专属详情（UspQuickTicketView）。
 *
 * 必须同时满足 quick_intake + 版本元数据：
 * - 普通工单/其他项目快速单没有版本元数据 → 走普通详情；
 * - USP 每周自动生成的版本单（metadata 也带 usp_version，但没有 quick_intake）→ 走普通详情，
 *   不能被误判成快速提单。
 */
export function isUspQuickTicketMeta(meta?: Record<string, unknown> | null): boolean {
  if (!meta) return false;
  return !!meta.quick_intake && (!!meta.usp_version || !!meta.usp_version_pending);
}
