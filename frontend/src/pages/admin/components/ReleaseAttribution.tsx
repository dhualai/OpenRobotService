import { useState } from 'react';
import { retryReleaseSync, reviseReleaseItem, type UspKnowledgeRelease } from '@/api/usp';
import './ReleaseAttribution.css';

const exclusions: Record<string, string> = {
  draft: '草稿', pending: '版本待定', other_version: '其他版本', not_delivered: '尚未交付',
};
const labels: Record<string, string> = {
  draft: '待发布', pending: '等待同步', running: '正在同步', applied: '已同步',
  needs_review: '待核对', failed: '同步失败', superseded: '已被新版替代',
};

export default function ReleaseAttribution({ doc, onSaved, refresh }: {
  doc: UspKnowledgeRelease; onSaved: (next: UspKnowledgeRelease) => void; refresh: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [selected, select] = useState('');
  const [target, choose] = useState('');
  const [reviewId, setReviewId] = useState('');
  const info = doc.evolution;
  if (!info || !doc.can_edit) return null;
  const conflicts = info.progress.conflicts ?? {};
  const canReview = info.can_review_published ?? !!info.publication_id;
  const published = canReview && (!info.has_draft || reviewId === info.publication_id);
  const items = info.items.map(item => published || !item.draft ? item : { ...item, ...item.draft });
  const active = items.find(item => item.item_id === selected);
  const feature = info.features.find(item => item.feature_id === target);
  async function run(action: () => Promise<UspKnowledgeRelease>) {
    setBusy(true);
    setError('');
    try {
      onSaved(await action());
      select('');
    } catch (e) {
      setError(e instanceof Error ? e.message : '未能保存，请刷新后核对');
    } finally {
      setBusy(false);
    }
  }
  return <details className="release-attribution">
    <summary>功能归属 · {info.items.length} 项　{labels[info.status] ?? info.status}
      {info.progress.applied != null && <span> · 已同步 {info.progress.applied} 项</span>}
    </summary>
    <div className="release-attribution__body">
      <div className="release-attribution__line">
        <span>{info.coverage === 'complete' ? '历史功能已检索' : '历史依据不完整，请人工核对'} · 第 {info.analysis_revision} 次修订</span>
        <button type="button" className="usp-button" disabled={busy} onClick={refresh}>刷新状态</button>
        {info.status === 'failed' && info.publication_id && <button type="button" className="usp-button" disabled={busy}
          onClick={() => run(() => retryReleaseSync(doc.version_id, info.publication_id!))}>重试同步</button>}
      </div>
      {info.history_changed && <p role="status">历史依据已更新，请复核相关归属。已保存的正文保持不变。</p>}
      {info.required_actions.map(action => <p key={action}>升级操作 · {action}</p>)}
      {!!info.exclusions?.length && <details>
        <summary>未纳入交付 · {info.exclusions.length} 项</summary>
        {info.exclusions.map(entry => <p key={entry.id}>#{entry.id} · {exclusions[entry.reason] ?? '待核对'}</p>)}
      </details>}
      {info.has_draft && canReview && <div className="release-attribution__line">
        <span>{published ? '正在核对正式发布，保存后立即同步' : '正在编辑草稿归属，下次正式发布后生效'}</span>
        <button type="button" className="usp-button" disabled={busy} onClick={() => {
          select('');
          setReviewId(published ? '' : info.publication_id!);
        }}>{published ? '返回草稿归属' : '核对已发布归属'}</button>
      </div>}
      {items.map(item => <div key={item.item_id} className="release-attribution__item">
        <div className="release-attribution__line">
          <strong>{item.kind ?? '待分析'} · {item.name || info.sources[item.sources[0]]}</strong>
          <button className="usp-button" type="button" disabled={busy} onClick={() => {
            select(selected === item.item_id ? '' : item.item_id);
            choose(item.feature_id || (item.kind === '新增' ? '@create' : ''));
          }}>{selected === item.item_id ? '收起' : '核对归属'}</button>
        </div>
        <small>{item.platform}　{item.sources.map(id => '#' + id + ' ' + info.sources[id]).join('、')}</small>
        {item.delta && <p>{item.delta}</p>}
        <p>{conflicts[item.item_id] || item.reason}</p>
        {active === item && <form onSubmit={event => {
          event.preventDefault();
          const fields = new FormData(event.currentTarget);
          const decision = target === '@create' ? 'create' : target === '@keep' ? 'keep' : 'assign_existing';
          run(() => reviseReleaseItem(doc.version_id, {
            analysis_id: info.analysis_id, analysis_revision: info.analysis_revision,
            target: published ? 'published' : 'draft', draft_revision: info.draft_revision,
            publication_id: info.publication_id, item_id: item.item_id, decision,
            feature_id: decision === 'assign_existing' ? target : undefined,
            name: String(fields.get('name') ?? ''), platform: String(fields.get('platform') ?? ''),
            reason: String(fields.get('reason') ?? ''),
          }));
        }}>
          {item.sources.map(id => <p key={id}>来源 #{id} · {info.evidence?.[id] || info.sources[id]}</p>)}
          {info.original?.[item.item_id] && <div>
            <p>原研发稿 · {info.original[item.item_id].development}</p>
            <p>原客户稿 · {info.original[item.item_id].customer || '仅研发版'}</p>
          </div>}
          <label>目标功能<select required value={target} onChange={event => choose(event.target.value)}>
            <option value="">请选择</option>
            {item.kind && item.kind !== '待核对' && <option value="@keep">保留当前判断</option>}
            {item.can_create && <option value="@create">确认为新功能</option>}
            {info.features.map(f => <option key={f.feature_id} value={f.feature_id}>
              {item.candidates?.includes(f.feature_id) ? '候选 · ' : ''}{f.platform} / {f.name}
            </option>)}
          </select></label>
          {feature && <p>历史范围 · {feature.scope || '暂无说明'}</p>}
          {target === '@create' && <>
            <label>平台<input name="platform" required defaultValue={item.platform} maxLength={100} /></label>
            <label>功能名<input name="name" required defaultValue={item.name} maxLength={120} /></label>
          </>}
          <label>核对依据<textarea name="reason" required rows={2} maxLength={500} /></label>
          <button className="usp-button usp-button--primary" disabled={busy}>{published ? '保存归属' : '保存到草稿'}</button>
        </form>}
      </div>)}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
