import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

export type DocumentKind = 'technical' | 'bug';
export type DocumentProduct = 'usp' | 'ors';
export type DocumentSource = { id: string; filename: string; uploaded_at: string; uploaded_by: string; uploaded_by_name: string };
export type ProductDocument = {
  id: string; kind: DocumentKind; title: string; content: string; revision: string;
  source: DocumentSource | null; created_at: string; updated_at: string; updated_by: string; updated_by_name: string;
};
export type DocumentBody = { kind: DocumentKind; title: string; content: string; source_id?: string | null; revision?: string };
export type DocumentImport = { title: string; content: string; source: DocumentSource };
export type ProductDocuments = { items: ProductDocument[]; can_edit: boolean };

const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '产品版本文档');
const base = (product: DocumentProduct, versionId: string) => `/${product}/versions/${encodeURIComponent(versionId)}/managed-documents`;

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
