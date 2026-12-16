import { useEffect, useRef, useState, type ReactNode } from 'react';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';
import { loadUspFeaturePreview, reviewFeatureChange, type UspFeature } from './uspFeaturePreview';
import { FeatureChangeEditor, FeatureEditor } from './UspFeatureEditor';
import UspFeatureCandidates from './UspFeatureCandidates';

function FeatureChange({ change, onReviewed }: { change: UspFeature['changes'][number]; onReviewed?: () => void }) {
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const review = async (decision: 'approved' | 'rejected') => {
    setBusy(true);
    setError('');
    try {
      await reviewFeatureChange(change.change_id, decision, note);
      onReviewed?.();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '审核失败');
    } finally {
      setBusy(false);
    }
  };
  return <li>
    <strong>v{change.version_id} · {change.change_type}{change.role === 'related' ? ' · 关联功能' : ''}</strong>
    <p>{change.summary}</p>
    {!change.confirmed && change.review_note && <p className="usp-hint">{change.review_note}</p>}
    <ul className="usp-feature__sources" aria-label="来源工单">
      {change.sources.map((source) => <li key={`${source.source_type}-${source.source_id}`}>
        {source.source_type === 'bug' ? 'Bug' : '需求'} #{source.source_id} · {source.original_status}
      </li>)}
    </ul>
    {change.review && <p className="usp-hint">{change.review.decision === 'approved' ? '已通过' : '已退回'}
      {change.review.note && ` · ${change.review.note}`}</p>}
    {onReviewed && !change.confirmed && !change.review && <>
      {!change.can_approve && <p className="usp-hint">来源工单尚未确认发布或修复</p>}
      <div className="usp-feature__actions">
        <input aria-label="审核意见" placeholder="审核意见" maxLength={1000} disabled={busy}
          value={note} onChange={(event) => setNote(event.target.value)} />
        <button type="button" className="usp-button" disabled={busy || !change.can_approve} onClick={() => review('approved')}>通过</button>
        <button type="button" className="usp-button" disabled={busy} onClick={() => review('rejected')}>退回</button>
      </div>
    </>}
    {error && <p className="usp-error" role="alert">{error}</p>}
  </li>;
}

const FEATURES_PER_ROW = 4;

function CatalogDialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    return () => { if (typeof dialog.close === 'function') dialog.close(); };
  }, []);
  return <dialog ref={ref} className="usp-feature__dialog" aria-labelledby="usp-feature-dialog-title"
    onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <header className="usp-feature__dialog-header">
      <h2 id="usp-feature-dialog-title">{title}</h2>
      <button type="button" className="usp-button" onClick={onClose}>关闭</button>
    </header>
    <div className="usp-feature__dialog-body">{children}</div>
  </dialog>;
}

type ChangeView = 'confirmed' | 'pending' | 'rejected';
type Editor = 'new' | 'edit' | 'change';

export default function UspFeatureCatalog() {
  const resource = useUspResource(loadUspFeaturePreview, true);
  const [query, setQuery] = useState('');
  const [platform, setPlatform] = useState('');
  const [selectedId, setSelectedId] = useState('');
  const [changeView, setChangeView] = useState<ChangeView>('confirmed');
  const [editor, setEditor] = useState<Editor>();
  const catalog = resource.data?.items ?? [];
  const canEdit = resource.data?.can_edit === true;
  const platforms = [...new Set(catalog.map((feature) => feature.platform))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
  const keyword = query.trim().toLowerCase();
  const filtered = catalog.filter((feature) => (!platform || feature.platform === platform)
    && [feature.name, feature.platform, feature.feature_id, feature.scope.split('。资料：', 1)[0]]
      .some((part) => part.toLowerCase().includes(keyword)));
  const groups = new Map<string, UspFeature[]>();
  for (const feature of filtered) {
    const items = groups.get(feature.platform);
    if (items) items.push(feature);
    else groups.set(feature.platform, [feature]);
  }
  const selected = catalog.find((feature) => feature.feature_id === selectedId);
  const close = () => { setSelectedId(''); setEditor(undefined); };
  const open = (featureId: string, view: ChangeView = 'confirmed') => {
    setSelectedId(featureId);
    setChangeView(view);
    setEditor(undefined);
  };
  const onSaved = () => {
    if (editor === 'change') setChangeView('pending');
    setEditor(undefined);
    resource.reload();
  };
  const selectedChanges = selected?.changes.filter((change) => ({
    confirmed: change.confirmed,
    pending: !change.confirmed && !change.review,
    rejected: change.review?.decision === 'rejected',
  })[changeView]) ?? [];
  const viewLabels = { confirmed: '已确认', pending: '待审', rejected: '已退回' };

  return <UspCard title="功能表" action={canEdit && <button className="usp-button usp-button--primary" type="button"
    onClick={() => { close(); setEditor('new'); }}>新增功能</button>}>
    <UspResourceState {...resource} label="功能目录" />
    {resource.data && <>
      <div className="usp-feature__controls">
        <input type="search" aria-label="搜索功能或平台" placeholder="搜索名称、编号或平台"
          value={query} onChange={(event) => setQuery(event.target.value)} />
        <select aria-label="所属平台" value={platform} onChange={(event) => setPlatform(event.target.value)}>
          <option value="">全部平台</option>
          {platforms.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
        <span className="usp-feature__total" role="status">{groups.size} 个平台 · {filtered.length} 项已实现功能</span>
      </div>
      {filtered.length === 0 ? <p className="usp-empty">{catalog.length ? '没有匹配的功能' : '暂无功能目录数据'}</p> : <>
        <div className="usp-feature__table-wrap">
          <table className="usp-feature__table" aria-label="USP 功能清单">
            <colgroup><col className="usp-feature__platform-col" /></colgroup>
            <colgroup span={FEATURES_PER_ROW} />
            <thead><tr>
              <th scope="col">平台</th><th scope="colgroup" colSpan={FEATURES_PER_ROW}>已实现功能</th>
            </tr></thead>
            {[...groups].map(([name, features]) => {
              const rows = Math.ceil(features.length / FEATURES_PER_ROW);
              return <tbody key={name}>
                {Array.from({ length: rows }, (_, row) => {
                  const items = features.slice(row * FEATURES_PER_ROW, (row + 1) * FEATURES_PER_ROW);
                  return <tr key={items[0].feature_id}>
                    {row === 0 && <th className="usp-feature__platform" scope="rowgroup" rowSpan={rows}>
                      {name}<span>{features.length} 项</span>
                    </th>}
                    {items.map((feature) => {
                      const pending = feature.changes.filter((change) => !change.confirmed && !change.review).length;
                      const scope = feature.scope.split('。资料：', 1)[0]
                        .split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
                      return <td key={feature.feature_id}>
                        <div className="usp-feature__cell">
                          <button type="button" className="usp-feature__link" onClick={() => open(feature.feature_id)}>
                            {feature.name}
                          </button>
                          {canEdit && pending > 0 && <button type="button" className="usp-feature__review-count"
                            aria-label={`${feature.name} ${pending} 条待审变化`} onClick={() => open(feature.feature_id, 'pending')}>{pending}</button>}
                        </div>
                        {scope.length === 1 && <p className="usp-feature__cell-scope">{scope[0]}</p>}
                        {scope.length > 1 && <ul className="usp-feature__cell-scope" aria-label={`${feature.name}具体功能`}>
                          {scope.map((line, index) => <li key={`${index}-${line}`}>{line}</li>)}
                        </ul>}
                      </td>;
                    })}
                    {items.length < FEATURES_PER_ROW && <td className="usp-feature__empty-cell"
                      colSpan={FEATURES_PER_ROW - items.length} aria-hidden="true" />}
                  </tr>;
                })}
              </tbody>;
            })}
          </table>
        </div>
      </>}
    </>}
    {canEdit && <UspFeatureCandidates features={catalog} onChanged={resource.reload} />}
    {(editor === 'new' || selected) && <CatalogDialog title={selected?.name ?? '新增功能'} onClose={close}>
      {editor === 'new' && <FeatureEditor onClose={close} onSaved={onSaved} />}
      {selected && <>
        <div className="usp-feature__metadata"><span>{selected.feature_id}</span><span>{selected.platform}</span></div>
        {selected.scope && <p className="usp-feature__scope">{selected.scope}</p>}
        {selected.implementation_evidence && <section className="usp-feature__history" aria-label="实现依据">
          <h3>实现依据</h3><p>{selected.implementation_evidence}</p>
        </section>}
        {canEdit && <div className="usp-feature__actions">
          <button type="button" className="usp-button" onClick={() => setEditor('edit')}>编辑功能</button>
          <button type="button" className="usp-button" onClick={() => setEditor('change')}>新增版本变化</button>
        </div>}
        {editor === 'edit' && <FeatureEditor feature={selected} onClose={() => setEditor(undefined)} onSaved={onSaved} />}
        {editor === 'change' && <FeatureChangeEditor feature={selected} features={catalog}
          onClose={() => setEditor(undefined)} onSaved={onSaved} />}
        <section className="usp-feature__history" aria-label="版本变化">
          <h3>版本变化</h3>
          {canEdit && <div className="usp-feature__actions" role="group" aria-label="变化状态">
            {(['confirmed', 'pending', 'rejected'] as const).map((view) => <button key={view} className="usp-button"
              type="button" aria-pressed={changeView === view} onClick={() => setChangeView(view)}>{viewLabels[view]}</button>)}
          </div>}
          {!selectedChanges.length ? <p className="usp-hint">暂无{viewLabels[changeView]}变化</p>
            : <ul className={`usp-feature__changes${changeView === 'pending' ? ' usp-feature__changes--pending' : ''}`}>
              {selectedChanges.map((change) => <FeatureChange key={change.change_id} change={change}
                onReviewed={canEdit && changeView === 'pending' ? resource.reload : undefined} />)}
            </ul>}
        </section>
      </>}
    </CatalogDialog>}
  </UspCard>;
}
