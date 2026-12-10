import { useEffect, useState } from 'react';
import { Alert, Collapse, Form, Modal, Spin } from 'antd';
import { createLearningQuestion, getLearningArticle, saveLearningQuestion,
  type ArticleDetail, type LearningQuestion, type QuestionContent } from '@/api/learning';
import { ArticleReading } from './LearningPreview';
import QuestionFields, { emptyQuestion } from './QuestionFields';

export default function QuestionEditor({ question, articleId, onClose, onSaved }: {
  question: LearningQuestion | null; articleId?: string; onClose: () => void; onSaved: () => void;
}) {
  const [form] = Form.useForm<QuestionContent>();
  const [modal, modalContext] = Modal.useModal();
  const [article, setArticle] = useState<ArticleDetail | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [dirty, setDirty] = useState(false);
  const target = question?.article_id || articleId;
  useEffect(() => {
    if (!target) return;
    let active = true;
    form.setFieldsValue(structuredClone(question?.payload || emptyQuestion()));
    setArticle(null); setError(''); setDirty(false);
    getLearningArticle(target).then((result) => { if (active) setArticle(result); })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : '文章加载失败'); });
    return () => { active = false; };
  }, [question, target, form]);
  const close = () => {
    if (saving) return;
    if (!dirty) { onClose(); return; }
    modal.confirm({ title: '放弃未保存的题目修改？', content: '已保存的草稿不受影响。', okText: '放弃修改', cancelText: '继续编辑', onOk: onClose });
  };
  const save = async () => {
    if (!article || saving) return;
    try {
      const payload = await form.validateFields();
      setSaving(true); setError('');
      if (question) await saveLearningQuestion(question.id, question.revision, payload);
      else await createLearningQuestion(article.id, article.revision, payload);
      setDirty(false); onSaved(); onClose();
    } catch (cause) { if (cause instanceof Error) setError(cause.message); }
    finally { setSaving(false); }
  };
  const current = article?.versions.find((version) => version.version === article.active_version);
  const rejection = article?.audits.find((record) => record.question_id === question?.id && record.action === 'question.reject');
  return <Modal open={!!target} title={question ? '编辑题目' : '新增题目'} width={820} zIndex={1200} onCancel={close} onOk={save}
    okText={question ? question.review_status === 'pending_review' ? '保存修改，继续审核' : '保存草稿，重新审核' : '新增题目'}
    confirmLoading={saving} okButtonProps={{ disabled: !current }} closable={!saving} maskClosable={!saving} keyboard={!saving} forceRender>
    {modalContext}
    <Alert type="info" showIcon message="题目按文章统一审核。待审题目修改后仍留在当前工单；其他题目修改后退回草稿并停用，必须重新审核。答案应能从文章中找到。" />
    {error && <Alert type="error" role="alert" message={error} />}
    {question?.review_status === 'rejected' && typeof rejection?.snapshot.reason === 'string' && <Alert type="warning" message={`驳回原因：${rejection.snapshot.reason}`} />}
    {!article && !error && <Spin />}
    {article && question && article.active_version !== question.article_version && <Alert type="warning" message={`文章已更新至 v${article.active_version}。请核对并更新知识点及依据，保存后重新绑定当前版本。`} />}
    {current && <Collapse items={[{ key: 'article', label: `查阅当前知识点文章 · v${current.version}`, children: <ArticleReading article={current.content} articleId={article?.id} /> }]} />}
    <Form name="learning-question" form={form} layout="vertical" disabled={saving} onValuesChange={() => setDirty(true)}>
      <QuestionFields form={form} points={current?.content.key_points || []} />
    </Form>
  </Modal>;
}
