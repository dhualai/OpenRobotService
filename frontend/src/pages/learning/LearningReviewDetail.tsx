import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Alert, Button, Input, Modal, Space, Spin, Tag } from 'antd';
import { decideLearningReview, getLearningReview, reassignLearningReview, reviewQuestions, type LearningReviewDetail as ReviewDetail } from '@/api/learningReviews';
import LearningTheme from '@/pages/admin/learning/LearningTheme';
import { ArticleReading } from '@/pages/admin/learning/LearningPreview';
import QuestionPresentation, { QuestionAnswers } from '@/pages/admin/learning/QuestionPresentation';
import ReviewAssignment from '@/pages/admin/learning/ReviewAssignment';
import TaskCategoryTabs from '@/shared/components/TaskCategoryTabs';
import { useTaskCounts } from '@/shared/components/TaskCountsContext';
import ReviewContentEditor from './ReviewContentEditor';
import { reviewStatus } from './LearningReviewInbox';
import './learner.css';

export default function LearningReviewDetail() {
  const { taskId } = useParams<{ taskId: string }>();
  const navigate = useNavigate();
  const { refresh: refreshCounts } = useTaskCounts();
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<'question' | 'article' | null>(null);
  const [reason, setReason] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const [transferOpen, setTransferOpen] = useState(false);
  const [reviewerId, setReviewerId] = useState<string>();
  const [transferError, setTransferError] = useState('');
  useEffect(() => {
    let active = true;
    setLoading(true); setError(''); setDetail(null); setEditing(null); setReason('');
    setTransferOpen(false); setReviewerId(undefined); setTransferError('');
    if (!taskId) { setError('缺少审核工单号'); setLoading(false); return; }
    getLearningReview(taskId).then((result) => { if (active) setDetail(result); })
      .catch((cause) => { if (active) setError(cause instanceof Error ? cause.message : '审核工单加载失败'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [taskId, refreshKey]);
  const decide = async (action: 'approve' | 'reject') => {
    if (!taskId || !detail || saving) return;
    setSaving(true); setError('');
    try {
      setDetail(await decideLearningReview(taskId, { revision: detail.revision, action, verified: action === 'approve', reason }));
      setReason(''); refreshCounts();
    } catch (cause) { setError(cause instanceof Error ? cause.message : '审核失败，请重试'); }
    finally { setSaving(false); }
  };
  const transfer = async () => {
    if (!taskId || !detail || !reviewerId || saving) return;
    setSaving(true); setTransferError('');
    try {
      await reassignLearningReview(taskId, detail.revision, reviewerId);
      refreshCounts(); navigate('/tasks');
    } catch (cause) { setTransferError(cause instanceof Error ? cause.message : '转派失败，请重试'); }
    finally { setSaving(false); }
  };
  return <LearningTheme><main className="learner-review-detail">
    <TaskCategoryTabs />
    <Space wrap role="group" aria-label="工单操作">
      <Button disabled={saving || !!editing} onClick={() => navigate('/tasks')}>返回工单任务</Button>
      <Button disabled={saving || !!editing} onClick={() => setRefreshKey((current) => current + 1)}>刷新工单</Button>
      {detail?.can_review && <Button disabled={saving || !!editing || transferOpen} onClick={() => { setReviewerId(undefined); setTransferError(''); setTransferOpen(true); }}>转派工单</Button>}
    </Space>
    <h1>题目审核工单</h1>
    {error && <Alert type="error" role="alert" showIcon message={error} />}
    {loading ? <Spin aria-label="正在加载审核工单" /> : detail && <>
      <Tag>{reviewStatus(detail)}</Tag><h2>{detail.title}</h2>
      <section className="learner-review-card" aria-label="审核奖金">
        <strong>审核奖金：¥{((detail.reward_amount || 0) / 100).toFixed(2)}</strong>
      </section>
      {detail.stale && <Alert type="warning" message="文章已停用或题目版本已变更，本次内容不能审核，请联系提交人重新提交。" />}
      {detail.reason && <Alert type="info" message={`审核意见：${detail.reason}`} />}
      {detail.merged_into && <Alert type="info" message="本工单已按文章合并" action={<Button onClick={() => navigate(`/tasks/reviews/${detail.merged_into}`)}>查看合并后的审核工单</Button>} />}
      {detail.article && <article className="learner-review-card"><ArticleReading article={detail.article} articleId={detail.article_id} reviewId={detail.id} /></article>}
      {!!reviewQuestions(detail).length && <article className="learner-review-card"><h2>待审核题目</h2>
        <p className="learning-muted">本篇共 {reviewQuestions(detail).length} 道待审题目，统一审核。</p>
        {reviewQuestions(detail).map((question, index) => <QuestionPresentation key={question.id || index}
          question={question.payload} index={index} name={`review-${question.id || index}`}>
          <QuestionAnswers question={question.payload} />
        </QuestionPresentation>)}
      </article>}
      {detail.can_review && <section className="learner-review-card" aria-label="审核操作">
        <Space wrap>
          <Button type="primary" disabled={saving || !detail.article} onClick={() => setEditing('article')}>编辑文章</Button>
          <Button type="primary" disabled={saving || !detail.article} onClick={() => setEditing('question')}>编辑题目</Button>
        </Space>
        <p>可直接整篇通过，也可先编辑文章及增删题目并保存。点击审核通过即确认已核对全部题目、文章依据与脱敏结果；通过后仍需在后台启用题目。</p>
        <Input.TextArea aria-label="审核意见" placeholder="驳回时必填，请说明需要修改的问题" maxLength={2000} rows={3} value={reason} disabled={saving} onChange={(event) => setReason(event.target.value)} />
        <Space><Button type="primary" disabled={saving || !!editing} loading={saving} onClick={() => void decide('approve')}>审核通过</Button>
          <Button danger disabled={!reason.trim() || saving || !!editing} onClick={() => void decide('reject')}>驳回题目</Button></Space>
      </section>}
    </>}
    {editing && detail && <ReviewContentEditor detail={detail} initialTab={editing} onClose={() => setEditing(null)}
      onSaved={(result) => { setDetail(result); setEditing(null); setError(''); refreshCounts(); }} />}
    {transferOpen && detail && <Modal open title="转派审核工单" okText="确认转派" cancelText="取消"
      onOk={() => void transfer()} onCancel={() => { if (!saving) setTransferOpen(false); }}
      confirmLoading={saving} okButtonProps={{ disabled: !reviewerId || reviewerId === detail.assigned_to }}
      closable={!saving} maskClosable={!saving} keyboard={!saving}>
      <p>审核奖金：¥{((detail.reward_amount || 0) / 100).toFixed(2)}，转派后保持不变。</p>
      {transferError && <Alert type="error" role="alert" message={transferError} />}
      <ReviewAssignment taskId={detail.id} value={reviewerId} onChange={setReviewerId} disabled={saving} />
    </Modal>}
  </main></LearningTheme>;
}
