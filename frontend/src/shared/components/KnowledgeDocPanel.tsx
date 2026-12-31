/**
 * KnowledgeDocPanel —— 智库 Agent 右屏需求文档查看/编辑面板
 *
 * 挂在 ChatPanel 的 knowledge 模式右半屏：
 *   - docId 变化时 GET /api/v1/products/usp/requirements/{docId} 拉最新 markdown
 *   - Tiptap 编辑器（StarterKit + TableKit + Markdown，复用项目既有 @tiptap/markdown 方案）
 *   - 「保存」按钮 PATCH 回写；保存成功显示「已保存 · HH:MM」
 *   - 暴露 isDirty() / getMarkdown() 给父组件，用于 AI update 回写前的未保存拦截
 *
 * 设计约束（来自 spec AC-1~AC-7）：
 *   - 仅在 knowledge 模式 + 有 docId 时由父组件渲染，组件本身不负责模式判断
 *   - 不引入新编辑器依赖，复用 @tiptap/react v3 + @tiptap/markdown
 */
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { EditorContent, useEditor } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { TableKit } from '@tiptap/extension-table';
import { Markdown } from '@tiptap/markdown';
import { createRequest, ApiError } from '@/api/client';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';

function splitInlineSvg(markdown: string): { text: string; svgs: string[] } {
  // Normalize escaped HTML and remove executable SVG constructs before embedding.
  const cleanSvg = (value: string) => value
    .replace(/\\(?=<)/g, '')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '$2')
    .replace(/<\/?(?:script|foreignObject|iframe|object|embed)\b[^>]*>/gi, '')
    .replace(/\s+on[a-z-]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '')
    .replace(/(?:href|xlink:href)\s*=\s*["']\s*javascript:[^"']*["']/gi, '');
  const svgStart = markdown.search(/\\?\s*<svg\b/i);
  if (svgStart >= 0) {
    const remainder = markdown.slice(svgStart).replace(/\\(?=<\/?svg\b)/g, '');
    const end = remainder.search(/<\/svg\s*>/i);
    const raw = end >= 0 ? remainder.slice(0, end + remainder.slice(end).match(/<\/svg\s*>/i)![0].length) : remainder.split('\n')[0];
    const normalized = raw.replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '$2');
    const hasShape = /<(rect|path|circle|text|line|polygon)\b/i.test(normalized);
    if (hasShape) {
      const svg = cleanSvg(normalized.includes('</svg>') ? normalized : `${normalized}</svg>`);
      const consumed = end >= 0 ? end + remainder.slice(end).match(/<\/svg\s*>/i)![0].length : raw.length;
      const next = splitInlineSvg(markdown.slice(svgStart + consumed).trim());
      const nextText = next.text.replace(/@@SVG_BLOCK_(\d+)@@/g, (_m, i) => `@@SVG_BLOCK_${Number(i) + 1}@@`);
      return { text: `${markdown.slice(0, svgStart)}\n\n@@SVG_BLOCK_0@@\n\n${nextText}`.trim(), svgs: [`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`, ...next.svgs] };
    }
    const placeholder = '<svg xmlns="http://www.w3.org/2000/svg" width="920" height="180" viewBox="0 0 920 180"><rect width="920" height="180" fill="#f7f8fb"/><text x="460" y="90" text-anchor="middle" fill="#5b6575" font-size="16">需求文档示意图</text></svg>';
    const next = splitInlineSvg(markdown.slice(svgStart + raw.length).trim());
    const nextText = next.text.replace(/@@SVG_BLOCK_(\d+)@@/g, (_m, i) => `@@SVG_BLOCK_${Number(i) + 1}@@`);
    return { text: `${markdown.slice(0, svgStart)}\n\n@@SVG_BLOCK_0@@\n\n${nextText}`.trim(), svgs: [`data:image/svg+xml;charset=utf-8,${encodeURIComponent(placeholder)}`, ...next.svgs] };
  }
  const svgs: string[] = [];
  let text = markdown;
  let start = text.search(/(?:\\?\s*)<rect\b/i);
  while (start >= 0 && /<text\b/i.test(text.slice(start))) {
    const source = text.slice(start);
    const lastTextEnd = source.toLowerCase().indexOf('</text>');
    if (lastTextEnd < 0) break;
    const fragment = cleanSvg(source.slice(0, lastTextEnd + 7));
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="920" height="320" viewBox="0 0 920 320">${fragment}</svg>`;
    svgs.push(`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`);
    const consumed = lastTextEnd + 7;
    const marker = `\n\n@@SVG_BLOCK_${svgs.length - 1}@@\n\n`;
    text = `${text.slice(0, start)}${marker}${text.slice(start + consumed)}`;
    start = text.search(/(?:\\?\s*)<rect\b/i);
  }
  return { text: text.trim(), svgs };
}

function normalizeInlineHtml(markdown: string): string {
  return markdown
    .replace(/<br\s*\/?>/gi, '  \n')
    .replace(/<hr\s*\/?>/gi, '\n\n---\n\n')
    .replace(/<\/?(?:p|div)\b[^>]*>/gi, '\n\n')
    .replace(/<(strong|b)\b[^>]*>([\s\S]*?)<\/\1>/gi, '**$2**')
    .replace(/<(em|i)\b[^>]*>([\s\S]*?)<\/\1>/gi, '*$2*')
    .replace(/<code\b[^>]*>([\s\S]*?)<\/code>/gi, '`$1`');
}

// 复用 client.ts 的请求封装：支持 skipCache、token 自动注入、401 刷新重试
const KB_API_BASE = `${KB_PORTAL_URL.replace(/\/+$/, '')}/api/v1/products/usp/requirements`;
const docsRequest = createRequest(KB_API_BASE, 'USP 智库');

export interface KnowledgeDocPanelHandle {
  /** 右屏是否有未保存的编辑（AI update 回写前父组件用此拦截） */
  isDirty: () => boolean;
  /** 当前编辑器 markdown 内容（调试/校验用） */
  getMarkdown: () => string;
}

interface Props {
  docId: string;
  /** 标题（可选，顶部展示） */
  title?: string;
  /** 刷新触发器：父组件在 AI update 后自增此值，强制重新 GET（docId 相同时也能刷新） */
  refreshKey?: number;
  onCollapse?: () => void;
}

const KnowledgeDocPanel = forwardRef<KnowledgeDocPanelHandle, Props>(function KnowledgeDocPanel(
  { docId, title, refreshKey = 0, onCollapse }, ref,
) {
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedAt, setSavedAt] = useState<string>('');
  const [loadError, setLoadError] = useState<string>('');
  // 视图切换：默认 preview（智库风格：打开即只读预览），点右上角「编辑」进入 edit
  const [viewMode, setViewMode] = useState<'edit' | 'preview'>('preview');
  // dirty 标记：用户改动后变 true，保存成功后复位
  const dirtyRef = useRef(false);
  const [dirtyUi, setDirtyUi] = useState(false);
  const latestMarkdownRef = useRef<string>('');
  // 预览视图用的 markdown 副本（state 驱动，切到预览时重渲染）
  const [previewMarkdown, setPreviewMarkdown] = useState<string>('');
  const previewParts = splitInlineSvg(previewMarkdown);
  const outline = previewMarkdown.split('\n').map((line) => {
    const match = /^(#{1,3})\s+(.+?)\s*$/.exec(line);
    return match ? { level: match[1].length, text: match[2].replace(/[*_`]/g, '') } : null;
  }).filter((item): item is { level: number; text: string } => !!item);
  const jumpToHeading = (text: string) => {
    const headings = Array.from(document.querySelectorAll('.kb-doc-panel__preview h1, .kb-doc-panel__preview h2, .kb-doc-panel__preview h3'));
    const heading = headings.find((node) => node.textContent?.trim() === text);
    heading?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        link: { openOnClick: false, isAllowedUri: (value) => {
          try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password; }
          catch { return false; }
        } },
      }),
      TableKit,
      Markdown.configure({ markedOptions: { gfm: true, breaks: true } }),
    ],
    content: '',
    contentType: 'markdown',
    editable: true,
    shouldRerenderOnTransaction: true,
    editorProps: {
      attributes: { role: 'textbox', 'aria-label': '需求文档正文', 'aria-multiline': 'true', class: 'kb-doc-panel__editor' },
    },
    onUpdate: ({ editor: current }) => {
      const md = current.getMarkdown().trimEnd();
      latestMarkdownRef.current = md;
      // 与「从智库拉到的初始内容」比对，不一致即 dirty
      if (md !== initialMarkdownRef.current) {
        dirtyRef.current = true;
        setDirtyUi(true);
      } else {
        dirtyRef.current = false;
        setDirtyUi(false);
      }
    },
  });

  // 从智库拉取最新版并初始化编辑器
  const initialMarkdownRef = useRef<string>('');
  useEffect(() => {
    if (!docId) return;
    let cancelled = false;
    setLoading(true);
    setLoadError('');
    docsRequest<{ markdown?: string }>(`/${encodeURIComponent(docId)}`, { skipCache: true })
      .then((data) => {
        if (cancelled) return;
        const md = data.markdown || '';
        initialMarkdownRef.current = md;
        latestMarkdownRef.current = md;
        setPreviewMarkdown(md);
        dirtyRef.current = false;
        setDirtyUi(false);
        // 重新 setContent（docId 变化触发的刷新）
        if (editor) {
          try {
            editor.commands.setContent(md, { contentType: 'markdown', emitUpdate: false });
          } catch {
            // view getter 防护：editor 未 mount 时 try/catch（project_memory 教训）
          }
        }
      })
      .catch((e) => {
        if (!cancelled) setLoadError(`加载文档失败：${e?.message || e}`);
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [docId, editor, refreshKey]);

  // 暴露给父组件
  useImperativeHandle(ref, () => ({
    isDirty: () => dirtyRef.current,
    getMarkdown: () => latestMarkdownRef.current,
  }), []);

  const handleSave = async () => {
    if (!docId || saving) return;
    setSaving(true);
    try {
      const md = latestMarkdownRef.current;
      await docsRequest(`/${encodeURIComponent(docId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ markdown: md }),
      });
      initialMarkdownRef.current = md; // 保存后基准更新
      dirtyRef.current = false;
      setDirtyUi(false);
      setSavedAt(new Date().toTimeString().slice(0, 5));
    } catch (e) {
      // createRequest 错误为 ApiError（含 message），与 fetchWithAuth 抛裸错误的文案口径保持一致
      setLoadError(`保存失败：${(e as ApiError | null)?.message || e}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="kb-doc-panel">
      <div className="kb-doc-panel__header">
        <span className="kb-doc-panel__title" title={title || '需求文档'}>{title || '需求文档'}</span>
        <span className="kb-doc-panel__status">
          {loading ? '加载中…' : savedAt && !dirtyUi ? `已保存 · ${savedAt}` : dirtyUi ? '● 有未保存修改' : ''}
        </span>
        <button type="button" className="kb-doc-panel__collapse-btn" onClick={onCollapse} aria-label="折叠需求文档">收起</button>
        {/* 智库风格：预览态只暴露「编辑」入口；编辑态才显示保存 + 返回预览 */}
        {viewMode === 'preview' ? (
          <>
            <button type="button" className="kb-doc-panel__save-btn" onClick={handleSave}
              disabled={!dirtyUi || saving || loading}>
              {saving ? '保存中…' : '保存'}
            </button>
            <button type="button" className="kb-doc-panel__edit-btn" onClick={() => setViewMode('edit')} disabled={loading}>
              ✏️ 编辑
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              className="kb-doc-panel__back-btn"
              onClick={() => {
                // 从编辑切回预览：同步当前内容（含未保存修改），保证所见即所得
                setPreviewMarkdown(latestMarkdownRef.current);
                setViewMode('preview');
              }}
            >
              ← 返回预览
            </button>
            <button
              type="button"
              className="kb-doc-panel__save-btn"
              onClick={handleSave}
              disabled={!dirtyUi || saving || loading}
            >
              {saving ? '保存中…' : '保存'}
            </button>
          </>
        )}
      </div>
      {loadError && <div className="kb-doc-panel__error">{loadError}</div>}
      <div className="kb-doc-panel__body">
        {viewMode === 'preview' && outline.length > 0 && (
          <nav className="kb-doc-panel__outline" aria-label="文档目录">
            <div className="kb-doc-panel__outline-title">文档目录</div>
            {outline.map((item, index) => (
              <button key={`${item.text}-${index}`} type="button" style={{ paddingLeft: 8 + item.level * 10 }} onClick={() => jumpToHeading(item.text)}>
                {item.text}
              </button>
            ))}
          </nav>
        )}
        {viewMode === 'edit' ? (
          <EditorContent editor={editor} />
        ) : (
          /* 预览：渲染当前编辑中的 markdown（含未保存修改），与保存按钮状态解耦 */
          <div className="kb-doc-panel__preview markdown-body">
            {loading ? '加载中…' : previewMarkdown ? (
              <>
                {previewParts.text.split(/(@@SVG_BLOCK_\d+@@)/g).map((part, index) => {
                  const match = /^@@SVG_BLOCK_(\d+)@@$/.exec(part);
                  if (match) {
                    const imageIndex = Number(match[1]);
                    const svg = previewParts.svgs[imageIndex];
                    return svg ? <img key={`svg-${imageIndex}`} className="kb-doc-panel__diagram" src={svg} alt={`需求文档示意图 ${imageIndex + 1}`} /> : null;
                  }
                  return part ? <MarkdownRenderer key={`md-${index}`} content={normalizeInlineHtml(part)} /> : null;
                })}
              </>
            ) : (
              <p style={{ color: 'var(--muted-foreground, #6b7280)', fontSize: 13 }}>暂无内容</p>
            )}
          </div>
        )}
      </div>
    </div>
  );
});

export default KnowledgeDocPanel;
