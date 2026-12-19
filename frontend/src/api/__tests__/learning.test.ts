import { beforeEach, describe, expect, it, vi } from 'vitest';
import API_CONFIG from '@/config/api';
import * as learning from '../learning';

const mocks = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock('@/api/client', () => ({ createRequest: vi.fn(() => mocks.request) }));

beforeEach(() => { mocks.request.mockReset(); mocks.request.mockResolvedValue({}); });

describe('知识点与题库API协议', () => {
  it('媒体上传使用认证工单基址和表单，访问媒体携带审核上下文并绕过缓存', async () => {
    const { createRequest } = await import('@/api/client');
    const file = new File(['picture'], '示意图.png', { type: 'image/png' });
    await learning.uploadLearningMedia('article-1', file, '123');
    expect(createRequest).toHaveBeenCalledWith(API_CONFIG.TASKS.BASE_URL, '文章媒体');
    const [path, options] = mocks.request.mock.calls[0];
    expect(path).toBe('/learning/articles/article-1/media?review_id=123');
    expect(options.method).toBe('POST');
    expect(options.body).toBeInstanceOf(FormData);
    expect(options.body.get('file')).toBe(file);
    mocks.request.mockResolvedValueOnce({ url: '/learning/articles/article-1/media/media-1/content?exp=123&sig=signature' });
    await learning.getLearningMediaUrl('article-1', 'media-1', '123');
    expect(mocks.request.mock.calls[1]).toEqual(['/learning/articles/article-1/media/media-1?review_id=123', { skipCache: true }]);
  });
  it.each([
    ['/', '/api/tasks'],
    ['/t/app/', '/t/api/tasks'],
    ['/p/app/', '/p/api/tasks'],
  ])('媒体代理地址保留环境前缀 %s', async (base, tasksBase) => {
    vi.stubEnv('BASE_URL', base);
    vi.resetModules();
    try {
      const api = await import('../learning');
      const path = '/learning/articles/article-1/media/media-1/content?exp=123&sig=signature';
      mocks.request.mockResolvedValueOnce({ url: path, expires_in: 3600 });
      expect(await api.getLearningMediaUrl('article-1', 'media-1')).toEqual({
        url: `${tasksBase}${path}`, expires_in: 3600,
      });
    } finally {
      vi.unstubAllEnvs();
      vi.resetModules();
    }
  });
  it('删除知识点携带列表中的文章版本号', async () => {
    await learning.deleteLearningArticle('article/1', 3);
    expect(mocks.request).toHaveBeenCalledWith('/learning/articles/article%2F1',
      expect.objectContaining({ method: 'DELETE', body: JSON.stringify({ revision: 3 }) }));
  });

  it('支持手动新增、逻辑删除题目及按文章提交审核', async () => {
    const content = { question_type: 'true_false' as const, stem: '检查供电是否正确？',
      options: [{ key: 'T', text: '正确' }, { key: 'F', text: '错误' }], correct_answer: ['T'],
      explanation: '先检查供电', point_ids: ['KP1'], source_excerpt: '先检查供电', difficulty: 'easy' as const };
    await learning.createLearningQuestion('article-1', 3, content);
    await learning.deleteLearningQuestion('question-1', 2);
    await learning.submitLearningArticleReview('article-1', 3, 'alice');
    expect(mocks.request.mock.calls[0]).toEqual(['/learning/articles/article-1/questions', expect.objectContaining({ method: 'POST', body: JSON.stringify({ revision: 3, content }) })]);
    expect(mocks.request.mock.calls[1]).toEqual(['/learning/questions/question-1', expect.objectContaining({ method: 'DELETE', body: JSON.stringify({ revision: 2 }) })]);
    expect(mocks.request.mock.calls[2]).toEqual(['/learning/articles/article-1/review', expect.objectContaining({ method: 'POST', body: JSON.stringify({ revision: 3, reviewer_id: 'alice', reward_amount: 0 }) })]);
  });

  it('复用后台基址，搜索编码且绕过缓存', async () => {
    const { createRequest } = await import('@/api/client');
    await learning.listLearningArticles('充电 & 排查', 'draft', 2);
    expect(createRequest).toHaveBeenCalledWith(API_CONFIG.ADMIN.BASE_URL, '知识点与题库');
    const [path, options] = mocks.request.mock.calls[0];
    const params = new URLSearchParams(path.split('?')[1]);
    expect(params.get('keyword')).toBe('充电 & 排查');
    expect(params.get('page')).toBe('2');
    expect(options.skipCache).toBe(true);
  });

  it('AI请求携带幂等标识、修订号和延长超时', async () => {
    const body = { request_id: 'request-123', revision: 3, kind: 'questions' as const, count: 5, question_types: ['single_choice' as const] };
    await learning.generateLearning('article-1', body);
    expect(mocks.request).toHaveBeenCalledWith('/learning/articles/article-1/generate', expect.objectContaining({ method: 'POST', timeout: 180000, body: JSON.stringify(body), skipCache: true }));
  });

  it('来源摘要与相似工单查询保留字符串工单号，且绕过缓存', async () => {
    await learning.listSourceTasks('充电', 2);
    await learning.getSimilarSourceTasks('9007199254740993');
    expect(mocks.request.mock.calls[0][0]).toBe('/learning/sources?keyword=%E5%85%85%E7%94%B5&page=2');
    expect(mocks.request.mock.calls[1]).toEqual(['/learning/sources/9007199254740993/similar', { skipCache: true }]);
  });

  it('审核与启用是不同操作，只有审核传入核验确认', async () => {
    await learning.actLearningQuestion('question-1', 2, 'approve');
    await learning.actLearningQuestion('question-1', 3, 'enable');
    expect(JSON.parse(mocks.request.mock.calls[0][1].body)).toEqual({ revision: 2, action: 'approve', reason: '', verified: true });
    expect(JSON.parse(mocks.request.mock.calls[1][1].body)).toEqual({ revision: 3, action: 'enable', reason: '', verified: false });
  });

  it('提交审核携带可选审核人，不选择时明确走自动派单', async () => {
    await learning.listLearningReviewers();
    await learning.actLearningQuestion('question-1', 1, 'submit', '', 'alice');
    await learning.actLearningQuestion('question-1', 1, 'submit');
    expect(mocks.request.mock.calls[0]).toEqual(['/learning/reviewers', { skipCache: true }]);
    expect(JSON.parse(mocks.request.mock.calls[1][1].body)).toEqual({ revision: 1, action: 'submit', reason: '', verified: false, reviewer_id: 'alice', reward_amount: 0 });
    expect(JSON.parse(mocks.request.mock.calls[2][1].body).reviewer_id).toBeNull();
  });

  it('两个审核提交入口均以整数分传递奖金', async () => {
    await learning.actLearningQuestion('question-1', 1, 'submit', '', 'alice', undefined, 1234);
    await learning.submitLearningArticleReview('article-1', 3, 'bob', 2345);
    expect(JSON.parse(mocks.request.mock.calls[0][1].body).reward_amount).toBe(1234);
    expect(JSON.parse(mocks.request.mock.calls[1][1].body).reward_amount).toBe(2345);
  });

  it('预览不提交真实学习记录，仅调用后台模拟接口', async () => {
    await learning.getLearningPreview('article-1', true);
    await learning.answerLearningPreview('article-1', 'question-1', ['A']);
    expect(mocks.request.mock.calls[0][0]).toBe('/learning/articles/article-1/preview?available_only=true');
    expect(mocks.request.mock.calls[1][0]).toBe('/learning/articles/article-1/preview/answer');
    expect(JSON.parse(mocks.request.mock.calls[1][1].body)).toEqual({ question_id: 'question-1', answers: ['A'] });
  });
});
