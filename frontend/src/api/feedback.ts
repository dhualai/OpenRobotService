/**
 * AI 回答反馈 API（1203 v1）
 *
 * 用户侧（服务号「我要摇人」）：/api/call/feedback
 *   配置（开关/展示概率）、提交反馈、上传截图
 * 工作台：/api/admin/ai-feedbacks
 *   列表 / 处理状态 / 采纳为知识补充
 */
import { createRequest, getToken } from '@/api/client';
import API_CONFIG from '@/config/api';

const callRequest = createRequest(API_CONFIG.CALL.BASE_URL, '回答反馈');
const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, '问答反馈');

export type FeedbackReason = 'unsolved' | 'wrong' | 'incomplete' | 'other';

/** 回答下方 👍/👎 的态度（1204） */
export type ReactionSentiment = 'like' | 'dislike';

export interface FeedbackConfig {
  enabled: boolean;
  rate: number;
}

export interface FeedbackSubmitBody {
  conversation_id?: number | null;
  message_id?: number | null;
  session_id?: string;
  question?: string;
  answer_excerpt?: string;
  sources?: Array<{ title?: string; url?: string }>;
  /** 前几轮对话快照（当前回答之前最近 6 条，各截 300 字） */
  dialog_context?: Array<{ role: string; content: string }>;
  reason: FeedbackReason;
  content?: string;
  images?: string[];
}

export interface AdminFeedback {
  id: string;
  conversation_id: number | null;
  message_id: number | null;
  session_id: string;
  user_id: string;
  username: string;
  user_name: string;
  question: string;
  answer_excerpt: string;
  sources: Array<{ title?: string; url?: string }>;
  /** 前几轮对话快照（老数据为空数组） */
  dialog_context: Array<{ role: string; content: string }>;
  reason: FeedbackReason;
  reason_label: string;
  content: string;
  images: string[];
  status: 'pending' | 'accepted' | 'rejected';
  supplement_question_id: string;
  reward_cents: number;
  review_comment: string;
  created_at: string | null;
  reviewed_at: string | null;
}

export interface AdminFeedbackList {
  items: AdminFeedback[];
  counts: Record<'pending' | 'accepted' | 'rejected', number>;
  total: number;
}

export async function fetchFeedbackConfig(): Promise<FeedbackConfig> {
  const r = await callRequest<{ code: number; data: FeedbackConfig }>(
    '/feedback/config', { skipCache: true });
  return r?.data ?? { enabled: false, rate: 0 };
}

export async function submitAnswerFeedback(
  body: FeedbackSubmitBody,
): Promise<{ id: string; duplicated: boolean }> {
  const r = await callRequest<{ code: number; data: { id: string; duplicated: boolean } }>(
    '/feedback', { method: 'POST', body: JSON.stringify(body) });
  return r.data;
}

/** 记录 👍/👎（sentiment='' 表示取消）。返回服务端实际状态（已有详细反馈时点赞会被回正为 dislike）。 */
export async function submitReaction(body: {
  message_id: number;
  conversation_id?: number | null;
  session_id?: string;
  sentiment: ReactionSentiment | '';
  answer_excerpt?: string;
}): Promise<{ message_id: number; sentiment: ReactionSentiment | null } | null> {
  try {
    const r = await callRequest<{
      code: number;
      data: { message_id: number; sentiment: ReactionSentiment | null };
    }>('/feedback/reaction', { method: 'POST', body: JSON.stringify(body) });
    return r.data;
  } catch {
    return null; // 态度记录失败不阻断对话
  }
}

/** 拉取当前会话下我对各条回答的 👍/👎 状态（切会话/刷新后回填高亮）。 */
export async function fetchMyReactions(
  conversationId: number,
): Promise<Record<string, ReactionSentiment>> {
  try {
    const r = await callRequest<{
      code: number;
      data: { reactions: Record<string, ReactionSentiment> };
    }>(`/feedback/reactions?conversation_id=${conversationId}`, { skipCache: true });
    return r?.data?.reactions ?? {};
  } catch {
    return {};
  }
}

/** 反馈截图上传（≤5MB），返回可直接展示的 URL（/api/call/files/...） */
export async function uploadFeedbackImage(file: File): Promise<string> {
  const token = getToken();
  const fd = new FormData();
  fd.append('file', file);
  const resp = await fetch(`${API_CONFIG.CALL.BASE_URL}/feedback/images`, {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    body: fd,
  });
  if (!resp.ok) throw new Error(`上传失败 HTTP ${resp.status}`);
  const data = await resp.json().catch(() => null);
  if (!data || data.code !== 0 || !data?.data?.url) {
    throw new Error(data?.detail || data?.message || '上传失败');
  }
  return data.data.url as string;
}

export async function fetchAdminFeedbacks(status = '', limit = 50, offset = 0): Promise<AdminFeedbackList> {
  const qs = new URLSearchParams();
  if (status) qs.set('status', status);
  qs.set('limit', String(limit));
  qs.set('offset', String(offset));
  const r = await adminRequest<{ code: number; data: AdminFeedbackList }>(
    `/ai-feedbacks?${qs.toString()}`, { skipCache: true });
  return r.data;
}

export async function setFeedbackStatus(
  id: string, status: 'pending' | 'accepted' | 'rejected', comment = '',
): Promise<AdminFeedback> {
  const r = await adminRequest<{ code: number; data: AdminFeedback }>(
    `/ai-feedbacks/${id}/status`,
    { method: 'POST', body: JSON.stringify({ status, comment }) });
  return r.data;
}

export async function feedbackToSupplement(id: string): Promise<{ question_id: string; created: boolean }> {
  const r = await adminRequest<{ code: number; data: { question_id: string; created: boolean } }>(
    `/ai-feedbacks/${id}/to-supplement`, { method: 'POST' });
  return r.data;
}
