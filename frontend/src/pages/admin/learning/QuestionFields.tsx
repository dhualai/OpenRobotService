import { Button, Form, Input, Select, Space } from 'antd';
import type { FormInstance } from 'antd';
import { DIFFICULTIES, QUESTION_TYPES, type QuestionContent, type QuestionType } from '@/api/learning';

export const emptyQuestion = (): QuestionContent => ({ question_type: 'single_choice', difficulty: 'medium', stem: '',
  options: [{ key: 'A', text: '' }, { key: 'B', text: '' }], correct_answer: [], explanation: '', point_ids: [], source_excerpt: '' });

export default function QuestionFields({ form, prefix = [], path, points }: {
  form: FormInstance; prefix?: (string | number)[]; path?: (string | number)[]; points: { id: string; text: string }[];
}) {
  const absolute = path ?? prefix;
  const current: QuestionContent | undefined = Form.useWatch((values) => absolute.reduce((value, key) => value?.[key], values), form);
  const type = current?.question_type || 'single_choice';
  const options = current?.options || [];
  const name = (field: string) => [...prefix, field];
  const fieldPath = (field: string) => [...absolute, field];
  return <>
    <div className="learning-form-grid">
      <Form.Item label="题型" name={name('question_type')} rules={[{ required: true }]}>
        <Select options={Object.entries(QUESTION_TYPES).map(([value, label]) => ({ value, label }))} onChange={(value: QuestionType) => {
          if (value === 'true_false' || type === 'true_false') {
            form.setFieldValue(fieldPath('options'), value === 'true_false'
              ? [{ key: 'T', text: '正确' }, { key: 'F', text: '错误' }]
              : [{ key: 'A', text: '' }, { key: 'B', text: '' }]);
            form.setFieldValue(fieldPath('correct_answer'), []);
          } else if (value === 'single_choice') {
            form.setFieldValue(fieldPath('correct_answer'), (form.getFieldValue(fieldPath('correct_answer')) || []).slice(0, 1));
          }
        }} />
      </Form.Item>
      <Form.Item label="难度" name={name('difficulty')} rules={[{ required: true }]}><Select options={Object.entries(DIFFICULTIES).map(([value, label]) => ({ value, label }))} /></Form.Item>
    </div>
    <Form.Item label="题干" name={name('stem')} rules={[{ required: true, whitespace: true }]}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    <Form.List name={name('options')}>{(fields, { add, remove }) => <div className="learning-options-editor">
      <strong>选项</strong>
      {fields.map((field) => <Space key={field.key} className="learning-option-editor" align="start">
        <Form.Item name={[field.name, 'key']} rules={[{ required: true }]}><Input aria-label={`选项${field.name + 1}标识`} maxLength={8} disabled={type === 'true_false'} style={{ width: 64 }} /></Form.Item>
        <Form.Item name={[field.name, 'text']} rules={[{ required: true, whitespace: true }]}><Input aria-label={`选项${field.name + 1}内容`} maxLength={1000} disabled={type === 'true_false'} /></Form.Item>
        {type !== 'true_false' && <Button danger disabled={fields.length <= 2} onClick={() => {
          const removed = options[field.name]?.key;
          remove(field.name);
          form.setFieldValue(fieldPath('correct_answer'), (form.getFieldValue(fieldPath('correct_answer')) || []).filter((answer: string) => answer !== removed));
        }}>移除选项{field.name + 1}</Button>}
      </Space>)}
      {type !== 'true_false' && <Button disabled={fields.length >= 6} onClick={() => {
        const keys = new Set(options.map((option) => option.key));
        add({ key: ['A', 'B', 'C', 'D', 'E', 'F'].find((candidate) => !keys.has(candidate)) || '', text: '' });
      }}>添加选项</Button>}
    </div>}</Form.List>
    <Form.Item label="正确答案" name={name('correct_answer')} rules={[{ required: true, type: 'array', min: 1 }]}
      getValueProps={(value: string[] | undefined) => ({ value: type === 'multiple_choice' ? value : value?.[0] })}
      normalize={(value: string | string[]) => Array.isArray(value) ? value : value ? [value] : []}>
      <Select mode={type === 'multiple_choice' ? 'multiple' : undefined} options={options.map((option) => ({ value: option.key, label: `${option.key}. ${option.text}` }))} />
    </Form.Item>
    <Form.Item label="答案解析" name={name('explanation')} rules={[{ required: true, whitespace: true }]}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
    <Form.Item label="关联知识点" name={name('point_ids')} rules={[{ required: true, type: 'array', min: 1 }]}><Select mode="multiple" options={points.filter((point) => point.text.trim()).map((point) => ({ value: point.id, label: `${point.id} · ${point.text}` }))} /></Form.Item>
    <Form.Item label="文章依据摘录" name={name('source_excerpt')} extra="逐字摘录当前文章中的依据，不要填写原始工单内容。" rules={[{ required: true, whitespace: true }]}><Input.TextArea rows={3} maxLength={4000} /></Form.Item>
  </>;
}
