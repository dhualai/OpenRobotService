import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Image, Input, Space, Spin } from 'antd';
import { getLearningMediaUrl, uploadLearningMedia, type ArticleMedia } from '@/api/learning';
import './learning-media.css';

const INLINE_MEDIA_RE = /!\[([^\]]*)\]\(media:\/\/([a-f0-9]{32}\.(?:png|jpg|jpeg|gif|webp))\)/g;

export function inlineMediaToken(item: ArticleMedia) {
  const alt = (item.caption || item.name).replace(/[\[\]]/g, '').trim() || '文章图片';
  return `![${alt}](media://${item.id})`;
}

export function extractInlineMediaIds(values: string[]) {
  const ids = new Set<string>();
  values.forEach((value) => {
    INLINE_MEDIA_RE.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = INLINE_MEDIA_RE.exec(value || '')) !== null) ids.add(match[2]);
  });
  return [...ids];
}

export function replaceInlineMediaTokens(value: string, urls: Record<string, string>) {
  INLINE_MEDIA_RE.lastIndex = 0;
  return (value || '').replace(INLINE_MEDIA_RE, (_full, alt, id) => {
    const url = urls[id];
    return url ? `![${alt}](${url})` : alt || '图片';
  });
}

export function useInlineMediaUrls(values: string[], articleId?: string, reviewId?: string) {
  const contentKey = values.join('\u0000');
  const ids = useMemo(() => extractInlineMediaIds(values), [contentKey]);
  const idKey = ids.join(',');
  const [urls, setUrls] = useState<Record<string, string>>({});
  useEffect(() => {
    let active = true;
    setUrls({});
    if (!articleId || !idKey) return () => { active = false; };
    Promise.all(idKey.split(',').map(async (id) => {
      try {
        const result = await getLearningMediaUrl(articleId, id, reviewId);
        return [id, result.url] as const;
      } catch {
        return [id, ''] as const;
      }
    })).then((entries) => {
      if (active) setUrls(Object.fromEntries(entries));
    });
    return () => { active = false; };
  }, [articleId, reviewId, idKey]);
  return urls;
}

function MediaItem({ item, articleId, reviewId, previewUrl }: { item: ArticleMedia; articleId: string; reviewId?: string; previewUrl?: string }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    setUrl(previewUrl || ''); setError('');
    if (previewUrl) return;
    getLearningMediaUrl(articleId, item.id, reviewId).then((result) => { if (active) setUrl(result.url); })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : '媒体加载失败'); });
    return () => { active = false; };
  }, [articleId, item.id, reviewId, retry, previewUrl]);
  return <figure className="learning-media-item">
    {error ? <Alert type="warning" showIcon message={error} action={<Button onClick={() => setRetry((current) => current + 1)}>重试加载</Button>} />
      : !url ? <Spin aria-label={`正在加载${item.name}`} />
        : item.kind === 'image' ? <Image src={url} alt={item.caption || item.name} onError={() => setError('图片加载失败，请重试加载')} />
          : <video src={url} controls playsInline preload="metadata" aria-label={item.caption || item.name}
            onError={() => setError('视频加载失败，请重试加载；若格式不受浏览器支持，请转为 H.264 MP4')} />}
    <figcaption>{item.caption || item.name}</figcaption>
  </figure>;
}

export function ArticleMediaGallery({ media = [], articleId, reviewId, previewUrls = {} }: {
  media?: ArticleMedia[]; articleId?: string; reviewId?: string; previewUrls?: Record<string, string>;
}) {
  if (!media.length || !articleId) return null;
  return <section className="learning-media-gallery" aria-label="文章图片与视频">
    <h3>图片与视频</h3>
    {media.map((item) => <MediaItem key={item.id} item={item} articleId={articleId} reviewId={reviewId} previewUrl={previewUrls[item.id]} />)}
  </section>;
}

export function ArticleImageInsertButton({ articleId, reviewId, media = [], onChange, onBusyChange, onInserted,
  disabled = false, label }: {
  articleId: string; reviewId?: string; media?: ArticleMedia[]; onChange: (media: ArticleMedia[]) => void;
  onBusyChange?: (busy: boolean) => void; onInserted: (item: ArticleMedia) => void; disabled?: boolean; label: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const active = useRef(true);
  const uploading = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const upload = async (file: File) => {
    if (uploading.current || disabled || media.length >= 20) return;
    uploading.current = true; setBusy(true); setError(''); onBusyChange?.(true);
    try {
      const item = await uploadLearningMedia(articleId, file, reviewId);
      if (item.kind !== 'image') throw new Error('正文中只能插入图片，请选择图片文件');
      if (active.current) { onChange([...media, item]); onInserted(item); }
    } catch (cause) {
      if (active.current) setError(cause instanceof Error ? cause.message : '图片上传失败，请重试');
    } finally {
      uploading.current = false;
      if (active.current) { setBusy(false); onBusyChange?.(false); }
    }
  };
  return <span className="learning-inline-media-control">
    <input ref={input} type="file" hidden accept=".png,.jpg,.jpeg,.gif,.webp" aria-label={`上传${label}中的图片`} disabled={disabled || busy}
      onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void upload(file); }} />
    <Button type="link" size="small" loading={busy} disabled={disabled || busy || media.length >= 20}
      aria-label={`在${label}中插入图片`} onClick={() => input.current?.click()}>插入图片</Button>
    {error && <span className="learning-error-text" role="alert">{error}</span>}
  </span>;
}

export default function ArticleMediaEditor({ articleId, reviewId, value = [], onChange, onBusyChange, disabled = false }: {
  articleId: string; reviewId?: string; value?: ArticleMedia[]; onChange?: (media: ArticleMedia[]) => void;
  onBusyChange?: (busy: boolean) => void; disabled?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const active = useRef(true);
  const uploading = useRef(false);
  const previewUrls = useRef<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { active.current = true; return () => {
    active.current = false;
    Object.values(previewUrls.current).forEach((url) => URL.revokeObjectURL(url));
  }; }, []);
  const upload = async (file: File) => {
    if (uploading.current || disabled || value.length >= 20) return;
    uploading.current = true; setBusy(true); setError(''); onBusyChange?.(true);
    try {
      const item = await uploadLearningMedia(articleId, file, reviewId);
      if (active.current) { previewUrls.current[item.id] = URL.createObjectURL(file); onChange?.([...value, item]); }
    } catch (cause) { if (active.current) setError(cause instanceof Error ? cause.message : '媒体上传失败，请重试'); }
    finally { uploading.current = false; if (active.current) { setBusy(false); onBusyChange?.(false); } }
  };
  return <div className="learning-media-editor">
    {error && <Alert type="error" role="alert" showIcon message={error} />}
    {value.map((item, index) => <div className="learning-media-edit-item" key={item.id}>
      <Space wrap><strong>{item.kind === 'image' ? '图片' : '视频'} {index + 1}</strong><span>{item.name}</span>
        <Button danger disabled={disabled || busy} onClick={() => {
          if (previewUrls.current[item.id]) { URL.revokeObjectURL(previewUrls.current[item.id]); delete previewUrls.current[item.id]; }
          onChange?.(value.filter((entry) => entry.id !== item.id));
        }}>移除媒体{index + 1}</Button>
        <Button disabled={disabled || busy || index === 0} onClick={() => {
          const next = [...value]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; onChange?.(next);
        }}>上移媒体{index + 1}</Button></Space>
      <Input aria-label={`媒体说明${index + 1}`} placeholder="图片 / 视频说明（选填）" maxLength={1000} value={item.caption}
        disabled={disabled || busy} onChange={(event) => onChange?.(value.map((entry) => entry.id === item.id ? { ...entry, caption: event.target.value } : entry))} />
    </div>)}
    <input ref={input} type="file" hidden aria-label="上传图片或视频" accept=".png,.jpg,.jpeg,.gif,.webp,.mp4,.webm" disabled={disabled || busy}
      onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void upload(file); }} />
    <Button type="dashed" loading={busy} disabled={disabled || busy || value.length >= 20} onClick={() => input.current?.click()}>添加图片 / 视频</Button>
    <p className="learning-muted">最多20个；图片最大10MB，视频最大100MB。推荐 H.264 编码 MP4。请先遮盖身份、项目及私有配置。上传后请保存文章；移除不影响历史版本。</p>
    <ArticleMediaGallery media={value} articleId={articleId} reviewId={reviewId} previewUrls={previewUrls.current} />
  </div>;
}
