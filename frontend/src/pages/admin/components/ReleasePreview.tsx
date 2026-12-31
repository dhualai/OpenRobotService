import { type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { UspKnowledgeRelease } from '@/api/usp';
import { kbHref, kbImgSrc } from '@/api/kb';

export function releaseTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('sv-SE', { hour12: false, timeZone: 'Asia/Shanghai' });
}

export type Edition = '研发版' | '客户版' | '版本 tip';

export function EditionSwitch({ doc, value, onChange }: {
  doc: UspKnowledgeRelease; value: Edition; onChange: (name: Edition) => void;
}) {
  return <div className="release-editions" role="group" aria-label="切换编辑内容">
    {(['研发版', '客户版', '版本 tip'] as const).map(name => {
      const { date, changed, published } = releaseParts(doc, name);
      const pending = changed || (name === '研发版' && releaseParts(doc, '版本 tip').changed);
      const status = date ? '已发布' : published?.trim() ? '状态未知' : '未发布';
      return <button key={name} type="button" aria-label={name} aria-pressed={value === name}
        title={date ? releaseTime(date) : undefined} onClick={() => onChange(name)}>
        {name}
        {pending ? <em>待发布</em> : name !== '版本 tip' && <span data-live={!!date}>{status}</span>}
      </button>;
    })}
  </div>;
}

export function ReleaseMarkdown({ doc, edition, text, draft }: {
  doc: UspKnowledgeRelease; edition: Edition; text?: string | null; draft?: boolean;
}) {
  if (!text?.trim()) return <p className="usp-empty">暂无{edition}内容</p>;
  if (edition === '版本 tip') return <p className="usp-release-tip">{text}</p>;
  const customer = edition === '客户版';
  return <div className="usp-markdown release-reading">
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml unwrapDisallowed
      disallowedElements={customer ? ['img', 'a'] : draft ? ['img'] : []}
      components={{
        img: ({ src, alt }) => <img src={kbImgSrc(doc.path || '', String(src || ''), doc.media_sigs)} alt={alt || ''} loading="lazy" />,
        a: ({ href, children }) => <a href={kbHref(doc.path || '', String(href || ''), doc.media_sigs)} target="_blank" rel="noopener noreferrer">{children}</a>,
      }}>{text}</ReactMarkdown>
  </div>;
}

export function releaseParts(doc: UspKnowledgeRelease, edition: Edition) {
  const [published, draft, date] = edition === '客户版'
    ? [doc.customer_content, doc.customer_draft_content, doc.customer_published_at]
    : edition === '研发版' ? [doc.content, doc.draft_content, doc.published_at] : [doc.tip, doc.draft_tip, doc.published_at];
  const changed = edition === '客户版' ? draft?.trim() !== (published ?? '').trim() : draft !== (published ?? '');
  return { published, draft, date, changed: doc.can_edit && draft != null && changed };
}

export function publication(doc: UspKnowledgeRelease) {
  const content = doc.draft_content ?? doc.content ?? '';
  const customer = doc.customer_draft_content ?? doc.customer_content ?? '';
  const tip = doc.draft_tip ?? doc.tip ?? '';
  const changed = (['研发版', '客户版', '版本 tip'] as const).filter(name => releaseParts(doc, name).changed);
  const updating = !!doc.published_at && !!doc.customer_published_at && !doc.release_task_id;
  const devChanged = changed.includes('研发版') || changed.includes('版本 tip');
  const customerChanged = changed.includes('客户版');
  const label = doc.release_task_id ? '发布两版并完成工单' : !updating ? '发布两版'
    : devChanged && customerChanged ? '更新两版' : devChanged ? '更新研发版'
    : customerChanged ? '更新客户版' : '已是最新版本';
  const current = updating && !changed.length;
  const generating = ['pending', 'running'].includes(doc.generation_status ?? '');
  const blocked = current ? '已发布' : generating ? '生成中' : doc.pending_content != null || doc.sync_warning
    ? '待同步' : !content.trim() || !customer.trim() ? '正文未齐' : '';
  const review = changed.find(name => {
    const { date, published } = releaseParts(doc, name);
    return date || published?.trim();
  });
  return { content, customer, tip, blocked, review, label, updating };
}

export function ReleasePreview({ doc, edition, onChange, actions, historyPanel, showDraft, setShowDraft }: {
  showDraft: boolean; setShowDraft: (value: boolean) => void;
  historyPanel: ReactNode; actions: ReactNode; doc: UspKnowledgeRelease; edition: Edition; onChange: (name: Edition) => void;
}) {
  const { published, draft, changed, date } = releaseParts(doc, edition);
  const hasCurrent = !!date || !!published?.trim();
  const previewDraft = changed && (!hasCurrent || showDraft);
  return <>
    <div className="release-toolbar">
      <EditionSwitch doc={doc} value={edition} onChange={onChange} />
      {actions}
    </div>
    {historyPanel}
    <article className="release-article">
    <div className="release-byline">
      {previewDraft ? '草稿仅编辑人员可见' : date ? <time dateTime={date}>发布于 {releaseTime(date)}</time> : '暂无发布记录'}
      {!previewDraft && edition !== '客户版' && doc.updated_by_name && <span>最后编辑 · {doc.updated_by_name}</span>}
    </div>
    {changed && <div className="release-preview-mode">
      <strong>{previewDraft ? '草稿预览 · 尚未发布' : date ? '当前发布稿' : '当前正文'}</strong>
      {hasCurrent && <button type="button" className="usp-button" onClick={() => setShowDraft(!showDraft)}>
        {previewDraft ? date ? '查看发布稿' : '查看当前正文' : '预览草稿'}
      </button>}
    </div>}
    <ReleaseMarkdown doc={doc} edition={edition} text={previewDraft ? draft : published} draft={previewDraft} />
    </article>
  </>;
}
