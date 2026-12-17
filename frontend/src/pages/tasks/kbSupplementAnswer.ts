/**
 * 知识补充工单详情里「该展示哪份答案」的口径。
 *
 * 背景（ORS-1332）：提交审核后工单会转给提单人（知识库管理员）审核。
 * 管理员通常也带 can_write（admin 直通），旧逻辑只有在 can_write=false 时才
 * 回退展示接单人的草稿，导致审核人点进来看到的是空编辑器。
 *
 * 口径与后端 approve 一致：AI 汇总稿优先，其次最新的接单人草稿。
 * 但处于可编辑状态（待填写/补充中/已驳回）且确有填写权时，只认自己的草稿，
 * 避免把别人的内容预填进自己的编辑器、保存后覆盖成自己的草稿。
 */
import { isKbSupplementEditable } from '@/shared/utils/kbSupplement';

export interface SupplementDraftLike {
  author_id: string;
  author_name?: string | null;
  content_md?: string | null;
  is_merged?: boolean | null;
  updated_at?: string | null;
}

export interface SupplementAnswerView {
  content: string;
  /** 展示内容的作者（汇总稿为「AI 汇总」），供审核人识别是谁写的 */
  authorName: string;
  editable: boolean;
}

export function pickSupplementAnswer(params: {
  drafts: SupplementDraftLike[];
  status: string | null | undefined;
  canWrite: boolean | null | undefined;
  closed: boolean;
  meUserId?: string | null;
}): SupplementAnswerView {
  const { drafts, status, canWrite, closed, meUserId } = params;
  const editable = isKbSupplementEditable(status, canWrite, closed);

  const sorted = [...drafts].sort((a, b) => {
    if (!!a.is_merged !== !!b.is_merged) return a.is_merged ? -1 : 1;
    return String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
  });

  if (editable) {
    const mine = meUserId
      ? sorted.find((d) => !d.is_merged && d.author_id === meUserId)
      : undefined;
    return {
      content: mine?.content_md || '',
      authorName: mine?.author_name || '',
      editable: true,
    };
  }

  // 只读（审核中/已入库/已关闭）或没有填写权：展示即将审核/已入库的那一份。
  const effective = sorted[0];
  return {
    content: effective?.content_md || '',
    authorName: effective?.author_name || '',
    editable: false,
  };
}
