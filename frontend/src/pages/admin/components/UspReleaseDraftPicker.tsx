import { useCallback, useEffect, useRef, useState } from 'react';
import type { UspReleaseDraft, UspReleaseWorkOrder } from '@/api/usp';
import { useProductApi } from './productApi';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

export default function UspReleaseDraftPicker({ versionId, onDraft, onCancel }: {
  versionId: string; onDraft: (draft: UspReleaseDraft) => void; onCancel: () => void;
}) {
  const { api: { fetchUspReleaseWorkOrders, generateUspReleaseDraft } } = useProductApi();
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<UspReleaseWorkOrder[]>([]);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const load = useCallback(() => fetchUspReleaseWorkOrders(query), [query, fetchUspReleaseWorkOrders]);
  const resource = useUspResource(load);
  const generate = async () => {
    setGenerating(true);
    setError('');
    try {
      const draft = await generateUspReleaseDraft(versionId, selected.map((item) => item.id));
      if (active.current) onDraft(draft);
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : '生成失败，请重试');
    } finally {
      if (active.current) setGenerating(false);
    }
  };

  return <section className="usp-release-draft" aria-label="AI 工单来源">
    <p className="usp-hint">AI 仅替换当前草稿，需人工审阅并保存，不会自动发布。</p>
    <p className="usp-hint">选择版本单后，草稿会带上你有权限查看的直接关联工单。</p>
    <label className="usp-release-field">搜索工单<input aria-label="搜索工单" value={query} disabled={generating} onChange={(event) => setQuery(event.target.value)} placeholder="搜索工单编号或标题" /></label>
    <UspResourceState {...resource} label="来源工单" />
    <div className="usp-release-candidates">{resource.data?.items.map((item) => <label key={item.id}>
      <input type="checkbox" checked={selected.some((candidate) => candidate.id === item.id)} disabled={generating} onChange={(event) => setSelected((current) => event.target.checked ? [...current, item] : current.filter((candidate) => candidate.id !== item.id))} />
      <span>{item.id} · {item.title} · {item.status}</span>
    </label>)}</div>
    {resource.data && !resource.data.items.length && <p className="usp-empty">没有匹配的可用工单</p>}
    <div className="usp-release-selected">{selected.map((item) => <button className="usp-button" key={item.id} type="button" disabled={generating} aria-label={`移除来源工单 ${item.id}`} onClick={() => setSelected((current) => current.filter((candidate) => candidate.id !== item.id))}>{item.id} · {item.title} ×</button>)}</div>
    {error && <p className="usp-error" role="alert">{error}</p>}
    {generating && <p role="status">正在生成草稿…</p>}
    <div className="usp-editor__actions">
      <button className="usp-button" type="button" onClick={onCancel}>取消 AI 草稿</button>
      <button className="usp-button" type="button" disabled={generating || !selected.length} onClick={generate}>生成草稿</button>
    </div>
  </section>;
}
