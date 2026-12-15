import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

type Source = { source_id: string; source_type: string; original_status: string };
type Change = {
  change_id: string;
  version_id: string;
  change_type: string;
  summary: string;
  review_note: string;
  role: 'primary' | 'related';
  confirmed: boolean;
  can_approve?: boolean;
  review?: { decision: 'approved' | 'rejected'; reviewer: string; note: string; reviewed_at: string } | null;
  sources: Source[];
};

export type UspFeature = {
  feature_id: string;
  platform: string;
  name: string;
  scope: string;
  implementation_evidence?: string;
  changes: Change[];
};

export type FeatureCatalog = { items: UspFeature[]; can_edit: boolean; local_pilot: boolean };
export type FeatureSource = { id: number; type: string; number: string; title: string; status: string };
const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'USP 功能目录');
const base = '/usp/features';

export function loadUspFeaturePreview(): Promise<FeatureCatalog> {
  return request(base, { skipCache: true });
}

export function saveUspFeature(fields: Pick<UspFeature, 'feature_id' | 'name' | 'platform' | 'scope' | 'implementation_evidence'>, editing: boolean) {
  const { feature_id, ...body } = fields;
  return request(editing ? `${base}/${encodeURIComponent(feature_id)}` : base, {
    method: editing ? 'PATCH' : 'POST', body: JSON.stringify(editing ? body : fields),
  });
}

export function loadFeatureSources(versionId: string): Promise<{ items: FeatureSource[] }> {
  return request(`${base}/sources?version_id=${encodeURIComponent(versionId)}`, { skipCache: true });
}

export function createFeatureChange(body: {
  feature_id: string; version_id: string; change_type: string; summary: string;
  source_ids: number[]; related_feature_ids: string[];
}) {
  return request(`${base}/changes`, { method: 'POST', body: JSON.stringify(body) });
}

export function reviewFeatureChange(changeId: string, decision: 'approved' | 'rejected', note: string) {
  return request(`${base}/changes/${encodeURIComponent(changeId)}/review`, {
    method: 'POST', body: JSON.stringify({ decision, note }),
  });
}
