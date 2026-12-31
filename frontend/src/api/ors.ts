import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';
import type { UspVersionSaved } from './usp';

const portalUrl = (resource = 'ors') => `${KB_PORTAL_URL.replace(/\/+$/, '')}/${resource.replace(/^\/+/, '')}`;
const docsRequest = createRequest(portalUrl('api/v1/products/ors'), 'ORS 智库');
const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, 'ORS 服务号');
const versionPath = (versionId: string) => `/ors/versions/${encodeURIComponent(versionId)}`;

export const orsProductApi: Omit<
  typeof import('./usp'),
  | 'reviseReleaseItem'
  | 'retryReleaseSync'
  | 'fetchReleaseGenerationStatus'
  | 'USP_MEMBER_ROLES'
  | 'USP_DEVELOPMENT_ROLES'
  | 'DEFAULT_FOR_TASK_TYPES'
  | 'USP_ROLE_TO_TASK_ROLES'
  | 'TASK_ROLE_FROM_USP_ROLES'
  | 'fetchDefaultParticipants'
  | 'skipUspCurrentVersion'
> = {
  uspPortalUrl: portalUrl,
  fetchUspVersions: async () => ({ versions: [], tags: {} }),
  fetchUspManagedVersions: () => adminRequest('/ors/versions', { skipCache: true }),
  createUspVersion: (versionId) => adminRequest('/ors/versions', { method: 'POST', body: JSON.stringify({ version_id: versionId }) }),
  renameUspVersion: (versionId, targetId) => adminRequest(versionPath(versionId), { method: 'PATCH', body: JSON.stringify({ version_id: targetId }) }),
  fetchUspRelease: (versionId) => docsRequest(`/releases/${encodeURIComponent(versionId)}`, { skipCache: true }),
  fetchUspKnowledgeRelease: (versionId) => adminRequest(`${versionPath(versionId)}/release`, { skipCache: true }),
  saveUspKnowledgeRelease: (versionId, { content, tip, revision }) => adminRequest(`${versionPath(versionId)}/release`, { method: 'PUT', body: JSON.stringify({ content, tip, revision }) }),
  fetchUspReleaseHistory: (versionId, { limit = 20, before } = {}) => adminRequest(`${versionPath(versionId)}/release/history?limit=${limit}${before ? `&before=${encodeURIComponent(before)}` : ''}`, { skipCache: true }),
  fetchUspReleaseTask: (versionId) => adminRequest(`${versionPath(versionId)}/release-task`, { skipCache: true }),
  triggerUspReleaseTask: (versionId, stepId) => adminRequest(`${versionPath(versionId)}/release-task`, { method: 'POST', ...(stepId ? { body: JSON.stringify({ step_id: stepId }) } : {}) }),
  fetchUspReleaseWorkOrders: (query = '') => adminRequest(`/ors/release-work-orders?query=${encodeURIComponent(query)}`, { skipCache: true }),
  generateUspReleaseDraft: (versionId, taskIds) => adminRequest(`${versionPath(versionId)}/release-draft`, { method: 'POST', body: JSON.stringify({ task_ids: taskIds }) }),
  fetchUspKnowledgeReleaseByPath: (path) => adminRequest(`/ors/knowledge-release?path=${encodeURIComponent(path)}`, { skipCache: true }),
  saveUspKnowledgeReleaseByPath: (path, { content, revision }) => adminRequest('/ors/knowledge-release', { method: 'PUT', body: JSON.stringify({ path, content, revision }) }),
  fetchUspRequirements: async () => (await docsRequest<{ items: { id: string; title: string; status?: string }[] }>('/requirements', { skipCache: true })).items,
  fetchUspGraph: (board) => docsRequest(`/graph${board ? `?board=${encodeURIComponent(board)}` : ''}`, { skipCache: true }),
  fetchUspMembers: (versionId) => adminRequest(`${versionPath(versionId)}/members`, { skipCache: true }),
  fetchUspDocuments: (versionId) => adminRequest(`${versionPath(versionId)}/documents`, { skipCache: true }),
  saveUspDocuments: (versionId, documentIds) => adminRequest(`${versionPath(versionId)}/documents`, { method: 'PUT', body: JSON.stringify({ document_ids: documentIds }) }),
  fetchUspMemberOptions: () => adminRequest('/ors/member-options', { skipCache: true }),
  saveUspMembers: (versionId, items) => adminRequest(`${versionPath(versionId)}/members`, { method: 'PUT', body: JSON.stringify({ items: items.map(({ role, user_id }) => ({ role, user_id })) }) }),
};

export function setOrsCurrentVersion(versionId: string): Promise<UspVersionSaved> {
  return adminRequest(`${versionPath(versionId)}/current`, { method: 'PUT' });
}
