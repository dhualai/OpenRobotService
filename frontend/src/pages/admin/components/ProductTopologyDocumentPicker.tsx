import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { X } from 'lucide-react';
import { fetchProductDocuments, saveProductTopologyLinks, type DocumentKind, type DocumentProduct, type TopologyDocumentOption, type TopologyDocumentReference, type TopologyLinksResult } from '@/api/productDocuments';
import { UspResourceState } from './UspCard';

type Catalogue = { data: TopologyDocumentOption[] | null; loading: boolean; error: string; reload: () => void };
type Props = {
  product: DocumentProduct; versionId: string; kind: DocumentKind; items: TopologyDocumentReference[]; revision?: string;
  catalogue: Catalogue; onClose: () => void; onSaved: (result: TopologyLinksResult) => void;
};

const keyOf = (item: TopologyDocumentReference) => `${item.type}:${item.id}`;

export default function ProductTopologyDocumentPicker({ product, versionId, kind, items, revision: initialRevision, catalogue, onClose, onSaved }: Props) {
  const [draft, setDraft] = useState(() => [...items]);
  const [revision, setRevision] = useState(initialRevision);
  const [search, setSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [comparison, setComparison] = useState<TopologyDocumentReference[] | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const active = useRef(true);
  const pending = useRef(false);
  const label = kind === 'technical' ? '技术方案文档' : '测试文档';
  const available = catalogue.data || [];
  const needle = search.trim().toLocaleLowerCase();
  const filtered = available.filter((item) => `${item.title} ${item.id}`.toLocaleLowerCase().includes(needle));
  const selected = new Set(draft.map(keyOf));
  const unavailable = catalogue.data ? draft.filter((item) => !available.some((option) => keyOf(option) === keyOf(item))) : [];
  const titleOf = (item: TopologyDocumentReference) => available.find((option) => keyOf(option) === keyOf(item))?.title || keyOf(item);

  useEffect(() => {
    active.current = true;
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.querySelector<HTMLInputElement>('input')?.focus();
    return () => {
      active.current = false;
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, []);

  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      if (!pending.current) onClose();
    }
    if (event.key !== 'Tab') return;
    const controls = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled])');
    if (!controls?.length) { event.preventDefault(); return; }
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  };

  const remove = (item: TopologyDocumentReference) => {
    setError('');
    setDraft((current) => current.filter((reference) => keyOf(reference) !== keyOf(item)));
  };

  const save = async () => {
    if (pending.current || !revision || needsRefresh || catalogue.loading || !catalogue.data || catalogue.error || unavailable.length) return;
    pending.current = true;
    setSaving(true);
    setError('');
    try {
      const saved = await saveProductTopologyLinks(product, versionId, kind, draft, revision);
      if (active.current) onSaved(saved);
    } catch (failure) {
      if (!active.current) return;
      if ((failure as { statusCode?: number })?.statusCode === 409) setNeedsRefresh(true);
      setError(failure instanceof Error ? failure.message : '保存失败，当前选择已保留');
    } finally {
      pending.current = false;
      if (active.current) setSaving(false);
    }
  };

  const refresh = async () => {
    if (pending.current) return;
    pending.current = true;
    setSaving(true);
    setError('');
    try {
      const latest = await fetchProductDocuments(product, versionId);
      if (!active.current) return;
      const currentRevision = latest.topology_revisions?.[kind];
      if (!latest.can_edit || !currentRevision) throw new Error('无法读取最新关联或已无编辑权限，请关闭后刷新页面');
      setRevision(currentRevision);
      setComparison(latest.topology_links?.[kind] || []);
      setNeedsRefresh(false);
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : '刷新失败，当前选择已保留');
    } finally {
      pending.current = false;
      if (active.current) setSaving(false);
    }
  };

  return <div className="usp-editor-backdrop">
    <div className="usp-editor" role="dialog" aria-modal="true" aria-label={`选择拓扑${label}`} tabIndex={-1} ref={dialogRef} onKeyDown={keys}>
      <div className="usp-card__header"><h2>选择拓扑{label}</h2><button className="usp-icon-button" type="button" aria-label="关闭拓扑文档选择" disabled={saving} onClick={onClose}><X size={18} /></button></div>
      <p className="usp-hint">为 {product.toUpperCase()} v{versionId} 选择{label}，仅此产品版本生效。只关联原文，不复制或修改拓扑平台内容。</p>
      <label className="usp-document-search">搜索拓扑文档<input aria-label="搜索拓扑文档" value={search} disabled={saving} onChange={(event) => setSearch(event.target.value)} placeholder="搜索标题或文档 ID" /></label>
      <UspResourceState {...catalogue} label="拓扑文档目录" />
      {catalogue.data && !catalogue.loading && !catalogue.error && <div className="usp-editor__people">
        {filtered.map((item) => <label className="usp-person-option" key={keyOf(item)}>
          <input type="checkbox" checked={selected.has(keyOf(item))} disabled={saving || (!selected.has(keyOf(item)) && draft.length >= 200)} onChange={(event) => {
            setError('');
            if (event.target.checked) setDraft((current) => [...current, { type: item.type, id: item.id }]);
            else remove(item);
          }} />
          <span>{item.title}<small>{item.type === 'requirement' ? '需求文档' : '功能文档'} · {item.id}</small></span>
        </label>)}
        {!filtered.length && <p className="usp-empty">{needle ? '没有匹配的拓扑文档' : '拓扑平台暂无可选文档'}</p>}
      </div>}
      <div className="usp-editor__selected"><p className="usp-hint">已选 {draft.length} / 200 份</p><div className="usp-member-row__people">
        {draft.map((item) => <span className="usp-member-chip" key={keyOf(item)}>{titleOf(item)}<button type="button" disabled={saving} aria-label={`移除拓扑文档 ${keyOf(item)}`} onClick={() => remove(item)}><X size={12} /></button></span>)}
      </div></div>
      {unavailable.length > 0 && !catalogue.loading && !catalogue.error && <p className="usp-error" role="alert">部分已选文档已删除或不可访问，请移除后保存。</p>}
      {comparison && <section className="usp-document-draft" aria-label="服务器最新关联"><h3>服务器最新关联</h3><p>{comparison.length ? comparison.map(titleOf).join('、') : '未选择文档'}</p><p className="usp-hint">你的选择已保留，请对比最新关联、调整选择后再保存。</p></section>}
      {!revision && <p className="usp-error" role="alert">当前服务暂不支持保存拓扑关联，请更新后端并刷新页面。</p>}
      {error && <p className="usp-error" role="alert">{error}</p>}
      {needsRefresh && <button className="usp-button" type="button" disabled={saving} onClick={() => { void refresh(); }}>载入最新关联比较</button>}
      <div className="usp-editor__actions"><button className="usp-button" type="button" disabled={saving} onClick={onClose}>取消</button><button className="usp-button usp-button--primary" type="button" disabled={saving || needsRefresh || !revision || catalogue.loading || !catalogue.data || Boolean(catalogue.error) || unavailable.length > 0} onClick={() => { void save(); }}>{saving ? '正在保存…' : '保存文档关联'}</button></div>
    </div>
  </div>;
}
