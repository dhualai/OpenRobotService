// 知识补充富文本编辑器（复用于：补充工单接单人编辑 + 用户自助知识补充）。
// 能力与知识补充工单完全一致：富文本/Markdown、粘贴/拖拽/插入图片、上传文档转换插入、预览。
import { useRef, useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import ArchiveReportRichEditor, {
  type ArchiveReportRichEditorHandle,
} from '@/shared/components/ArchiveReportRichEditor';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import { uploadCommentAttachment } from '@/api/ticket';
import { convertSupplementDocument } from '@/api/kbSupplement';

const CSS = `
.kbe-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }
.kbe-btn { border: 1px solid #e5e7eb; background: #fff; border-radius: 8px; padding: 5px 12px; font-size: 13px; color: #374151; cursor: pointer; }
.kbe-btn:disabled { opacity: .5; cursor: not-allowed; }
.kbe-tip { font-size: 12px; color: #94a3b8; }
.kbe-preview { border: 1px solid #eef2f7; background: #fff; border-radius: 10px; padding: 12px 12px 2px; font-size: 14px; line-height: 1.75; overflow-wrap: break-word; }
.kbe-preview img { max-width: 100%; height: auto; border-radius: 8px; }
.kbe-preview-hint { text-align: center; color: #9ca3af; font-size: 14px; padding: 30px 0; }
.kbe-preview-toggle { margin-left: auto; border: 1px solid #bfdbfe; background: #eff6ff; color: #1d4ed8; border-radius: 8px; padding: 5px 12px; font-size: 13px; cursor: pointer; }
.kbe-preview-toggle.on { background: #2563eb; color: #fff; }
`;

interface Props {
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
}

export default function KbSupplementEditor({ value, onChange, readOnly = false }: Props) {
  const editorRef = useRef<ArchiveReportRichEditorHandle | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const docInputRef = useRef<HTMLInputElement | null>(null);
  const [uploading, setUploading] = useState(false);
  const [converting, setConverting] = useState(false);
  const [previewMode, setPreviewMode] = useState(false);

  const handleUploadImages = async (files: File[]) => {
    if (!files.length || uploading) return;
    setUploading(true);
    try {
      const inserts: { path: string; name: string }[] = [];
      for (const f of files) {
        const objectPath = await uploadCommentAttachment(f, `kb-supplement-${Date.now()}`);
        inserts.push({ path: objectPath, name: f.name });
      }
      if (editorRef.current) {
        editorRef.current.insertImages(inserts);
      } else {
        const md = inserts
          .map(({ path, name }) => `![${name}](/api/tasks/attachments/download?path=${encodeURIComponent(path)})`)
          .join('\n');
        onChange(`${value || ''}${value?.trim() ? '\n' : ''}${md}\n`);
      }
    } catch (e) {
      Toast({ message: `图片上传失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setUploading(false);
    }
  };

  const handleUploadDoc = async (file: File | null) => {
    if (!file || converting) return;
    const MAX_BYTES = 30 * 1024 * 1024;
    if (file.size > MAX_BYTES) {
      Toast({ message: '文档不能超过 30MB', theme: 'warning' });
      return;
    }
    setConverting(true);
    try {
      const doc = await convertSupplementDocument(file);
      if (!doc?.markdown) throw new Error('转换结果为空');
      const enc = encodeURIComponent(doc.object_path)
        .replace(/\(/g, '%28').replace(/\)/g, '%29');
      const origLink = doc.object_path
        ? `\n\n原件：[${file.name}](/api/tasks/attachments/download?path=${enc})\n`
        : '\n';
      const text = `## 文档：${file.name}\n\n${doc.markdown}${origLink}`;
      if (editorRef.current) {
        editorRef.current.insertMarkdown(text);
      } else {
        onChange(`${value || ''}${value?.trim() ? '\n\n' : ''}${text}`);
      }
      const bits = [`已插入「${file.name}」`];
      if (doc.images > 0) bits.push(`含 ${doc.images} 张图片`);
      if (doc.truncated) bits.push('内容较长，已截断');
      Toast({ message: bits.join('，'), theme: 'success' });
      if (!doc.object_path) {
        Toast({ message: '原件留底失败，正文已插入（建议另存原件）', theme: 'warning' });
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '';
      Toast({ message: `文档转换失败：${msg || '请换一个文件重试'}`, theme: 'error' });
    } finally {
      setConverting(false);
    }
  };

  return (
    <div>
      <style>{CSS}</style>
      {!readOnly && (
        <div className="kbe-bar">
          <button
            type="button"
            className="kbe-btn"
            onClick={() => imageInputRef.current?.click()}
            disabled={uploading || converting}
          >
            {uploading ? '上传中…' : '＋ 插入图片'}
          </button>
          <button
            type="button"
            className="kbe-btn"
            onClick={() => docInputRef.current?.click()}
            disabled={uploading || converting}
          >
            {converting ? '转换中…' : '＋ 上传文档'}
          </button>
          <span className="kbe-tip">文档支持 docx / pdf / txt / md（≤30MB），转换后插入正文，原件留底</span>
          <button
            type="button"
            className={`kbe-preview-toggle${previewMode ? ' on' : ''}`}
            onClick={() => setPreviewMode((v) => !v)}
            disabled={!value.trim()}
          >
            {previewMode ? '← 返回编辑' : '预览效果'}
          </button>
          <input
            ref={imageInputRef}
            type="file"
            accept="image/*"
            multiple
            style={{ display: 'none' }}
            onChange={(e) => {
              const files = Array.from(e.target.files || []);
              e.target.value = '';
              void handleUploadImages(files);
            }}
          />
          <input
            ref={docInputRef}
            type="file"
            accept=".docx,.pdf,.txt,.md,.markdown"
            style={{ display: 'none' }}
            onChange={(e) => {
              const file = (e.target.files || [])[0] || null;
              e.target.value = '';
              void handleUploadDoc(file);
            }}
          />
        </div>
      )}
      {/* 编辑器保持挂载（预览时隐藏），切回编辑不丢光标与撤销栈 */}
      <div style={{ display: previewMode ? 'none' : undefined }}>
        <ArchiveReportRichEditor
          ref={editorRef}
          value={value}
          onChange={onChange}
          readOnly={readOnly}
          onUploadImages={readOnly ? undefined : handleUploadImages}
        />
      </div>
      {previewMode && (
        <div className="kbe-preview">
          {value.trim()
            ? <MarkdownRenderer content={value} />
            : <div className="kbe-preview-hint">还没有内容</div>}
        </div>
      )}
    </div>
  );
}
