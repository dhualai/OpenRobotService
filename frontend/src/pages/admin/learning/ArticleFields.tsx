import { useRef, type SyntheticEvent } from 'react';
import { Button, Collapse, Form, Input, Select } from 'antd';
import type { FormInstance } from 'antd';
import type { ArticleMedia, KnowledgePoint, SourceSnapshot } from '@/api/learning';
import ArticleMediaEditor, { ArticleImageInsertButton, inlineMediaToken } from './ArticleMedia';

function InlineTextArea({ form, path, fieldName, label, articleId, reviewId, media, onMediaChange, onMediaBusyChange, onContentChanged,
  disabled, rows, maxLength, rules }: {
  form: FormInstance; path: (string | number)[]; fieldName?: (string | number)[]; label: string; articleId?: string; reviewId?: string;
  media: ArticleMedia[]; onMediaChange: (media: ArticleMedia[]) => void;
  onMediaBusyChange?: (busy: boolean) => void; onContentChanged?: () => void; disabled?: boolean; rows: number; maxLength: number;
  rules?: { required?: boolean; whitespace?: boolean }[];
}) {
  const textArea = useRef<HTMLTextAreaElement | null>(null);
  const selection = useRef({ start: 0, end: 0 });
  const rememberSelection = (event: SyntheticEvent<HTMLTextAreaElement>) => {
    textArea.current = event.currentTarget;
    selection.current = { start: event.currentTarget.selectionStart, end: event.currentTarget.selectionEnd };
  };
  const insert = (item: Parameters<typeof inlineMediaToken>[0]) => {
    const current = String(form.getFieldValue(path) || '');
    const start = Math.min(selection.current.start, current.length);
    const end = Math.min(selection.current.end, current.length);
    const token = inlineMediaToken(item);
    form.setFieldValue(path, `${current.slice(0, start)}${token}${current.slice(end)}`);
    onContentChanged?.();
    window.setTimeout(() => {
      const input = textArea.current;
      if (!input) return;
      const cursor = start + token.length;
      input.focus(); input.setSelectionRange(cursor, cursor);
      selection.current = { start: cursor, end: cursor };
    });
  };
  return <Form.Item label={label} name={fieldName || path} rules={rules} extra={articleId ?
    <ArticleImageInsertButton articleId={articleId} reviewId={reviewId} media={media} onChange={onMediaChange}
      onBusyChange={onMediaBusyChange} onInserted={insert} disabled={disabled} label={label} /> : undefined}>
    <Input.TextArea rows={rows} maxLength={maxLength} onFocus={rememberSelection} onClick={rememberSelection} onKeyUp={rememberSelection} onBlur={rememberSelection} />
  </Form.Item>;
}

export default function ArticleFields({ form, prefix = [], sources, articleId, reviewId, onMediaBusyChange, mediaDisabled, onContentChanged }: {
  form: FormInstance; prefix?: (string | number)[]; sources?: SourceSnapshot[];
  articleId?: string; reviewId?: string; onMediaBusyChange?: (busy: boolean) => void; mediaDisabled?: boolean; onContentChanged?: () => void;
}) {
  const points = (Form.useWatch([...prefix, 'key_points'], form) || []) as KnowledgePoint[];
  const media = (Form.useWatch([...prefix, 'media'], form) || []) as ArticleMedia[];
  const usedIds = useRef(new Set<string>());
  points.forEach((point) => usedIds.current.add(point.id));
  const name = (field: string) => [...prefix, field];
  const changeMedia = (next: ArticleMedia[]) => form.setFieldValue(name('media'), next);
  const textAreaProps = { form, articleId, reviewId, media, onMediaChange: changeMedia, onMediaBusyChange,
    onContentChanged, disabled: mediaDisabled };
  return <>
    <div className="learning-form-grid">
      <Form.Item label="文章标题" name={name('title')} rules={[{ required: true, whitespace: true }]}><Input maxLength={255} /></Form.Item>
      <Form.Item label="文章分类" name={name('category')} rules={[{ required: true, whitespace: true }]}><Input maxLength={80} /></Form.Item>
    </div>
    <Form.Item label="标签" name={name('tags')}><Select mode="tags" maxCount={10} /></Form.Item>
    <InlineTextArea {...textAreaProps} path={name('summary')} label="知识结论" rows={3} maxLength={4000} rules={[{ required: true, whitespace: true }]} />
    <InlineTextArea {...textAreaProps} path={name('applicability')} label="适用条件" rows={3} maxLength={4000} rules={[{ required: true, whitespace: true }]} />
    <Form.List name={name('key_points')} rules={[{ validator: async (_, value: KnowledgePoint[]) => {
      if (!value?.some((point) => point.text?.trim())) throw new Error('请填写核心知识点1');
    } }]}>{(fields, { add, remove }, { errors }) => <div className="learning-point-editor">
      {fields.map((field) => <div className="learning-point-card" key={field.key}>
        <Form.Item name={[field.name, 'id']} hidden><Input /></Form.Item>
        <InlineTextArea {...textAreaProps} path={[...prefix, 'key_points', field.name, 'text']} fieldName={[field.name, 'text']} label={`核心知识点 ${field.name + 1}`} rows={3} maxLength={2000}
          rules={field.name === 0 ? [{ required: true, whitespace: true }] : []} />
        {sources && <Collapse size="small" items={[{ key: 'evidence', label: '来源证据（选填，仅后台）', children: <>
          <Form.Item label="来源编号" name={[field.name, 'source_markers']}><Select mode="multiple" options={sources.map((source) => ({ value: source.marker, label: source.marker }))} /></Form.Item>
          <Form.Item label="来源依据摘录" name={[field.name, 'source_excerpt']}><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
        </> }]} />}
        <Button danger type="text" disabled={mediaDisabled || fields.length <= 1} onClick={() => remove(field.name)}>移除知识点{field.name + 1}</Button>
      </div>)}
      <Form.ErrorList errors={errors} />
      <Button type="dashed" disabled={mediaDisabled || fields.length >= 5} onClick={() => {
        const maximum = Math.max(0, ...Array.from(usedIds.current).map((identifier) => Number(identifier?.replace(/^KP/, '')) || 0));
        const identifier = `KP${maximum + 1}`;
        usedIds.current.add(identifier);
        add({ id: identifier, text: '', ...(sources ? { source_markers: [], source_excerpt: '' } : {}) });
      }}>添加知识点</Button>
    </div>}</Form.List>
    <InlineTextArea {...textAreaProps} path={name('method')} label="操作方法" rows={5} maxLength={6000} />
    <InlineTextArea {...textAreaProps} path={name('cautions')} label="注意事项" rows={3} maxLength={4000} />
    <InlineTextArea {...textAreaProps} path={name('example')} label="示例" rows={3} maxLength={4000} />
    {articleId && <Form.Item label="图片 / 视频（选填）" name={name('media')}>
      <ArticleMediaEditor key={articleId} articleId={articleId} reviewId={reviewId} onBusyChange={onMediaBusyChange} disabled={mediaDisabled} />
    </Form.Item>}
  </>;
}
