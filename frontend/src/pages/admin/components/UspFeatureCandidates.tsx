import { useState, type FormEvent } from 'react';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';
import {
  assignFeatureCandidate, createFeatureFromCandidate, ignoreFeatureCandidate,
  loadFeatureCandidates, syncFeatureCandidates, type FeatureCandidate, type UspFeature,
} from './uspFeaturePreview';

const CHANGE_TYPES = ['新增', '补全', '增强', '修复', '回归修复', '依赖变化', '功能变更'];

function CandidateActions({ candidate, features, onDone }: {
  candidate: FeatureCandidate; features: UspFeature[]; onDone: (message?: string) => void;
}) {
  const [mode, setMode] = useState<'assign' | 'create' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [featureId, setFeatureId] = useState(features[0]?.feature_id ?? '');
  const [changeType, setChangeType] = useState('增强');
  const [summary, setSummary] = useState(candidate.source_title);
  const [newFeature, setNewFeature] = useState({
    feature_id: '', platform: candidate.platform || '', name: candidate.source_title,
    scope: '', implementation_evidence: '',
  });

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await action();
      setMode(null);
      onDone();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '操作失败');
    } finally {
      setBusy(false);
    }
  };
  const assign = (event: FormEvent) => {
    event.preventDefault();
    void run(() => assignFeatureCandidate(candidate.id, { feature_id: featureId, change_type: changeType, summary }));
  };
  const create = (event: FormEvent) => {
    event.preventDefault();
    void run(() => createFeatureFromCandidate(candidate.id, { ...newFeature, summary }));
  };

  return <>
    <div className="usp-feature__actions">
      <button type="button" className="usp-button" disabled={busy} onClick={() => setMode(mode === 'assign' ? null : 'assign')}>关联已有功能</button>
      <button type="button" className="usp-button" disabled={busy} onClick={() => setMode(mode === 'create' ? null : 'create')}>新建功能</button>
      <button type="button" className="usp-button" disabled={busy}
        onClick={() => void run(() => ignoreFeatureCandidate(candidate.id, '不纳入功能表'))}>忽略</button>
    </div>
    {mode === 'assign' && <form className="usp-feature__form" aria-label="关联已有功能" onSubmit={assign}>
      <label>所属功能<select value={featureId} onChange={(event) => setFeatureId(event.target.value)}>
        {features.map((item) => <option key={item.feature_id} value={item.feature_id}>{item.platform} · {item.name}</option>)}
      </select></label>
      <label>变化类型<select value={changeType} onChange={(event) => setChangeType(event.target.value)}>
        {CHANGE_TYPES.map((type) => <option key={type}>{type}</option>)}
      </select></label>
      <label>变化说明<input required maxLength={500} value={summary} onChange={(event) => setSummary(event.target.value)} /></label>
      <button className="usp-button usp-button--primary" disabled={busy || !featureId}>保存待审变化</button>
    </form>}
    {mode === 'create' && <form className="usp-feature__form" aria-label="新建功能" onSubmit={create}>
      <label>功能编号<input required pattern="[A-Z0-9-]+" maxLength={64} placeholder="例如 MAP-26"
        value={newFeature.feature_id} onChange={(event) => setNewFeature({ ...newFeature, feature_id: event.target.value.toUpperCase() })} /></label>
      <label>功能名<input required maxLength={120}
        value={newFeature.name} onChange={(event) => setNewFeature({ ...newFeature, name: event.target.value })} /></label>
      <label>所属平台<input required maxLength={100}
        value={newFeature.platform} onChange={(event) => setNewFeature({ ...newFeature, platform: event.target.value })} /></label>
      <label>功能说明<textarea maxLength={2000}
        value={newFeature.scope} onChange={(event) => setNewFeature({ ...newFeature, scope: event.target.value })} /></label>
      <label>实现依据<textarea required maxLength={1000} placeholder="填写版本记录或验收证据"
        value={newFeature.implementation_evidence} onChange={(event) => setNewFeature({ ...newFeature, implementation_evidence: event.target.value })} /></label>
      <label>变化说明<input required maxLength={500} value={summary} onChange={(event) => setSummary(event.target.value)} /></label>
      <button className="usp-button usp-button--primary" disabled={busy}>保存新功能并进入待审</button>
    </form>}
    {error && <p className="usp-error" role="alert">{error}</p>}
  </>;
}

export default function UspFeatureCandidates({ features, onChanged }: {
  features: UspFeature[]; onChanged: () => void;
}) {
  const resource = useUspResource(loadFeatureCandidates, true);
  const [version, setVersion] = useState('');
  const [syncVersion, setSyncVersion] = useState('');
  const [message, setMessage] = useState('');
  const [syncing, setSyncing] = useState(false);
  const data = resource.data;
  const pending = (data?.items ?? []).filter((item) => item.status === 'pending' && (!version || item.version_id === version));
  const sync = async (event: FormEvent) => {
    event.preventDefault();
    setSyncing(true);
    setMessage('');
    try {
      const result = await syncFeatureCandidates(syncVersion.trim());
      setMessage(`v${result.version_id} 新增 ${result.created} 条候选，跳过 ${result.skipped} 条`);
      setVersion('');
      resource.reload();
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : '同步失败');
    } finally {
      setSyncing(false);
    }
  };
  return <UspCard title="待归类工单">
    <div className="usp-feature__controls">
      <select aria-label="候选版本" value={version} onChange={(event) => setVersion(event.target.value)}>
        <option value="">全部版本</option>
        {(data?.versions ?? []).map((item) => <option key={item.version_id} value={item.version_id}>
          v{item.version_id}（待归类 {item.pending}/{item.total}）
        </option>)}
      </select>
      <form aria-label="同步版本工单" onSubmit={sync} style={{ display: 'flex', gap: 8, marginLeft: 'auto' }}>
        <input aria-label="同步版本" placeholder="同步版本，如 2.11.2" required
          pattern="\d+\.\d+\.\d+" maxLength={20} value={syncVersion}
          onChange={(event) => setSyncVersion(event.target.value)} style={{ maxWidth: 160 }} />
        <button type="submit" className="usp-button" disabled={syncing}>{syncing ? '同步中…' : '同步版本工单'}</button>
      </form>
    </div>
    {message && <p className="usp-hint" role="status">{message}</p>}
    <UspResourceState {...resource} label="待归类工单" />
    {data && (pending.length === 0
      ? <p className="usp-hint">暂无待归类工单。版本单进入发布阶段会自动收集，也可手动同步版本号。</p>
      : <ul className="usp-feature__changes usp-feature__changes--pending">
        {pending.map((candidate) => <li key={candidate.id}>
          <strong>v{candidate.version_id} · {candidate.source_type === 'bug' ? 'Bug' : '需求'} #{candidate.source_id} · {candidate.source_status}</strong>
          <p>{candidate.source_title}</p>
          <CandidateActions candidate={candidate} features={features}
            onDone={() => { resource.reload(); onChanged(); }} />
        </li>)}
      </ul>)}
  </UspCard>;
}
