import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

export type UspReleaseCounts = { total: number; requirement: number; bug: number };
export type UspReleaseVersionSummary = {
  version_id: string;
  release_date: string;
  counts: UspReleaseCounts;
  platforms: Record<string, number>;
  generated: boolean;
};
export type UspReleaseSourceItem = {
  id: number;
  product: string;
  source_system: string;
  version_id: string;
  release_date: string;
  source_type: 'requirement' | 'bug' | string;
  source_id: string;
  source_title: string;
  source_status: string;
  severity: string;
  raw_module_label: string;
  module: string;
  platform_code: string;
  platform_name: string;
  modifiers: string;
  db_adapter: string;
  deploy_env: string;
  fixed_version: string;
  found_version: string;
  introduced_version: string;
  affected_versions: string;
  introduced_evidence: string;
  raw_line: string;
  source_section: string;
  section: string;
  source_file: string;
};
export type UspReleaseItem = {
  id: number;
  version_id: string;
  release_date: string;
  section: string;
  title: string;
  summary: string;
  platform_code: string;
  platform_name: string;
  module: string;
  source_type: string;
  source_id: string;
  change_type: string;
  review_status: string;
};
export type UspReleaseDocument = {
  version_id: string;
  content: string;
  tip: string;
  revision: string;
  source: string;
  updated_by: string;
  updated_at: string;
};
export type UspReleaseDetail = {
  version_id: string;
  release_date: string;
  summary: { counts: UspReleaseCounts; platforms: Record<string, number> };
  sources: UspReleaseSourceItem[];
  items: UspReleaseItem[];
  document: UspReleaseDocument | null;
  can_edit: boolean;
  can_view_sources: boolean;
};
export type UspReleaseSourcePatch = Partial<Pick<UspReleaseSourceItem,
  'fixed_version' | 'found_version' | 'introduced_version' | 'affected_versions' |
  'introduced_evidence'>>;

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'USP Release');

export type PublishedRelease = { version_id: string; content: string; release_date: string };

export function fetchPublishedReleases(): Promise<{ items: PublishedRelease[] }> {
  return request('/usp-release/overview', { skipCache: true });
}

export function fetchUspReleaseVersions(): Promise<{ items: UspReleaseVersionSummary[]; can_edit: boolean }> {
  return request('/usp-release/versions', { skipCache: true });
}

export function fetchUspReleaseDetail(versionId: string): Promise<UspReleaseDetail> {
  return request(`/usp-release/versions/${encodeURIComponent(versionId)}`, { skipCache: true });
}


export type UspReleaseContentPatch = { content?: string; tip?: string };

export function saveUspReleaseContent(versionId: string, patch: UspReleaseContentPatch): Promise<{ version_id: string; document: UspReleaseDocument; can_edit: boolean }> {
  return request(`/usp-release/versions/${encodeURIComponent(versionId)}/content`, {
    method: 'PUT',
    body: JSON.stringify(patch),
  });
}

export function updateUspReleaseSourceItem(itemId: number, patch: UspReleaseSourcePatch): Promise<UspReleaseSourceItem> {
  return request(`/usp-release/source-items/${itemId}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}
