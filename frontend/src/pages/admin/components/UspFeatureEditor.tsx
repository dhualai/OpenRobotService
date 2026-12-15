import { useState, type FormEvent } from 'react';
import { createFeatureChange, loadFeatureSources, saveUspFeature, type FeatureSource, type UspFeature } from './uspFeaturePreview';

type EditorProps = { onClose: () => void; onSaved: () => void };

export function FeatureEditor({ feature, onClose, onSaved }: EditorProps & { feature?: UspFeature }) {
  const [fields, setFields] = useState({
    feature_id: feature?.feature_id ?? '', platform: feature?.platform ?? '',
    name: feature?.name ?? '', scope: feature?.scope ?? '', implementation_evidence: feature?.implementation_evidence ?? '',
    first_release_version: feature?.first_release_version ?? '',
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      await saveUspFeature(fields, Boolean(feature));
      onSaved();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };
  return <form className="usp-feature__form" aria-label="维护功能" onSubmit={save}>
    <label>功能编号<input required pattern="[A-Z0-9-]+" maxLength={64} disabled={Boolean(feature) || saving}
      value={fields.feature_id} onChange={(event) => setFields({ ...fields, feature_id: event.target.value.toUpperCase() })} /></label>
    <label>功能名<input required maxLength={120} disabled={saving}
      value={fields.name} onChange={(event) => setFields({ ...fields, name: event.target.value })} /></label>
    <label>所属平台<input required maxLength={100} disabled={saving}
      value={fields.platform} onChange={(event) => setFields({ ...fields, platform: event.target.value })} /></label>
    <label>功能说明<textarea maxLength={2000} disabled={saving} placeholder="可换行，每行填写一项具体能力"
      value={fields.scope} onChange={(event) => setFields({ ...fields, scope: event.target.value })} /></label>
    <label>首次发布版本<input maxLength={100} disabled={saving} placeholder="例如 2.11.0，可稍后由审核确认"
      value={fields.first_release_version} onChange={(event) => setFields({ ...fields, first_release_version: event.target.value })} /></label>
    <label>实现依据<textarea required maxLength={1000} disabled={saving} placeholder="填写已实现的功能说明、版本记录或验收证据"
      value={fields.implementation_evidence} onChange={(event) => setFields({ ...fields, implementation_evidence: event.target.value })} /></label>
    {error && <p className="usp-error" role="alert">{error}</p>}
    <div className="usp-feature__actions">
      <button className="usp-button usp-button--primary" disabled={saving}>保存功能</button>
      <button className="usp-button" type="button" disabled={saving} onClick={onClose}>取消</button>
    </div>
  </form>;
}

export function FeatureChangeEditor({ feature, features, onClose, onSaved }: EditorProps & { feature: UspFeature; features: UspFeature[] }) {
  const [version, setVersion] = useState('');
  const [changeType, setChangeType] = useState('增强');
  const [summary, setSummary] = useState('');
  const [sources, setSources] = useState<FeatureSource[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [related, setRelated] = useState<string[]>([]);
  const [loadedVersion, setLoadedVersion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = async () => {
    setBusy(true);
    setError('');
    try {
      const response = await loadFeatureSources(version.trim());
      setSources(response.items);
      setSelected([]);
      setLoadedVersion(version.trim());
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '来源工单加载失败');
    } finally {
      setBusy(false);
    }
  };
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!selected.length || loadedVersion !== version.trim()) return;
    setBusy(true);
    setError('');
    try {
      await createFeatureChange({ feature_id: feature.feature_id, version_id: loadedVersion,
        change_type: changeType, summary, source_ids: selected, related_feature_ids: related });
      onSaved();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };
  return <form className="usp-feature__form" aria-label="新增版本变化" onSubmit={save}>
    <label>变化版本<input required placeholder="例如 2.11.1" disabled={busy}
      value={version} onChange={(event) => setVersion(event.target.value)} /></label>
    <button className="usp-button" type="button" disabled={busy || !/^\d+\.\d+\.\d+$/.test(version.trim())}
      onClick={load}>读取来源工单</button>
    {loadedVersion === version.trim() && loadedVersion && <fieldset>
      <legend>来源工单</legend>
      {sources.length === 0 && <p className="usp-hint">该版本没有归档工单</p>}
      {sources.map((source) => <label key={source.id}>
        <input type="checkbox" disabled={busy} checked={selected.includes(source.id)} onChange={(event) => {
          setSelected(event.target.checked ? [...selected, source.id] : selected.filter((id) => id !== source.id));
        }} />
        #{source.number} {source.title} · {source.status}
      </label>)}
    </fieldset>}
    <label>变化类型<select value={changeType} disabled={busy} onChange={(event) => setChangeType(event.target.value)}>
      {['新增', '补全', '增强', '修复', '回归修复', '依赖变化', '功能变更'].map((type) => <option key={type}>{type}</option>)}
    </select></label>
    <label>变化说明<textarea required maxLength={500} disabled={busy}
      value={summary} onChange={(event) => setSummary(event.target.value)} /></label>
    <label>其他关联功能<select multiple disabled={busy} value={related}
      onChange={(event) => setRelated(Array.from(event.target.selectedOptions, (option) => option.value))}>
      {features.filter((item) => item.feature_id !== feature.feature_id).map((item) =>
        <option key={item.feature_id} value={item.feature_id}>{item.name}</option>)}
    </select></label>
    {error && <p className="usp-error" role="alert">{error}</p>}
    <div className="usp-feature__actions">
      <button className="usp-button usp-button--primary" disabled={busy || !selected.length || loadedVersion !== version.trim()}>保存待审变化</button>
      <button className="usp-button" type="button" disabled={busy} onClick={onClose}>取消</button>
    </div>
  </form>;
}
