import { useCallback, useState } from 'react';
import type { UspKnowledgeRelease, UspReleaseHistoryItem } from '@/api/usp';
import { useProductApi } from './productApi';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

const sourceNames: Record<string, string> = {
  usp: 'USP 编辑', ors: 'ORS 编辑', knowledge_base: '知识库编辑', knowledge_base_import: '知识库导入', knowledge_base_external: '知识库外部修改',
};

export default function UspReleaseHistory({ snapshot }: { snapshot: UspKnowledgeRelease }) {
  const { api: { fetchUspReleaseHistory } } = useProductApi();
  const [before, setBefore] = useState<string>();
  const [earlierPages, setEarlierPages] = useState<UspReleaseHistoryItem[]>([]);
  const [selected, setSelected] = useState<UspReleaseHistoryItem | null>(null);
  const load = useCallback(() => fetchUspReleaseHistory(snapshot.version_id, { limit: 20, before }), [snapshot.version_id, before, fetchUspReleaseHistory]);
  const resource = useUspResource(load, true);
  const items = [...new Map([...earlierPages, ...(resource.data?.items || [])].map((item) => [item.id, item])).values()];

  return <section className="usp-release-history" aria-label="Release 历史">
    <h3>只读历史快照</h3>
    <UspResourceState {...resource} label="Release 历史" />
    <div className="usp-release-history__list">{items.map((item) => <button className="usp-button" type="button" key={item.id} aria-pressed={selected?.id === item.id} onClick={() => setSelected(item)}>
      {item.updated_at || '时间未知'} · {item.updated_by_name || item.updated_by || '外部修改（人员未知）'} · {sourceNames[item.source || ''] || item.source || '来源未知'} · {item.id}
    </button>)}</div>
    {resource.data && !items.length && <p className="usp-empty">暂无历史记录</p>}
    {resource.data?.next_before && <button className="usp-button" type="button" disabled={resource.loading || Boolean(resource.error)} onClick={() => { setEarlierPages(items); setBefore(resource.data!.next_before!); }}>加载更早历史</button>}
    {selected && <div className="usp-release-comparison">
      <section><h4>历史内容（只读）</h4><pre>{selected.content}</pre><h4>历史 tip</h4><pre>{selected.tip}</pre></section>
      <section><h4>当前内容（只读）</h4><pre>{snapshot.content || ''}</pre><h4>当前 tip</h4><pre>{snapshot.tip || ''}</pre></section>
    </div>}
  </section>;
}
