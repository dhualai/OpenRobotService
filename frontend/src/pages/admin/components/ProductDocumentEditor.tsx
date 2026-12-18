import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { X } from 'lucide-react';
import { fetchProductDocuments, importProductDocument, saveProductDocument, summarizeProductDocument, type DocumentImport, type DocumentKind, type DocumentProduct, type DocumentSource, type ProductDocument } from '@/api/productDocuments';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';

type Props = { product: DocumentProduct; versionId: string; kind: DocumentKind; document?: ProductDocument; uploadFirst?: boolean; onClose: () => void; onSaved: (document: ProductDocument) => void };

export default function ProductDocumentEditor({ product, versionId, kind, document: initialDocument, uploadFirst, onClose, onSaved }: Props) {
  const [base, setBase] = useState(initialDocument);
  const [title, setTitle] = useState(initialDocument?.title || '');
  const [content, setContent] = useState(initialDocument?.content || '');
  const [source, setSource] = useState<DocumentSource | null>(initialDocument?.source || null);
  const [imported, setImported] = useState<DocumentImport | null>(null);
  const [aiDraft, setAiDraft] = useState<{ content: string; source: DocumentSource | null; title: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [comparison, setComparison] = useState<ProductDocument | null>(null);
  const [preview, setPreview] = useState(false);
  const active = useRef(true);
  const dialogRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const label = kind === 'technical' ? '技术方案文档' : '测试文档';

  useEffect(() => {
    active.current = true;
    const previousFocus = window.document.activeElement;
    if (uploadFirst) fileRef.current?.focus();
    else dialogRef.current?.querySelector<HTMLInputElement>('input[type="text"]')?.focus();
    return () => { active.current = false; if (previousFocus instanceof HTMLElement) previousFocus.focus(); };
  }, [uploadFirst]);

  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (!busy) onClose();
    }
    if (event.key !== 'Tab') return;
    const controls = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), textarea:not([disabled])');
    if (!controls?.length) { event.preventDefault(); return; }
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && window.document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && window.document.activeElement === last) { event.preventDefault(); first.focus(); }
  };

  const upload = async (file: File) => {
    if (busy) return;
    if (!/\.(docx|pdf|md|markdown|txt)$/i.test(file.name) || file.size > 30 * 1024 * 1024 || file.size === 0) {
      setError('请选择非空 DOCX、文字 PDF、Markdown 或 TXT 文件，最大 30MB');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await importProductDocument(product, versionId, file);
      if (active.current) { setImported(result); setAiDraft(null); }
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : '文档上传失败，正文未修改');
    } finally { if (active.current) setBusy(false); }
  };

  const summarize = async () => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const draftTitle = title.trim() || imported?.title || label;
      const result = await summarizeProductDocument(product, versionId, { kind, title: draftTitle, content: imported?.content || content });
      if (active.current) setAiDraft({ content: result.content, source: imported?.source || source, title: draftTitle });
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : 'AI 整理失败，正文未修改');
    } finally { if (active.current) setBusy(false); }
  };

  const save = async () => {
    if (busy || needsRefresh || !title.trim()) return;
    setBusy(true);
    setError('');
    try {
      const saved = await saveProductDocument(product, versionId, { kind, title: title.trim(), content, source_id: source?.id || null, revision: base?.revision }, base?.id);
      if (active.current) onSaved(saved);
    } catch (failure) {
      if (!active.current) return;
      if (failure && typeof failure === 'object' && 'statusCode' in failure && failure.statusCode === 409 && base) {
        setNeedsRefresh(true);
        setError('保存冲突：文档已被他人修改，草稿已保留，请载入最新版本比较后再保存');
      } else setError(failure instanceof Error ? failure.message : '保存失败，草稿已保留');
    } finally { if (active.current) setBusy(false); }
  };

  const refresh = async () => {
    setBusy(true);
    setError('');
    try {
      const latest = await fetchProductDocuments(product, versionId);
      if (!active.current) return;
      const current = latest.items.find((item) => item.id === base?.id);
      if (!current || !latest.can_edit) throw new Error('文档已删除或已无编辑权限，草稿已保留');
      setBase(current);
      setComparison(current);
      setNeedsRefresh(false);
    } catch (failure) {
      if (active.current) setError(failure instanceof Error ? failure.message : '刷新失败，草稿已保留');
    } finally { if (active.current) setBusy(false); }
  };

  return <div className="usp-editor-backdrop">
    <div className="usp-editor usp-document-editor" role="dialog" aria-modal="true" aria-label={`编辑${label}`} ref={dialogRef} onKeyDown={keys} tabIndex={-1}>
      <div className="usp-card__header"><h2>{label} · {product.toUpperCase()} v{versionId}</h2><button className="usp-icon-button" type="button" disabled={busy} aria-label="关闭文档编辑" onClick={onClose}><X size={18} /></button></div>
      <p className="usp-hint">上传和 AI 仅生成预览，点击采用后进入编辑区，最后点击“保存文档”才更新当前版本。</p>
      <label className="usp-release-field">文档标题<input type="text" aria-label="文档标题" value={title} maxLength={200} disabled={busy} onChange={(event) => setTitle(event.target.value)} /></label>
      <label className="usp-document-upload">上传文档或会议纪要<input ref={fileRef} aria-label="上传文档或会议纪要" type="file" accept=".docx,.pdf,.md,.markdown,.txt" disabled={busy} onChange={(event) => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ''; if (file) void upload(file); }} /><small>支持 DOCX、文字 PDF、Markdown、TXT，最大 30MB；扫描 PDF 暂不支持 OCR。</small></label>
      {imported && <section className="usp-document-draft" aria-label="上传内容预览"><h3>上传内容预览 · {imported.source.filename}</h3><pre>{imported.content}</pre><button className="usp-button" type="button" disabled={busy} onClick={() => { setContent(imported.content); setSource(imported.source); if (!title.trim()) setTitle(imported.title); setImported(null); setAiDraft(null); }}>采用上传内容</button></section>}
      <button className="usp-button" type="button" disabled={busy || !(imported?.content || content).trim()} onClick={() => { void summarize(); }}>AI 提炼核心内容</button>
      <p className="usp-hint">提炼结论、{kind === 'test' ? '测试范围、用例与结果' : '技术方案'}、关键决策、影响与待办；未明确的负责人、时间列为待确认。请先移除不应提交给 AI 的敏感内容。</p>
      {aiDraft && <section className="usp-document-draft" aria-label="AI 草稿预览"><h3>AI 草稿预览，请审阅</h3><pre>{aiDraft.content}</pre><button className="usp-button" type="button" disabled={busy} onClick={() => { setContent(aiDraft.content); setSource(aiDraft.source); if (!title.trim()) setTitle(aiDraft.title); setAiDraft(null); setImported(null); }}>采用 AI 草稿</button></section>}
      <label className="usp-release-field">文档正文<textarea aria-label="文档正文" rows={14} value={content} maxLength={65536} disabled={busy} onChange={(event) => setContent(event.target.value)} /></label>
      <p className="usp-hint">支持 Markdown，正文最多 65536 字符 / 128 KiB。{source && `关联原件：${source.filename}`}</p>
      <button className="usp-button" type="button" aria-expanded={preview} onClick={() => setPreview(!preview)}>{preview ? '收起正文预览' : '预览当前正文'}</button>
      {preview && <section className="usp-managed-documents__preview" aria-label="当前正文预览"><MarkdownRenderer content={content || '暂无正文'} compact /></section>}
      {comparison && <section className="usp-document-draft" aria-label="服务器最新文档"><h3>服务器最新文档 · {comparison.updated_by_name}</h3><p>{comparison.title}</p><pre>{comparison.content}</pre><p className="usp-hint">你的草稿未替换，请核对差异并手动合并后保存。</p></section>}
      {error && <p className="usp-error" role="alert">{error}</p>}
      {needsRefresh && <button className="usp-button" type="button" disabled={busy} onClick={() => { void refresh(); }}>载入最新版本比较</button>}
      <div className="usp-editor__actions"><button className="usp-button" type="button" disabled={busy} onClick={onClose}>取消</button><button className="usp-button usp-button--primary" type="button" disabled={busy || needsRefresh || !title.trim()} onClick={() => { void save(); }}>{busy ? '正在处理…' : '保存文档'}</button></div>
    </div>
  </div>;
}
