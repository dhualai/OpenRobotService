// AI 检视台账（后台「系统工具 → AI 检视台账」）
// 数据由 .github/ai-review/scripts/ledger.py 生成并推送入库；页面点击 ✅/❌ 会回写 PR 评论并落库。
import { createRequest } from './client';
import API_CONFIG from '@/config/api';

const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, 'AI 检视台账');

/** 后台入口与接口共用的权限码（常量放这里，避免入口页为拿常量加载整页） */
export const PERM_AI_REVIEW_LEDGER = 'frontend:admin:ai-review:show';

export type LedgerVerdict = 'adopt' | 'reject';

export interface LedgerItem {
  id: number;
  pr_number: number;
  item_index: number;
  level: string;
  location: string;
  line: number | null;
  desc: string;
  comment_id: number | null;
  comment_url: string | null;
  verdict: LedgerVerdict | null;
  verdict_source: string | null;
  verdict_by: string | null;
  verdict_at: string | null;
  verdict_reason: string | null;
}

export interface LedgerPR {
  pr: number;
  title: string;
  author: string;
  url: string;
  state: string;
  head_branch: string;
  created_at: string;
  merged_at: string | null;
  week_start: string;
  runs: number;
  sentinel: number;
  quick_triggered: boolean;
  deep_review: boolean;
  review_layer: string | null;
  comment_id: number | null;
  comment_url: string | null;
  report_sha: string | null;
  items: LedgerItem[];
}

export interface LedgerMetrics {
  prs: number;
  covered: number;
  coverage_rate: number | null;
  deep: number;
  items: number;
  quick_items: number;
  ai_items: number;
  judged: number;
  adopt: number;
  reject: number;
  pending: number;
  adopt_rate: number | null;
  gap_prs: number[];
}

export interface LedgerTrendPoint {
  week_start: string;
  prs: number;
  covered: number;
  deep: number;
  items: number;
  judged: number;
  adopt: number;
  reject: number;
  pending: number;
  adopt_rate: number | null;
}

export interface LedgerData {
  scope: 'week' | 'all';
  week_start: string | null;
  current_week_start: string;
  available_weeks: string[];
  metrics: LedgerMetrics;
  trend: LedgerTrendPoint[];
  prs: LedgerPR[];
  meta: {
    repo: string;
    updated_at: string | null;
    total_prs: number;
  };
}

export async function getAiReviewLedger(params: { week?: string; scope?: 'week' | 'all' }): Promise<LedgerData> {
  const query = new URLSearchParams();
  if (params.scope) query.set('scope', params.scope);
  if (params.week) query.set('week', params.week);
  const qs = query.toString();
  const res = await adminRequest<{ code: number; data: LedgerData }>(
    `/ai-review/ledger${qs ? `?${qs}` : ''}`, { skipCache: true });
  return res.data;
}

export async function setAiReviewVerdict(
  itemId: number,
  verdict: LedgerVerdict,
  reason = '',
): Promise<LedgerItem> {
  const res = await adminRequest<{ code: number; data: LedgerItem }>(
    `/ai-review/ledger/items/${itemId}/verdict`, {
      method: 'PUT',
      body: JSON.stringify({ verdict, reason }),
    });
  return res.data;
}
