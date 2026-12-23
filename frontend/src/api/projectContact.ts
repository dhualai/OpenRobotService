import { clearCache, createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

export interface ProjectContact {
  contact_person?: string | null;
  contact_person_id?: string | null;
}

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');

export async function saveProjectContact(projectId: string, userId: string): Promise<ProjectContact> {
  const saved = await request<ProjectContact>(`/projects/${encodeURIComponent(projectId)}`, {
    method: 'PUT', body: JSON.stringify({ manual_contact_person_id: userId }),
  });
  clearCache();
  return saved;
}
