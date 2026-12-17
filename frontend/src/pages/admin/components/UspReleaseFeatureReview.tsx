import type { UspReleaseFeatureChange } from '@/api/usp';
import { loadUspFeaturePreview } from './uspFeaturePreview';
import { useUspResource } from './uspResource';

export default function UspReleaseFeatureReview({ changes, content, disabled, onChange }: {
  changes: UspReleaseFeatureChange[];
  content: string;
  disabled: boolean;
  onChange: (changes: UspReleaseFeatureChange[]) => void;
}) {
  const { data } = useUspResource(loadUspFeaturePreview);
  const features = data?.items ?? [];
  const bullets = [...new Set(content.split('\n').map((line) => line.trim())
    .filter((line) => line.startsWith('- ')).map((line) => line.slice(2).trim()))];
  const update = (index: number, patch: Partial<UspReleaseFeatureChange>) => {
    onChange(changes.map((change, position) => position === index ? { ...change, ...patch } : change));
  };
  return <details open className="usp-release-draft">
    <summary>发布时更新功能表（{changes.length} 项待确认）</summary>
    {changes.map((change, index) => {
      const linked = features.find((feature) => feature.feature_id === change.feature_id);
      const bulletPresent = bullets.includes(change.bullet);
      return <fieldset key={change.task_ids.join(',')} disabled={disabled}>
        <legend>{change.change_type} · {linked?.name || change.name || '待确认功能'}</legend>
        <label className="usp-release-field">对应正文条目
          <select value={bulletPresent ? change.bullet : ''} onChange={(event) => update(index, { bullet: event.target.value })}>
            {!bulletPresent && <option value="" disabled>原条目已修改或移除，请重新关联</option>}
            {bullets.map((bullet) => <option key={bullet} value={bullet}>{bullet}</option>)}
          </select>
        </label>
        {features.length > 0 && <label className="usp-release-field">所属功能
          <select value={change.feature_id ?? ''} onChange={(event) => update(index, { feature_id: event.target.value || null })}>
            <option value="">{change.change_type === '新增' && change.name ? `新建 ${change.platform}／${change.name}` : '待归类'}</option>
            {change.feature_id && !linked && <option value={change.feature_id}>{change.name || change.feature_id}</option>}
            {features.map((feature) => <option key={feature.feature_id} value={feature.feature_id}>{feature.platform}／{feature.name}</option>)}
          </select>
        </label>}
        {change.change_type !== '修复' && change.change_type !== '回归修复' && <label className="usp-release-field">新增支持范围（每行一项）
          <textarea rows={2} value={change.scope_additions.join('\n')}
            onChange={(event) => update(index, { scope_additions: event.target.value.split('\n') })} />
        </label>}
        {(!bulletPresent || (!change.feature_id && (change.change_type !== '新增' || !change.name || !change.platform)))
          && <p className="usp-hint">待确认关联，确认后才会更新功能表。</p>}
        <button className="usp-button" type="button" onClick={() => onChange(changes.filter((_, position) => index !== position))}>移除功能变化</button>
      </fieldset>;
    })}
  </details>;
}
