import { useState } from 'react';
import { Alert, Button, Checkbox, Empty, Input, Modal, Space, Tag } from 'antd';
import { actLearningQuestion, deleteLearningQuestion, DIFFICULTIES, REVIEW_STATES, type LearningQuestion } from '@/api/learning';
import ReviewAssignment from './ReviewAssignment';
import QuestionPresentation, { QuestionAnswers } from './QuestionPresentation';

type Action = Parameters<typeof actLearningQuestion>[2] | 'delete';
const ACTION_LABELS: Record<Action, string> = { submit: '提交审核', approve: '审核通过', reject: '驳回', enable: '启用', disable: '停用', delete: '删除' };

export default function QuestionList({ questions, onEdit, onChanged, onArticle }: {
  questions: LearningQuestion[]; onEdit: (question: LearningQuestion) => void;
  onChanged: () => void; onArticle?: (id: string) => void;
}) {
  const [selection, setSelection] = useState<{ question: LearningQuestion; action: Action } | null>(null);
  const [reason, setReason] = useState('');
  const [verified, setVerified] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [reviewerId, setReviewerId] = useState<string>();
  const [rewardYuan, setRewardYuan] = useState('0');
  const rewardParts = rewardYuan.trim().split('.');
  const rewardAmount = /^\d+(\.\d{1,2})?$/.test(rewardYuan.trim())
    ? Number(rewardParts[0]) * 100 + Number((rewardParts[1] || '').padEnd(2, '0')) : NaN;
  const validReward = Number.isSafeInteger(rewardAmount) && rewardAmount >= 0 && rewardAmount <= 2147483647;
  const groups = Object.values(questions.reduce<Record<string, LearningQuestion[]>>((result, question) => {
    (result[question.article_id] ??= []).push(question);
    return result;
  }, {}));
  const choose = (question: LearningQuestion, action: Action) => {
    setSelection({ question, action }); setReason(''); setVerified(false); setError(''); setReviewerId(undefined);
    setRewardYuan('0');
  };
  const submit = async () => {
    if (!selection || saving) return;
    if (selection.action === 'submit' && !validReward) return;
    setSaving(true); setError('');
    try {
      if (selection.action === 'delete') await deleteLearningQuestion(selection.question.id, selection.question.revision);
      else if (selection.action === 'submit') await actLearningQuestion(selection.question.id, selection.question.revision, selection.action, reason, reviewerId, undefined, rewardAmount);
      else if (selection.question.review_revision !== undefined && ['approve', 'reject'].includes(selection.action)) {
        await actLearningQuestion(selection.question.id, selection.question.revision, selection.action, reason, undefined, selection.question.review_revision);
      } else await actLearningQuestion(selection.question.id, selection.question.revision, selection.action, reason);
      setSelection(null); onChanged();
    } catch (cause) { setError(cause instanceof Error ? cause.message : '操作失败，请刷新后重试'); }
    finally { setSaving(false); }
  };
  return <>
    {!questions.length && <Empty description="暂无题目，先确认文章，再生成或手动新增题目" />}
    {groups.map((items) => {
      const first = items[0];
      const current = (question: LearningQuestion) => question.current_version === undefined || question.article_version === question.current_version;
      const candidate = items.find((question) => ['draft', 'rejected'].includes(question.review_status) && current(question));
      const pending = items.find((question) => question.review_status === 'pending_review' && current(question));
      return <section className="learning-article-question-group" key={first.article_id} aria-label={`文章题目：${first.article_title || first.article_id}`}>
        <div className="learning-section-heading"><div>{first.article_title && <Button type="link" onClick={() => onArticle?.(first.article_id)}>{first.article_title}</Button>}
          <span className="learning-muted">同篇题目统一审核 · 当前显示 {items.length} 题</span></div>
          <Space wrap>
            {candidate && <Button type="primary" disabled={candidate.article_enabled === false} onClick={() => choose(candidate, 'submit')}>提交审核</Button>}
            {pending && <><Button type="primary" disabled={pending.article_enabled === false} onClick={() => choose(pending, 'approve')}>审核通过</Button>
              <Button danger onClick={() => choose(pending, 'reject')}>驳回</Button></>}
          </Space>
        </div>
        <div className="learning-question-list">{items.map((question, index) => <article key={question.id} className="learning-question-card">
          <div className="learning-card-meta"><Space wrap><Tag>{DIFFICULTIES[question.payload.difficulty]}</Tag>
            <Tag color={question.review_status === 'approved' ? 'success' : question.review_status === 'pending_review' ? 'warning' : 'default'}>{REVIEW_STATES[question.review_status]}</Tag>
            <Tag color={question.enabled ? 'processing' : 'default'}>{question.enabled ? '已启用' : '未启用'}</Tag>
            {!current(question) && <Tag color="warning">需适配新版文章</Tag>}</Space><span>文章 v{question.article_version}</span></div>
          <QuestionPresentation question={question.payload} index={index} name={`admin-${question.id}`}>
            <details><summary>查看答案、解析与依据（仅后台）</summary><QuestionAnswers question={question.payload} />
              <p>关联知识点：{question.payload.point_ids.join('、')}</p></details>
          </QuestionPresentation>
          <Space wrap className="learning-card-actions"><Button onClick={() => onEdit(question)}>编辑题目</Button>
            <Button danger onClick={() => choose(question, 'delete')}>删除题目</Button>
            {question.review_status === 'approved' && <Button type={question.enabled ? 'default' : 'primary'} disabled={!question.enabled && (!current(question) || question.article_enabled === false)}
              onClick={() => choose(question, question.enabled ? 'disable' : 'enable')}>{question.enabled ? '停用' : '启用'}</Button>}
          </Space>
        </article>)}</div>
      </section>;
    })}
    <Modal open={!!selection} title={selection ? `${ACTION_LABELS[selection.action]}${['submit', 'approve', 'reject'].includes(selection.action) ? '整篇题目' : '题目'}` : ''}
      onCancel={() => { if (!saving) setSelection(null); }} onOk={submit} confirmLoading={saving} okText="确认" cancelText="取消"
      closable={!saving} maskClosable={!saving} keyboard={!saving}
      okButtonProps={{ disabled: selection?.action === 'approve' ? !verified : selection?.action === 'reject' ? !reason.trim() : selection?.action === 'submit' ? !validReward : false }}>
      <p>{selection?.question.article_title || selection?.question.payload.stem}</p>
      {selection && ['submit', 'approve', 'reject'].includes(selection.action) && <Alert type="info" message="操作作用于该篇全部待审题目，包括分页或筛选未显示的题目。请先查阅整篇文章及全部题目。" />}
      {selection?.action === 'submit' && <Space direction="vertical" style={{ width: '100%' }}>
        <ReviewAssignment key={selection.question.article_id} value={reviewerId} onChange={setReviewerId} disabled={saving} />
        <label htmlFor="learning-review-reward">审核奖金（元）</label>
        <Input id="learning-review-reward" aria-label="审核奖金（元）" inputMode="decimal" value={rewardYuan}
          disabled={saving} maxLength={16} status={validReward ? undefined : 'error'} onChange={(event) => setRewardYuan(event.target.value)} />
        {!validReward && <Alert type="error" message="请输入 0 至 21474836.47 元，最多两位小数" />}
        <p className="learning-muted">0 元表示不发奖金。审核通过后发给最终接单人，驳回或取消不发放；转派保留奖金，奖励按现有财务审核与提现规则处理。追加到已有审核工单时保留原审核人和奖金。</p>
      </Space>}
      {selection?.action === 'approve' && <Checkbox checked={verified} onChange={(event) => setVerified(event.target.checked)}>已核对本篇全部题干、选项、答案、解析和文章依据，且没有敏感信息</Checkbox>}
      {selection?.action === 'reject' && <Input.TextArea aria-label="驳回原因" rows={3} maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)} placeholder="请说明需要修改的问题" />}
      {selection?.action === 'delete' && <Alert type="warning" message="删除后题目不再展示或用于学习，历史审核和答题记录保留。若这是最后一道待审题目，本次审核工单将取消。" />}
      {selection?.action === 'enable' && <Alert type="info" message="启用后纳入可用题目；文章停用或版本更新后将不再可用。" />}
      {error && <Alert type="error" role="alert" message={error} />}
    </Modal>
  </>;
}
