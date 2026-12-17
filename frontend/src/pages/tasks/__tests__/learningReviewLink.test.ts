import { describe, expect, it } from 'vitest';
import { learningReviewLink } from '../learningReviewLink';

describe('题目审核通知和通用工单详情跳转', () => {
  it.each(['learning_question_review', 'learning_article_review'])('兼容%s并保留大整数工单号', (kind) => {
    expect(learningReviewLink('9007199254740993', kind)).toBe('/tasks/reviews/9007199254740993');
  });
  it('普通工单和未知元数据不跳入审核详情', () => {
    expect(learningReviewLink('123', undefined)).toBeNull();
    expect(learningReviewLink('123', 'other_task')).toBeNull();
  });
});
