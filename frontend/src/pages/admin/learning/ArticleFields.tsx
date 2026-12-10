import { useRef } from 'react';
import { Button, Collapse, Form, Input, Select } from 'antd';
import type { FormInstance } from 'antd';
import type { KnowledgePoint, SourceSnapshot } from '@/api/learning';
import ArticleMediaEditor from './ArticleMedia';

export default function ArticleFields({ form, prefix = [], sources, articleId, reviewId, onMediaBusyChange, mediaDisabled }: {
  form: FormInstance; prefix?: (string | number)[]; sources?: SourceSnapshot[];
  articleId?: string; reviewId?: string; onMediaBusyChange?: (busy: boolean) => void; mediaDisabled?: boolean;
}) {
  const points = (Form.useWatch([...prefix, 'key_points'], form) || []) as KnowledgePoint[];
  const usedIds = useRef(new Set<string>());
  points.forEach((point) => usedIds.current.add(point.id));
  const name = (field: string) => [...prefix, field];
  return <>
    <div className="learning-form-grid">
      <Form.Item label="文章标题" name={name('title')} rules={[{ required: true, whitespace: true }]}><Input maxLength={255} /></Form.Item>
      <Form.Item label="文章分类" name={name('category')} rules={[{ required: true, whitespace: true }]}><Input maxLength={80} /></Form.Item>
    </div>
    <Form.Item label="标签" name={name('tags')}><Select mode="tags" maxCount={10} /></Form.Item>
    <Form.Item label="知识结论" name={name('summary')} rules={[{ required: true, whitespace: true }]}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    <Form.Item label="适用条件" name={name('applicability')} rules={[{ required: true, whitespace: true }]}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    <Form.List name={name('key_points')} rules={[{ validator: async (_, value: KnowledgePoint[]) => {
      if (!value?.some((point) => point.text?.trim())) throw new Error('请填写核心知识点1');
    } }]}>{(fields, { add, remove }, { errors }) => <div className="learning-point-editor">
      {fields.map((field) => <div className="learning-point-card" key={field.key}>
        <Form.Item name={[field.name, 'id']} hidden><Input /></Form.Item>
        <Form.Item label={`核心知识点 ${field.name + 1}`} name={[field.name, 'text']}
          rules={field.name === 0 ? [{ required: true, whitespace: true }] : []}><Input.TextArea rows={3} maxLength={2000} /></Form.Item>
        {sources && <Collapse size="small" items={[{ key: 'evidence', label: '来源证据（选填，仅后台）', children: <>
          <Form.Item label="来源编号" name={[field.name, 'source_markers']}><Select mode="multiple" options={sources.map((source) => ({ value: source.marker, label: source.marker }))} /></Form.Item>
          <Form.Item label="来源依据摘录" name={[field.name, 'source_excerpt']}><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
        </> }]} />}
        <Button danger type="text" disabled={fields.length <= 1} onClick={() => remove(field.name)}>移除知识点{field.name + 1}</Button>
      </div>)}
      <Form.ErrorList errors={errors} />
      <Button type="dashed" disabled={fields.length >= 5} onClick={() => {
        const maximum = Math.max(0, ...Array.from(usedIds.current).map((identifier) => Number(identifier?.replace(/^KP/, '')) || 0));
        const identifier = `KP${maximum + 1}`;
        usedIds.current.add(identifier);
        add({ id: identifier, text: '', ...(sources ? { source_markers: [], source_excerpt: '' } : {}) });
      }}>添加知识点</Button>
    </div>}</Form.List>
    <Form.Item label="操作方法" name={name('method')}><Input.TextArea rows={5} maxLength={6000} /></Form.Item>
    <Form.Item label="注意事项" name={name('cautions')}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    <Form.Item label="示例" name={name('example')}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    {articleId && <Form.Item label="图片 / 视频（选填）" name={name('media')}>
      <ArticleMediaEditor key={articleId} articleId={articleId} reviewId={reviewId} onBusyChange={onMediaBusyChange} disabled={mediaDisabled} />
    </Form.Item>}
  </>;
}
