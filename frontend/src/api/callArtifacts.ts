import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

export interface ChatArtifact {
  id: string;
  name: string;
  content_type: string;
  size: number;
  sha256: string;
  skill: string;
  source_sha256?: string;
  landmark_count?: number;
}

const request = createRequest(`${API_CONFIG.CALL.BASE_URL}/artifacts`, '摇人吧文件');

export function parseChatArtifacts(value: unknown): ChatArtifact[] | null {
  if (!Array.isArray(value)) return null;
  const items = value.filter((item): item is ChatArtifact => {
    if (!item || typeof item !== 'object') return false;
    const candidate = item as Partial<ChatArtifact>;
    return typeof candidate.id === 'string'
      && typeof candidate.name === 'string'
      && typeof candidate.size === 'number'
      && typeof candidate.skill === 'string';
  });
  return items.length ? items : null;
}

export async function downloadCallArtifact(messageId: string, artifact: ChatArtifact): Promise<void> {
  const data = await request<ArrayBuffer>(
    `/${encodeURIComponent(messageId)}/${encodeURIComponent(artifact.id)}`,
    { skipCache: true, responseType: 'arrayBuffer' },
  );
  const blob = new Blob([data], { type: artifact.content_type || 'application/json' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = artifact.name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}
