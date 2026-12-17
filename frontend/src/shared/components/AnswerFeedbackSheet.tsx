/**
 * 回答反馈弹层（1203 v1）。
 *
 * 原因单选 + 文字说明 + 可选截图（≤3 张）；v1 不提供用户侧补充答案入口，
 * 底部提示后续开放补充答案（审核通过有现金奖励）与优质反馈奖励。
 */
import { useEffect, useRef, useState } from 'react';
import { Popup, Textarea, Toast } from 'tdesign-mobile-react';
import { uploadFeedbackImage, type FeedbackReason } from '@/api/feedback';
import { toAppUrl } from '@/shared/utils/markdown';

const REASONS: Array<{ key: FeedbackReason; label: string }> = [
  { key: 'unsolved', label: '没解决我的问题' },
  { key: 'wrong', label: '答案不对' },
  { key: 'incomplete', label: '信息不全' },
  { key: 'other', label: '其他' },
];

export interface FeedbackPayload {
  reason: FeedbackReason;
  content: string;
  images: string[];
}

interface Props {
  visible: boolean;
  submitting?: boolean;
  onClose: () => void;
  onSubmit: (payload: FeedbackPayload) => void | Promise<void>;
  /** 用户选择「我来补充答案」：关闭弹层并进入知识补充页（标题由调用方预填） */
  onSupplement?: () => void;
}

export default function AnswerFeedbackSheet({ visible, submitting = false, onClose, onSubmit, onSupplement }: Props) {
  const [reason, setReason] = useState<FeedbackReason | ''>('');
  const [content, setContent] = useState('');
  const [images, setImages] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);

  // 每次打开重置表单
  useEffect(() => {
    if (visible) {
      setReason('');
      setContent('');
      setImages([]);
      setUploading(false);
    }
  }, [visible]);

  const pickFiles = async (files: FileList | null) => {
    const room = 3 - images.length;
    const list = Array.from(files || [])
      .filter((f) => f.type.startsWith('image/'))
      .slice(0, Math.max(0, room));
    if (!list.length) return;
    setUploading(true);
    try {
      const urls: string[] = [];
      for (const f of list) urls.push(await uploadFeedbackImage(f));
      setImages((prev) => [...prev, ...urls].slice(0, 3));
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '图片上传失败', theme: 'error' });
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const submit = async () => {
    if (!reason) {
      Toast({ message: '请选择反馈原因', theme: 'warning' });
      return;
    }
    await onSubmit({ reason, content: content.trim(), images });
  };

  return (
    <Popup visible={visible} placement="bottom" onClose={onClose} showOverlay>
      <div className="fb-sheet">
        <div className="fb-sheet__title">回答反馈</div>
        <div className="fb-sheet__sub">哪里不满意？你的反馈会帮助我们改进答案</div>

        <div className="fb-sheet__reasons">
          {REASONS.map((r) => (
            <button
              key={r.key}
              type="button"
              className={`fb-sheet__reason${reason === r.key ? ' is-active' : ''}`}
              onClick={() => setReason(r.key)}
            >
              {r.label}
            </button>
          ))}
        </div>

        <Textarea
          value={content}
          maxlength={500}
          autosize={{ minRows: 3, maxRows: 6 }}
          placeholder="可以补充说明（选填）：哪里不对、你期望的答案是什么"
          onChange={(v) => setContent(String(v))}
        />

        <div className="fb-sheet__images">
          {images.map((u) => (
            <div key={u} className="fb-sheet__thumb">
              <img src={toAppUrl(u)} alt="反馈截图" />
              <button
                type="button"
                aria-label="移除截图"
                onClick={() => setImages((prev) => prev.filter((x) => x !== u))}
              >
                ×
              </button>
            </div>
          ))}
          {images.length < 3 && (
            <button
              type="button"
              className="fb-sheet__add"
              disabled={uploading}
              onClick={() => fileRef.current?.click()}
            >
              {uploading ? '上传中…' : '+ 截图'}
            </button>
          )}
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            multiple
            hidden
            onChange={(e) => void pickFiles(e.target.files)}
          />
        </div>

        <button
          type="button"
          className="fb-sheet__submit"
          disabled={submitting || uploading || !reason}
          onClick={() => void submit()}
        >
          {submitting ? '提交中…' : '提交反馈'}
        </button>
        {onSupplement && (
          <button
            type="button"
            className="fb-sheet__supplement"
            onClick={onSupplement}
          >
            我来补充答案 →
          </button>
        )}
        <div className="fb-sheet__note">
          补充答案经审核采纳后有现金奖励，由审核人按质量定档；优质反馈也有机会获得奖励。
        </div>
      </div>
    </Popup>
  );
}
