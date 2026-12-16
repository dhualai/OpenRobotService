import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { ExternalLink, FileText, Settings2, X } from 'lucide-react';
import type { UspDocumentsResponse, UspRequirement } from '@/api/usp';
import { useProductApi } from './productApi';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

type Catalogue = { data: UspRequirement[] | null; loading: boolean; error: string; reload: () => void };

function DocumentEditor({ versionId, documentIds, catalogue, onClose, onSaved }: {
  versionId: string; documentIds: string[]; catalogue: Catalogue;
  onClose: () => void; onSaved: (response: UspDocumentsResponse) => void;
}) {
  const { productName, api: { saveUspDocuments } } = useProductApi();
  const [draft, setDraft] = useState(() => [...documentIds]);
  const [search, setSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const dialogRef = useRef<HTMLDivElement>(null);
  const available = catalogue.data || [];
  const needle = search.trim().toLocaleLowerCase();
  const filtered = available.filter((document) => `${document.title} ${document.id}`.toLocaleLowerCase().includes(needle));
  const unavailable = catalogue.data ? draft.filter((documentId) => !available.some((document) => document.id === documentId)) : [];

  useEffect(() => {
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.focus();
    return () => {
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, []);

  const handleKeys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      if (!saving) onClose();
    }
    if (event.key !== 'Tab') return;
    const controls = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled])');
    if (!controls?.length) return;
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  };

  const remove = (documentId: string) => {
    setError('');
    setDraft((current) => current.filter((selected) => selected !== documentId));
  };

  const save = async () => {
    setSaving(true); setError('');
    try {
      onSaved(await saveUspDocuments(versionId, draft));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '文档保存失败，请重试');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="usp-editor-backdrop">
      <div className="usp-editor" ref={dialogRef} role="dialog" aria-modal="true" aria-label="配置版本产品文档" tabIndex={-1} onKeyDown={handleKeys}>
        <div className="usp-card__header"><h2>配置版本产品文档</h2><button className="usp-icon-button" type="button" aria-label="关闭文档配置" disabled={saving} onClick={onClose}><X size={18} /></button></div>
        <p className="usp-hint">为 v{versionId} 选择拓扑平台的 {productName} 需求文档，仅此版本生效。</p>
        <label className="usp-document-search">搜索需求文档<input aria-label="搜索需求文档" value={search} disabled={saving} onChange={(event) => setSearch(event.target.value)} placeholder="搜索标题或文档 ID" /></label>
        <UspResourceState {...catalogue} label="产品文档" />
        {catalogue.data && <div className="usp-editor__people">
          {filtered.map((document) => <label className="usp-person-option" key={document.id}>
            <input type="checkbox" checked={draft.includes(document.id)} disabled={saving || (!draft.includes(document.id) && draft.length >= 200)} onChange={(event) => {
              setError('');
              if (event.target.checked) setDraft((current) => [...current, document.id]);
              else remove(document.id);
            }} />
            <span>{document.title}<small>{document.id}</small></span>
          </label>)}
          {!filtered.length && <p className="usp-empty">{needle ? '没有匹配的需求文档' : `拓扑平台暂无 ${productName} 需求文档`}</p>}
        </div>}
        <div className="usp-editor__selected"><p className="usp-hint">已选 {draft.length} / 200 份</p><div className="usp-member-row__people">
          {draft.map((documentId) => <span className="usp-member-chip" key={documentId}>{available.find((document) => document.id === documentId)?.title || documentId}<button type="button" disabled={saving} aria-label={`移除文档${documentId}`} onClick={() => remove(documentId)}><X size={12} /></button></span>)}
        </div></div>
        {unavailable.length > 0 && <p className="usp-error" role="alert">部分已选文档已删除或不可访问，请移除后保存。</p>}
        {error && <p className="usp-error" role="alert">{error}</p>}
        <div className="usp-editor__actions"><button className="usp-button" type="button" disabled={saving} onClick={onClose}>取消</button><button className="usp-button usp-button--primary" type="button" disabled={saving || !catalogue.data || Boolean(catalogue.error) || unavailable.length > 0} onClick={save}>{saving ? '正在保存…' : '保存文档配置'}</button></div>
      </div>
    </div>
  );
}

export default function UspDocuments({ versionId, onEdit }: { versionId: string; onEdit?: () => void }) {
  const { product, productName, api: { fetchUspDocuments, fetchUspRequirements, uspPortalUrl } } = useProductApi();
  const [editing, setEditing] = useState(false);
  const load = useCallback(() => fetchUspDocuments(versionId), [versionId, fetchUspDocuments]);
  const configuration = useUspResource(load);
  const catalogue = useUspResource(fetchUspRequirements);
  const documentIds = configuration.data?.document_ids || [];

  return (
    <UspCard title="版本文档" action={configuration.data?.can_edit ? <button className="usp-button" type="button" onClick={() => { onEdit?.(); setEditing(true); }}><Settings2 size={14} />配置产品文档</button> : undefined}>
      <div className="usp-doc-group"><h3>产品文档</h3><p className="usp-hint">仅展示当前所选版本已配置的 {productName} 需求文档。</p>
        <UspResourceState {...configuration} label="文档配置" />
        <UspResourceState {...catalogue} label="产品文档" />
        {configuration.data && (documentIds.length ? catalogue.data && <ul className="usp-doc-list">{documentIds.map((documentId) => {
          const document = catalogue.data!.find((item) => item.id === documentId);
          return document ? <li key={documentId}><a href={uspPortalUrl(`${product}/requirements/${encodeURIComponent(documentId)}`)} target="_blank" rel="noopener noreferrer"><FileText size={15} /><span>{document.title}</span><ExternalLink size={12} /></a></li> : <li className="usp-hint" key={documentId}>文档已删除或不可访问（{documentId}）</li>;
        })}</ul> : <p className="usp-empty">当前版本未配置产品文档</p>)}
      </div>
      <div className="usp-doc-group"><h3>技术方案文档</h3><p className="usp-empty usp-empty--compact">暂无技术方案文档</p></div>
      <div className="usp-doc-group"><h3>Bug 记录文档</h3><p className="usp-empty usp-empty--compact">暂无 Bug 记录文档</p></div>
      {editing && configuration.data && <DocumentEditor versionId={versionId} documentIds={documentIds} catalogue={catalogue} onClose={() => setEditing(false)} onSaved={(response) => {
        configuration.setState({ data: response, loading: false, error: '' }); setEditing(false);
      }} />}
    </UspCard>
  );
}
