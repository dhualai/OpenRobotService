import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';

export type DocumentKind = 'technical' | 'test';
export type DocumentProduct = 'usp' | 'ors';
export type TopologyDocumentReference = { type: 'requirement' | 'module'; id: string };
export type TopologyDocumentOption = TopologyDocumentReference & { title: string };
export type TopologyLinksResult = { items: TopologyDocumentReference[]; revision: string };
export type DocumentSource = { id: string; filename: string; uploaded_at: string; uploaded_by: string; uploaded_by_name: string };
export type ProductDocument = {
  id: string; kind: DocumentKind; title: string; content: string; revision: string;
  source: DocumentSource | null; created_at: string; updated_at: string; updated_by: string; updated_by_name: string;
};
export type DocumentBody = { kind: DocumentKind; title: string; content: string; source_id?: string | null; revision?: string };
export type DocumentImport = { title: string; content: string; source: DocumentSource };
export type ProductDocuments = {
  items: ProductDocument[]; can_edit: boolean;
  topology_links?: Record<DocumentKind, TopologyDocumentReference[]>;
  topology_revisions?: Record<DocumentKind, string>;
};

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '产品版本文档');
const topologyRequest = createRequest(`${KB_PORTAL_URL.replace(/\/+$/, '')}/api/v1/products`, '拓扑平台文档');
const base = (product: DocumentProduct, versionId: string) => `/${product}/versions/${encodeURIComponent(versionId)}/managed-documents`;

type TopologyGraph = {
  board?: string;
  nodes: { id: string; title: string; kind?: string; nested_board?: string | null }[];
  groups?: { id: string; title?: string; kind?: string; linked?: boolean }[];
  domains?: { rel_path: string }[];
};

export async function fetchTopologyDocuments(product: DocumentProduct): Promise<TopologyDocumentOption[]> {
  const [requirements, root] = await Promise.all([
    topologyRequest<{ items: { id: string; title: string }[] }>(`/${product}/requirements`, { skipCache: true }),
    topologyRequest<TopologyGraph>(`/${product}/graph`, { skipCache: true }),
  ]);
  const options = new Map<string, TopologyDocumentOption>();
  const add = (type: TopologyDocumentReference['type'], item: { id: string; title: string }) => {
    options.set(`${type}:${item.id}`, { type, id: item.id, title: item.title });
  };
  requirements.items.forEach((item) => add('requirement', item));
  const visited = new Set<string>();
  const pending: string[] = [];
  const groups = new Map<string, { id: string; title: string }>();
  const isDocument = (kind?: string) => !['product_release', 'product_hub', 'metrics'].includes(kind || '');
  const collect = (graph: TopologyGraph) => {
    if (graph.board) visited.add(graph.board);
    graph.domains?.forEach(({ rel_path }) => { if (rel_path) pending.push(rel_path); });
    graph.nodes.forEach((node) => {
      if (isDocument(node.kind)) add('module', node);
      if (node.nested_board) pending.push(node.nested_board);
    });
    graph.groups?.forEach((group) => {
      if (group.linked && isDocument(group.kind)) groups.set(group.id, { id: group.id, title: group.title || group.id });
    });
  };
  collect(root);
  let loaded = 1;
  while (pending.length) {
    const board = pending.shift()!;
    if (visited.has(board)) continue;
    if (loaded >= 100) throw new Error('拓扑文档目录超过 100 个分图，请在拓扑平台整理目录后重试');
    visited.add(board);
    loaded += 1;
    collect(await topologyRequest<TopologyGraph>(`/${product}/graph?board=${encodeURIComponent(board)}`, { skipCache: true }));
  }
  const candidates = [...groups.values()].filter((group) => !options.has(`module:${group.id}`));
  for (let offset = 0; offset < candidates.length; offset += 6) {
    const visible = await Promise.all(candidates.slice(offset, offset + 6).map(async (group) => {
      try {
        await topologyRequest(`/${product}/modules/${encodeURIComponent(group.id)}/revisions`, { skipCache: true });
        return group;
      } catch (failure) {
        const status = (failure as { statusCode?: number })?.statusCode;
        if (status === 403 || status === 404) return null;
        throw failure;
      }
    }));
    visible.forEach((group) => { if (group) add('module', group); });
  }
  return [...options.values()];
}

export function topologyDocumentUrl(product: DocumentProduct, reference: TopologyDocumentReference): string {
  return `${KB_PORTAL_URL.replace(/\/+$/, '')}/${product}/${reference.type === 'requirement' ? 'requirements' : 'm'}/${encodeURIComponent(reference.id)}`;
}

export function saveProductTopologyLinks(product: DocumentProduct, versionId: string, kind: DocumentKind, items: TopologyDocumentReference[], revision: string): Promise<TopologyLinksResult> {
  return request(`${base(product, versionId)}/topology-links`, {
    method: 'PUT', body: JSON.stringify({ kind, items: items.map(({ type, id }) => ({ type, id })), revision }),
  });
}

export function fetchProductDocuments(product: DocumentProduct, versionId: string): Promise<ProductDocuments> {
  return request(base(product, versionId), { skipCache: true });
}

export function saveProductDocument(product: DocumentProduct, versionId: string, body: DocumentBody, documentId?: string): Promise<ProductDocument> {
  const { kind, title, content, source_id, revision } = body;
  return request(`${base(product, versionId)}${documentId ? `/${encodeURIComponent(documentId)}` : ''}`, {
    method: documentId ? 'PUT' : 'POST', body: JSON.stringify({ kind, title, content, source_id, revision }),
  });
}

export function importProductDocument(product: DocumentProduct, versionId: string, file: File): Promise<DocumentImport> {
  const body = new FormData();
  body.append('file', file);
  return request(`${base(product, versionId)}/import`, { method: 'POST', body, timeout: 180000 });
}

export function summarizeProductDocument(product: DocumentProduct, versionId: string, { kind, title, content }: DocumentBody): Promise<{ content: string }> {
  return request(`${base(product, versionId)}/summary`, { method: 'POST', body: JSON.stringify({ kind, title, content }), timeout: 180000 });
}

export async function downloadProductDocumentSource(product: DocumentProduct, versionId: string, source: DocumentSource): Promise<void> {
  const data = await request<ArrayBuffer>(`${base(product, versionId)}/sources/${encodeURIComponent(source.id)}`, { skipCache: true, responseType: 'arrayBuffer' });
  const url = URL.createObjectURL(new Blob([data], { type: 'application/octet-stream' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = source.filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
