import { createRequest, type RequestOptions } from '@/api/client';
import API_CONFIG from '@/config/api';
import type { QuestionContent, ReadingArticle, PageResult, LearningReviewer } from './learning';

export interface LearningReviewTask {
  id: string; title: string; status: string; assigned_to: string | null; created_at: string;
  outcome: 'approved' | 'rejected' | 'canceled' | null; reason: string; can_review: boolean;
  merged_into?: string;
  reward_amount?: number;
}
export interface LearningReviewDetail extends LearningReviewTask {
  article_id?: string;
  revision: number; article_revision: number; stale: boolean; question: QuestionContent | null; article: ReviewArticle | null;
  questions?: ReviewQuestion[];
  reward?: { id: string; user_id: string; amount: number; status: string } | null;
}
export interface ReviewQuestion { id: string; revision: number; payload: QuestionContent }
export interface ReviewQuestionEdit { id?: string; revision?: number; content: QuestionContent }
export type ReviewArticle = Omit<ReadingArticle, 'key_points'> & { key_points: { id: string; text: string }[] };
export interface LearningReviewEdit {
  revision: number; article_revision: number; question?: QuestionContent; questions?: ReviewQuestionEdit[]; article?: ReviewArticle;
}
export const reviewQuestions = (detail: LearningReviewDetail): ReviewQuestion[] => detail.questions ?? (
  detail.question ? [{ id: '', revision: detail.revision, payload: detail.question }] : []);
const request = <Result>(path: string, options: RequestOptions = {}) =>
  createRequest(API_CONFIG.TASKS.BASE_URL, '学习审核')<Result>(`/learning/reviews${path}`, { skipCache: true, ...options });

export const listLearningReviews = (page = 1) => request<PageResult<LearningReviewTask>>(`?page=${page}`);
export const getLearningReview = (id: string) => request<LearningReviewDetail>(`/${encodeURIComponent(id)}`);
export const listLearningReviewAssignees = (id: string) => request<{ items: LearningReviewer[] }>(`/${encodeURIComponent(id)}/reviewers`);
export const reassignLearningReview = (id: string, revision: number, reviewerId: string) =>
  request<LearningReviewTask>(`/${encodeURIComponent(id)}/reassign`, { method: 'POST', body: JSON.stringify({ revision, reviewer_id: reviewerId }) });
export const editLearningReview = (id: string, body: LearningReviewEdit) =>
  request<LearningReviewDetail>(`/${encodeURIComponent(id)}/content`, { method: 'PUT', body: JSON.stringify(body) });
export const decideLearningReview = (id: string, body: {
  revision: number; action: 'approve' | 'reject'; verified: boolean; reason: string;
}) => request<LearningReviewDetail>(`/${encodeURIComponent(id)}/decision`, { method: 'POST', body: JSON.stringify(body) });
