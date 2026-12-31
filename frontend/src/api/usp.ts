import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';

export const USP_MEMBER_ROLES = ['负责人', '产品经理', '研发', '测试'] as const;
export const USP_DEVELOPMENT_ROLES = ['前端', '后端', '算法', '数据'] as const;
export type UspMemberRole = typeof USP_MEMBER_ROLES[number] | typeof USP_DEVELOPMENT_ROLES[number];

/** 该成员可默认加入的工单类型 */
export const DEFAULT_FOR_TASK_TYPES = ['requirement', 'fix'] as const;
export type DefaultForTaskType = typeof DEFAULT_FOR_TASK_TYPES[number];

/** USP 角色 → 工单业务角色 的映射（前端与后端保持一致） */
export const USP_ROLE_TO_TASK_ROLES: Record<UspMemberRole, readonly string[]> = {
  '负责人': ['产品经理'],
  '产品经理': ['产品经理'],
  '研发': ['开发'],
  '前端': ['开发'],
  '后端': ['开发'],
  '算法': ['开发'],
  '数据': ['开发'],
  '测试': ['测试'],
};

/** 工单角色 → 可以由哪些 USP 角色提供（用于 ParticipantRolesModal 的过滤提示） */
export const TASK_ROLE_FROM_USP_ROLES: Record<string, readonly UspMemberRole[]> = {
  '产品经理': ['负责人', '产品经理'],
  '开发': ['研发', ...USP_DEVELOPMENT_ROLES],
  '测试': ['测试'],
};

export type UspMemberBinding = { role: UspMemberRole; user_id: string; default_for?: DefaultForTaskType[] };
export type UspMember = UspMemberBinding & { name: string; username: string; default_for: DefaultForTaskType[] };
export type UspMembersResponse = { items: UspMember[]; can_edit: boolean };
export type UspDocumentsResponse = { document_ids: string[]; can_edit: boolean };
export type UspMemberOption = { id: string; name: string; username: string };
export type UspMemberOptions = { department_id: string | null; department_name: string | null; items: UspMemberOption[] };
export type UspVersion = { id: string; semver: string; tags?: string[]; tag?: string | null; published: boolean; status?: '历史' | '当前' | '计划中'; developmentStart?: string | null; releaseDate?: string | null };
export type UspVersions = { versions: UspVersion[]; tags: Record<string, { id: string; semver?: string } | null> };
export type UspReleaseReference = { path: string; date?: string; title?: string; version_id?: string };
export type UspManagedVersion = { version_id: string; status?: '历史' | '当前' | '计划中'; development_start?: string | null; release?: UspReleaseReference | null };
export type UspManagedVersions = { items: UspManagedVersion[]; current_version_id: string | null; next_planned_version_id?: string | null; next_refresh_at?: string; can_edit: boolean };
export type UspVersionSaved = UspManagedVersions & { version_id: string };
export type UspRelease = { id: string; semver: string; added?: string; fixed?: string; remark?: string };
export type UspChangeRecord = {
  sources: string[]; features: string[]; steps: string[]; history: string[]; evidence_refs?: string[];
  section: string; platform: string; name: string; condition: string; change: string; customer: string;
};

export type UspKnowledgeRelease = {
  evolution?: {
    analysis_id: string; analysis_revision: number; publication_id?: string; status: string; coverage: string;
    draft_revision?: string; has_draft?: boolean; can_review_published?: boolean;
    progress: { applied?: number; conflicts?: Record<string, string> }; required_actions: string[];
    sources: Record<string, string>; evidence?: Record<string, string>;
    original?: Record<string, { development: string; customer: string }>;
    history_changed?: boolean; exclusions?: { id: string; reason: string }[];
    items: { item_id: string; sources: string[]; name?: string; kind?: string; platform?: string; reason?: string;
      draft?: { name?: string; kind?: string; platform?: string; feature_id?: string | null; reason?: string; delta?: string } | null;
      feature_id?: string; candidates?: string[]; delta?: string; can_create: boolean }[];
    features: { feature_id: string; platform: string; name: string; scope: string }[];
  };
  release_task_id?: string; release_requires_both?: boolean; completed_release_task_id?: string;
  /** 当前绑定的已完成版本单。completed_release_task_id 仅用于本次完成事件。 */
  resolved_release_task_id?: string;
  version_id: string; content: string | null; path?: string; date?: string; title?: string; media_sigs?: Record<string, string>;
  tip?: string; revision?: string; can_edit?: boolean; updated_by?: string | null; updated_by_name?: string | null;
  updated_at?: string | null; public_notice?: string; sync_warning?: string; pending_content?: string | null;
  customer_content?: string | null; customer_draft_content?: string | null; customer_published_at?: string | null;
  draft_supported?: boolean; draft_content?: string | null; draft_tip?: string | null;
  previous_drafts?: { content: string; customer_content: string };
  review_items?: UspReviewItem[];
  generation_status?: 'pending' | 'running' | 'completed' | 'failed' | 'superseded' | null;
  published_at?: string | null;
  change_records?: UspChangeRecord[]; feature_changes?: UspReleaseFeatureChange[];
};
export type UspReleaseFeatureChange = {
  bullet: string; task_ids: string[]; feature_id?: string | null; related_feature_ids: string[];
  name: string; platform: string; change_type: string; scope_additions: string[];
};
export type UspReleaseUpdate = { customer_content?: string; publish_customer?: boolean; content: string; tip: string; revision: string; publish?: boolean; change_records?: UspChangeRecord[]; feature_changes?: UspReleaseFeatureChange[] };
export type UspReleaseHistoryItem = {
  customer_content?: string;
  id: string; parent_id?: string | null; content: string; tip: string; updated_by?: string | null;
  updated_by_name?: string | null; updated_at?: string | null; source?: string;
};
export type UspReleaseHistory = { items: UspReleaseHistoryItem[]; next_before?: string | null };
export type UspReleaseWorkOrder = { id: string; title: string; status: string };
export type UspReleaseSubtaskRelation = {
  kind: 'parent' | 'child' | 'predecessor' | 'successor' | 'duplicate';
  task_id: string;
};
export type UspReleaseSubtask = UspReleaseWorkOrder & {
  ticket_type: 'requirement' | 'bug' | 'fix';
  step_name?: string | null;
  assignee_name?: string | null;
  progress_percent?: number | null;
  relations?: UspReleaseSubtaskRelation[];
};
export type UspReviewItem = { source: string; outcome: string; reason: string };
export type UspReleaseDraft = { review_items?: UspReviewItem[]; customer_content?: string; content: string; task_ids: string[]; change_records?: UspChangeRecord[]; feature_changes?: UspReleaseFeatureChange[] };
export type UspReleaseTask = {
  version_id: string; can_generate: boolean; can_edit: boolean; message: string;
  subtasks?: UspReleaseSubtask[];
  steps: { id: string; step_name: string }[]; using_default_steps: boolean;
  product_manager: { id: string; name: string } | null;
  task: UspReleaseWorkOrder & {
    step_name: string | null; assignee_id?: string | null; assignee_name: string | null;
    subtasks: UspReleaseSubtask[];
  } | null;
};
export type UspRequirement = { id: string; title: string; status?: string };
export type UspGraphNode = {
  id: string; title: string; x: number; y: number; w?: number; h?: number;
  version?: string; band?: string; kind?: string; nested_board?: string | null;
};
export type UspGraphGroup = { id: string; title?: string; x: number; y: number; w: number; h: number; members?: string[] };
export type UspGraphEdge = { from: string; to: string; from_side?: string; to_side?: string; from_t?: number; to_t?: number };
export type UspGraph = {
  board: string; node_w: number; node_h: number; nodes: UspGraphNode[];
  groups: UspGraphGroup[]; edges: UspGraphEdge[];
  domains?: { id: string; title: string; rel_path: string }[];
};

export function uspPortalUrl(resource = 'usp'): string {
  return `${KB_PORTAL_URL.replace(/\/+$/, '')}/${resource.replace(/^\/+/, '')}`;
}

const docsRequest = createRequest(uspPortalUrl('api/v1/products/usp'), 'USP 智库');
const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, 'USP 产品');

export function fetchUspReleaseTask(versionId: string): Promise<UspReleaseTask> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release-task`, { skipCache: true });
}

export function triggerUspReleaseTask(versionId: string, stepId?: string): Promise<UspReleaseTask> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release-task`, {
    method: 'POST', ...(stepId ? { body: JSON.stringify({ step_id: stepId }) } : {}),
  });
}

export function fetchUspVersions(): Promise<UspVersions> {
  return docsRequest('/releases', { skipCache: true });
}

export function fetchUspManagedVersions(): Promise<UspManagedVersions> {
  return adminRequest('/usp/versions', { skipCache: true });
}

export function createUspVersion(versionId: string): Promise<UspVersionSaved> {
  return adminRequest('/usp/versions', { method: 'POST', body: JSON.stringify({ version_id: versionId }) });
}

export function skipUspCurrentVersion(currentId: string, nextId: string): Promise<UspVersionSaved> {
  return adminRequest(`/usp/versions/${encodeURIComponent(currentId)}/skip`, { method: 'POST', body: JSON.stringify({ version_id: nextId }) });
}

export function renameUspVersion(versionId: string, targetId: string, fallbackVersionId?: string): Promise<UspVersionSaved> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}`, {
    method: 'PATCH', body: JSON.stringify({ version_id: targetId, fallback_version_id: fallbackVersionId }),
  });
}

export function fetchUspRelease(versionId: string): Promise<UspRelease> {
  return docsRequest(`/releases/${encodeURIComponent(versionId)}`, { skipCache: true });
}

export function fetchReleaseGenerationStatus(versionId: string, taskId: string) {
  return adminRequest<{ status: UspKnowledgeRelease['generation_status'] }>(
    `/usp/versions/${encodeURIComponent(versionId)}/release/generation-status?task_id=${encodeURIComponent(taskId)}`,
    { skipCache: true },
  );
}

export function fetchUspKnowledgeRelease(versionId: string): Promise<UspKnowledgeRelease> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release`, { skipCache: true });
}

export function saveUspKnowledgeRelease(versionId: string, { content, tip, revision, publish, change_records, feature_changes, customer_content, publish_customer }: UspReleaseUpdate): Promise<UspKnowledgeRelease> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release`, {
    method: 'PUT', body: JSON.stringify({ content, tip, revision, publish, change_records, feature_changes, customer_content, publish_customer }),
  });
}

export function fetchUspReleaseHistory(versionId: string, { limit = 20, before }: { limit?: number; before?: string } = {}): Promise<UspReleaseHistory> {
  const query = `limit=${limit}${before ? `&before=${encodeURIComponent(before)}` : ''}`;
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release/history?${query}`, { skipCache: true });
}

export function fetchUspReleaseWorkOrders(query = ''): Promise<{ items: UspReleaseWorkOrder[] }> {
  return adminRequest(`/usp/release-work-orders?query=${encodeURIComponent(query)}`, { skipCache: true });
}

export function generateUspReleaseDraft(versionId: string, taskIds: string[]): Promise<UspReleaseDraft> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/release-draft`, {
    method: 'POST', body: JSON.stringify({ task_ids: taskIds }),
  });
}

export function fetchUspKnowledgeReleaseByPath(path: string): Promise<UspKnowledgeRelease | null> {
  return adminRequest(`/usp/knowledge-release?path=${encodeURIComponent(path)}`, { skipCache: true });
}

export function saveUspKnowledgeReleaseByPath(path: string, { content, revision }: Omit<UspReleaseUpdate, 'tip'>): Promise<UspKnowledgeRelease> {
  return adminRequest('/usp/knowledge-release', { method: 'PUT', body: JSON.stringify({ path, content, revision }) });
}

export async function fetchUspRequirements(): Promise<UspRequirement[]> {
  const response = await docsRequest<{ items: UspRequirement[] }>('/requirements', { skipCache: true });
  return response.items;
}

export function fetchUspGraph(board?: string): Promise<UspGraph> {
  return docsRequest(`/graph${board ? `?board=${encodeURIComponent(board)}` : ''}`, { skipCache: true });
}

export function fetchUspMembers(versionId: string, fallbackVersionId?: string): Promise<UspMembersResponse> {
  const query = fallbackVersionId ? `?fallback_version_id=${encodeURIComponent(fallbackVersionId)}` : '';
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/members${query}`, { skipCache: true });
}

export function fetchUspDocuments(versionId: string): Promise<UspDocumentsResponse> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/documents`, { skipCache: true });
}

export function saveUspDocuments(versionId: string, documentIds: string[]): Promise<UspDocumentsResponse> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/documents`, {
    method: 'PUT', body: JSON.stringify({ document_ids: documentIds }),
  });
}

export function fetchUspMemberOptions(): Promise<UspMemberOptions> {
  return adminRequest('/usp/member-options', { skipCache: true });
}

export function saveUspMembers(versionId: string, items: UspMemberBinding[]): Promise<UspMembersResponse> {
  return adminRequest(`/usp/versions/${encodeURIComponent(versionId)}/members`, {
    method: 'PUT',
    body: JSON.stringify({
      items: items.map(({ role, user_id, default_for }) => ({
        role, user_id, default_for: default_for ?? [],
      })),
    }),
  });
}

/** 查询某类工单的 USP 默认业务角色参与人（公开接口，所有登录用户可调用） */
export function fetchDefaultParticipants(
  taskType: string,
  uspVersion?: string,
): Promise<Record<string, string[]>> {
  const params = new URLSearchParams({ task_type: taskType });
  if (uspVersion) params.set('usp_version', uspVersion);
  return adminRequest(`/usp/default-participants?${params.toString()}`, { skipCache: true });
}

export function reviseReleaseItem(version: string, change: {
  analysis_id: string; analysis_revision: number; publication_id?: string; item_id: string;
  target?: 'draft' | 'published'; draft_revision?: string;
  decision: 'assign_existing' | 'create' | 'keep'; feature_id?: string; reason: string; name: string; platform: string;
}): Promise<UspKnowledgeRelease> {
  return adminRequest(`/usp/versions/${encodeURIComponent(version)}/release/attribution`, {
    method: 'POST', body: JSON.stringify(change),
  });
}

export function retryReleaseSync(version: string, publication: string): Promise<UspKnowledgeRelease> {
  return adminRequest(`/usp/versions/${encodeURIComponent(version)}/release/publications/${encodeURIComponent(publication)}/retry`,
    { method: 'POST' });
}
