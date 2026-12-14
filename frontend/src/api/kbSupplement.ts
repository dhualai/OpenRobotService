// 知识补充（ORS-1159）—— 后台「知识库 → 待补充」。
// 数据链：工作台把 AI 归纳的知识点推过来 → 部门多人补答案 → AI 汇总 → 审核 → 入库。

import { createRequest } from '@/api/client';
import { getUsers } from '@/api/users';
import API_CONFIG from '@/config/api';

const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');
const aiRequest = createRequest(API_CONFIG.AI.BASE_URL, 'AI');
const callRequest = createRequest(API_CONFIG.CALL.BASE_URL, '知识补充');

export type SupplementStatus =
  | 'open'
  | 'submitted'
  | 'ticketed'
  | 'drafting'
  | 'merged'
  | 'reviewing'
  | 'approved'
  | 'rejected';

export interface SupplementQuestion {
  id: string;
  week_date: string;
  env: string;
  title: string;
  description: string;
  qtype: string;
  hit_count: number;
  status: SupplementStatus;
  /** gap=漏斗缺口知识点；user=用户自助投稿 */
  source?: 'gap' | 'user';
  submitter_id?: string;
  submitter_name?: string;
  feedback_id?: string;
  usp_version?: string;
  similar_hits?: string;
  duplicate_ack?: boolean;
  created_at?: string | null;
  /** 提单制：关联的补充工单（ticket_no 为专属号，界面显示「知识补充 #n」） */
  ticket_id?: number | null;
  ticket_no?: number | null;
  assignee_id?: string;
  assignee_name?: string;
  /** 在途工单的截止时间（详情接口返回；管理员可改期） */
  ticket_deadline_at?: string | null;
  /** 在途工单的实时接单人（自动派单派到人后即可见；后端会顺带回填快照） */
  ticket_assignee_id?: string | null;
  ticket_assignee_name?: string | null;
  /** 最近一次审核意见（驳回原因） */
  review_comment?: string;
  /** 奖励（分）：提单时选定，审核通过后发给接单人 */
  reward_cents?: number;
  pushed_at?: string | null;
  updated_at?: string | null;
  draft_count?: number;
}

export interface SupplementDraft {
  id: number;
  question_id: string;
  author_id: string;
  author_name: string;
  content_md: string;
  media?: string;
  is_merged: boolean;
  updated_at?: string | null;
}

export interface SupplementMe {
  can_write: boolean;
  can_review: boolean;
  /** 能否发起补充工单（知识库管理员） */
  can_ticket?: boolean;
  user_id: string;
  name: string;
}

export async function fetchSupplementList(params: {
  status?: string;
  qtype?: string;
  q?: string;
  source?: string;
} = {}): Promise<{ data: SupplementQuestion[]; summary: Record<string, number>; me?: SupplementMe } | null> {
  try {
    const qs = new URLSearchParams();
    if (params.status) qs.set('status', params.status);
    if (params.qtype) qs.set('qtype', params.qtype);
    if (params.q) qs.set('q', params.q);
    if (params.source) qs.set('source', params.source);
    const res = await adminRequest<{
      code: number;
      data: SupplementQuestion[];
      summary: Record<string, number>;
      me?: SupplementMe;
    }>(`/kb/supplement-questions${qs.toString() ? `?${qs}` : ''}`);
    return res.code === 0 ? { data: res.data, summary: res.summary, me: res.me } : null;
  } catch {
    return null;
  }
}

export async function fetchSupplementDetail(
  id: string,
): Promise<{ data: SupplementQuestion; drafts: SupplementDraft[]; me: SupplementMe } | null> {
  try {
    const res = await adminRequest<{
      code: number;
      data: SupplementQuestion;
      drafts: SupplementDraft[];
      me: SupplementMe;
    }>(`/kb/supplement-questions/${encodeURIComponent(id)}`);
    return res.code === 0 ? { data: res.data, drafts: res.drafts, me: res.me } : null;
  } catch {
    return null;
  }
}

export async function saveSupplementDraft(id: string, contentMd: string): Promise<void> {
  await adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/drafts`, {
    method: 'POST',
    body: JSON.stringify({ content_md: contentMd }),
  });
}

export async function mergeSupplementDrafts(id: string): Promise<string> {
  const res = await adminRequest<{ code: number; content_md: string }>(
    `/kb/supplement-questions/${encodeURIComponent(id)}/merge`,
    { method: 'POST' },
  );
  return res.content_md || '';
}

/** 把知识点转成补充工单。assignee 传空串 = 走自动派单；已有在途单会原样返回。
 *  deadlineAt：UTC ISO 字符串（按接单人时间可调）；不传则后端默认 7 天后。 */
export async function createSupplementTicket(
  id: string,
  assignee: string,
  rewardCents = 0,
  deadlineAt?: string,
): Promise<{
  created: boolean; ticket_id: number; ticket_no: number; assignee_name: string;
  reward_cents?: number; assign_mode?: 'auto' | 'manual';
}> {
  const res = await adminRequest<{
    code: number; created: boolean; ticket_id: number; ticket_no: number; assignee_name: string;
    reward_cents?: number; assign_mode?: 'auto' | 'manual';
  }>(`/kb/supplement-questions/${encodeURIComponent(id)}/ticket`, {
    method: 'POST',
    body: JSON.stringify({ assignee, reward_cents: rewardCents, deadline_at: deadlineAt ?? undefined }),
  });
  return res;
}

/** 接单人退回：原因必填，工单关闭、知识点回「待补充」。 */
export async function returnSupplementTicket(id: string, reason: string): Promise<void> {
  await adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/return`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });
}

/** 知识库管理员撤回在途补充工单：工单关闭、知识点回「待补充」 */
export async function revokeSupplementTicket(id: string): Promise<void> {
  await adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/revoke`, {
    method: 'POST',
  });
}

/** 知识库管理员修改在途补充工单的截止时间（UTC ISO） */
export async function updateSupplementDeadline(
  id: string,
  deadlineAt: string,
): Promise<{ deadline_at: string }> {
  const res = await adminRequest<{ code: number; deadline_at: string }>(
    `/kb/supplement-questions/${encodeURIComponent(id)}/deadline`,
    { method: 'POST', body: JSON.stringify({ deadline_at: deadlineAt }) },
  );
  return res;
}

export async function submitSupplementReview(id: string): Promise<void> {
  await adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/submit-review`, {
    method: 'POST',
  });
}

/** 知识补充答案编辑器「上传文档」：docx/pdf/txt/md → Markdown（原件留底到附件桶）。
 *  AI 服务端转换：docx 走 pandoc（内嵌图片一并落桶），pdf 抽文本。 */
export interface ConvertedDocument {
  filename: string;
  markdown: string;
  chars: number;
  images: number;
  truncated: boolean;
  /** 原件在附件桶的 object_path；空 = 留底失败（正文仍可用） */
  object_path: string;
}

export async function convertSupplementDocument(file: File): Promise<ConvertedDocument> {
  const fd = new FormData();
  fd.append('file', file);
  const res = await aiRequest<{ code: number; data: ConvertedDocument }>(
    '/kb/convert-document',
    { method: 'POST', body: fd, timeout: 180_000 },
  );
  return res.data;
}

export async function approveSupplement(
  id: string,
  rewardCents?: number,
): Promise<{ file?: string; ingested?: boolean }> {
  // 后端会落盘 + 下载外链图 + 调 AI 增量入库，秒级到十几秒；放宽到 120s 防止客户端先超时
  return adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/approve`, {
    method: 'POST',
    body: rewardCents === undefined ? undefined : JSON.stringify({ reward_cents: rewardCents }),
    timeout: 120_000,
  });
}

export async function rejectSupplement(id: string, reason: string): Promise<void> {
  await adminRequest(`/kb/supplement-questions/${encodeURIComponent(id)}/reject`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });
}

export interface SimpleUser {
  id: string;
  username: string;
  name?: string | null;
  department?: string | null;
}

/** 可被指派的用户（在职），供「提补充工单」选接单人用。
 *  走系统任务的 assignable-users（登录即可、字段最小化），不用受权限管控的 admin 用户表接口。 */
export async function fetchAssignableUsers(): Promise<SimpleUser[]> {
  try {
    return await getUsers(0, 1000);
  } catch {
    return [];
  }
}

export const SUPPLEMENT_STATUS_LABEL: Record<SupplementStatus, string> = {
  open: '待补充',
  submitted: '待审核',
  ticketed: '已提工单',
  drafting: '补充中',
  merged: '已汇总',
  reviewing: '待审核',
  approved: '已入库',
  rejected: '已驳回',
};

export const SUPPLEMENT_STATUS_TONE: Record<SupplementStatus, string> = {
  open: '#64748b',
  submitted: '#d97706',
  ticketed: '#0e7490',
  drafting: '#2563eb',
  merged: '#7c3aed',
  reviewing: '#d97706',
  approved: '#16a34a',
  rejected: '#dc2626',
};

// ───────────────────────── 用户自助补充（ORS-1332） ─────────────────────────

export interface SimilarKnowledgeItem {
  kind: 'kb' | 'supplement';
  id: string;
  title: string;
  snippet?: string;
  score: number;
  status?: string;
  source?: string;
  source_file?: string;
  usp_version?: string;
  submitter_name?: string;
}

export interface SimilarKnowledgeResult {
  items: SimilarKnowledgeItem[];
  high_similarity: boolean;
  threshold: number;
}

export async function fetchSimilarKnowledge(q: string, topK = 3): Promise<SimilarKnowledgeResult> {
  const qs = new URLSearchParams({ q, top_k: String(topK) });
  const res = await callRequest<{ code: number; data: SimilarKnowledgeResult }>(`/kb/similar?${qs}`, { skipCache: true });
  return res.data;
}

export interface AnswerPreviewResult {
  answer: string;
  sources: Array<{ title?: string; source_file?: string; score?: number }>;
  has_knowledge: boolean;
  degraded?: boolean;
}

export async function fetchAnswerPreview(q: string): Promise<AnswerPreviewResult> {
  const res = await callRequest<{ code: number; data: AnswerPreviewResult }>('/kb/answer-preview', {
    method: 'POST',
    body: JSON.stringify({ q }),
    timeout: 45_000,
  });
  return res.data;
}

export interface KnowledgeSubmitPayload {
  title: string;
  content: string;
  related_usp?: boolean;
  usp_version?: string | null;
  duplicate_ack?: boolean;
  feedback_id?: string | null;
}

export async function submitKnowledge(
  payload: KnowledgeSubmitPayload,
): Promise<{ id: string; status: string; resubmitted?: boolean }> {
  const res = await callRequest<{ code: number; data: { id: string; status: string; resubmitted?: boolean } }>(
    '/kb/supplements',
    { method: 'POST', body: JSON.stringify(payload) },
  );
  return res.data;
}

export interface MyKnowledgeItem {
  id: string;
  title: string;
  status: SupplementStatus;
  usp_version: string;
  review_comment: string;
  reward_cents: number;
  created_at: string;
  updated_at: string;
  reward: { amount: number; status: string };
  content?: string;
  related_usp?: boolean;
}

export async function fetchMyKnowledgeList(params: {
  status?: string;
  page?: number;
  page_size?: number;
} = {}): Promise<{ items: MyKnowledgeItem[]; total: number; page: number; page_size: number }> {
  const qs = new URLSearchParams();
  if (params.status) qs.set('status', params.status);
  if (params.page) qs.set('page', String(params.page));
  if (params.page_size) qs.set('page_size', String(params.page_size));
  const res = await callRequest<{ code: number; data: { items: MyKnowledgeItem[]; total: number; page: number; page_size: number } }>(
    `/kb/supplements/mine${qs.toString() ? `?${qs}` : ''}`,
    { skipCache: true },
  );
  return res.data;
}

export async function fetchMyKnowledgeDetail(id: string): Promise<MyKnowledgeItem> {
  const res = await callRequest<{ code: number; data: MyKnowledgeItem }>(
    `/kb/supplements/${encodeURIComponent(id)}`,
    { skipCache: true },
  );
  return res.data;
}

export async function updateMyKnowledge(
  id: string,
  payload: { content: string; related_usp?: boolean; usp_version?: string | null; duplicate_ack?: boolean },
): Promise<{ id: string; status: string }> {
  const res = await callRequest<{ code: number; data: { id: string; status: string } }>(
    `/kb/supplements/${encodeURIComponent(id)}`,
    { method: 'PUT', body: JSON.stringify(payload) },
  );
  return res.data;
}
