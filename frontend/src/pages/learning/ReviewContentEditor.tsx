import { useEffect, useState } from 'react';
import { Alert, Button, Form, Input, Modal, Tabs } from 'antd';
import { editLearningReview, reviewQuestions, type LearningReviewDetail, type ReviewArticle, type ReviewQuestionEdit } from '@/api/learningReviews';
import ArticleFields from '@/pages/admin/learning/ArticleFields';
import QuestionFields, { emptyQuestion } from '@/pages/admin/learning/QuestionFields';

interface ReviewForm { questions: ReviewQuestionEdit[]; article: ReviewArticle }

export default function ReviewContentEditor({ detail, initialTab, onClose, onSaved }: {
  detail: LearningReviewDetail; initialTab: 'question' | 'article'; onClose: () => void;
  onSaved: (detail: LearningReviewDetail) => void;
}) {
  const [form] = Form.useForm<ReviewForm>();
  const [modal, modalContext] = Modal.useModal();
  const [tab, setTab] = useState(initialTab);
  const [dirty, setDirty] = useState(false);
  const [changed, setChanged] = useState({ questions: false, article: false });
  const [saving, setSaving] = useState(false);
  const [mediaBusy, setMediaBusy] = useState(false);
  const [error, setError] = useState('');
  const points = Form.useWatch(['article', 'key_points'], form) || detail.article?.key_points || [];
  useEffect(() => {
    if (detail.article) form.setFieldsValue(structuredClone({ article: detail.article,
      questions: reviewQuestions(detail).map((item) => ({ ...(item.id ? { id: item.id, revision: item.revision } : {}), content: item.payload })) }));
  }, [detail, form]);
  const close = () => {
    if (saving || mediaBusy) return;
    if (!dirty) { onClose(); return; }
    modal.confirm({ title: '放弃未保存的审核修改？', okText: '放弃修改', cancelText: '继续编辑', onOk: onClose });
  };
  const persist = async (values: ReviewForm) => {
    setSaving(true);
    try {
      const article = { ...values.article, key_points: values.article.key_points.filter((point) => point.text.trim()) };
      const legacy = detail.questions === undefined;
      const result = await editLearningReview(detail.id, {
        revision: detail.revision, article_revision: detail.article_revision,
        ...(changed.article ? { article } : {}),
        ...(changed.questions ? legacy && values.questions.length === 1 ? { question: values.questions[0].content } : { questions: values.questions } : {}),
      });
      onSaved(result);
    } catch (cause) { setError(cause instanceof Error ? cause.message : '保存失败，请重试'); }
    finally { setSaving(false); }
  };
  const save = async () => {
    if (saving || mediaBusy) return;
    setError('');
    try {
      const values = await form.validateFields();
      if (!changed.article && !changed.questions) { onClose(); return; }
      if (!values.questions.length) {
        modal.confirm({ title: '删除全部待审题目？', content: '保存后本工单将以无待审题目取消，历史记录仍保留。',
          okText: '确认删除并取消审核', cancelText: '继续编辑', onOk: () => persist(values) });
      } else await persist(values);
    } catch (cause) { if (cause instanceof Error) setError(cause.message); }
  };
  return <Modal open title="编辑审核内容" width={820} onCancel={close} onOk={() => void save()}
    okText="保存修改" cancelText="取消" confirmLoading={saving} okButtonProps={{ disabled: mediaBusy }}
    cancelButtonProps={{ disabled: mediaBusy }} closable={!saving && !mediaBusy} maskClosable={!saving && !mediaBusy} keyboard={!saving && !mediaBusy}>
    {modalContext}
    <Alert type="info" showIcon message="保存后仍在本工单整篇审核，不会自动通过。文章修改生成新版本，请同步核对全部题目的知识点和文章依据。" />
    {error && <Alert type="error" role="alert" showIcon message={error} />}
    <Form form={form} name="learning-review-content" layout="vertical" disabled={saving || mediaBusy} onValuesChange={(values: Partial<ReviewForm>) => {
      setDirty(true); setChanged((current) => ({ questions: current.questions || !!values.questions, article: current.article || !!values.article }));
    }}>
      <Tabs activeKey={tab} onChange={(key) => setTab(key as 'question' | 'article')} items={[
        { key: 'article', label: '知识点文章', forceRender: true, children: <ArticleFields form={form} prefix={['article']}
          articleId={detail.article_id} reviewId={detail.id} onMediaBusyChange={setMediaBusy} mediaDisabled={saving || mediaBusy}
          onContentChanged={() => { setDirty(true); setChanged((current) => ({ ...current, article: true })); }} /> },
        { key: 'question', label: '题目内容', forceRender: true, children: <Form.List name="questions">{(fields, { add, remove }) => <>
          {fields.map((field) => <section className="learning-point-card learning-review-question-editor" key={field.key}>
            <div className="learning-section-heading"><h3>题目 {field.name + 1}</h3>
              <Button danger onClick={() => { remove(field.name); setDirty(true); setChanged((current) => ({ ...current, questions: true })); }}>删除题目{field.name + 1}</Button></div>
            <Form.Item name={[field.name, 'id']} hidden><Input /></Form.Item>
            <Form.Item name={[field.name, 'revision']} hidden><Input /></Form.Item>
            <QuestionFields form={form} prefix={[field.name, 'content']} path={['questions', field.name, 'content']} points={points} />
          </section>)}
          <Button type="dashed" disabled={fields.length >= 100} onClick={() => {
            add({ content: emptyQuestion() }); setDirty(true); setChanged((current) => ({ ...current, questions: true }));
          }}>新增题目</Button>
        </>}</Form.List> },
      ]} />
    </Form>
  </Modal>;
}
