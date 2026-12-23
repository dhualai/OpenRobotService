import { StrictMode } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { theme } from 'antd';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/learning';
import { useAuthStore } from '@/stores/auth';
import QuestionGeneration from '../QuestionGeneration';
import ArticleEditor from '../ArticleEditor';
import LearningPreviewModal from '../LearningPreview';
import QuestionList from '../QuestionList';
import QuestionEditor from '../QuestionEditor';
import SourceModal from '../SourceModal';
import LearningTheme from '../LearningTheme';
import globalStyles from '@/shared/styles/global.css?raw';
import learningStyles from '../learning.css?raw';

vi.mock('@/api/learning', async (original) => ({
  ...await original<typeof import('@/api/learning')>(),
  listLearningArticles: vi.fn(), listLearningQuestions: vi.fn(), listSourceTasks: vi.fn(), getSimilarSourceTasks: vi.fn(),
  getLearningArticle: vi.fn(), createLearningArticle: vi.fn(), saveLearningArticle: vi.fn(), deleteLearningArticle: vi.fn(),
  generateLearning: vi.fn(), getLearningGeneration: vi.fn(), adoptLearningArticle: vi.fn(),
  confirmLearningArticle: vi.fn(), getLearningPreview: vi.fn(), answerLearningPreview: vi.fn(),
  actLearningQuestion: vi.fn(), saveLearningQuestion: vi.fn(), listLearningReviewers: vi.fn(),
  createLearningQuestion: vi.fn(), deleteLearningQuestion: vi.fn(), submitLearningArticleReview: vi.fn(),
  uploadLearningMedia: vi.fn(), getLearningMediaUrl: vi.fn(),
}));
vi.mock('@/shared/components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <p>{content}</p> }));

const content: api.ArticleContent = {
  title: '充电故障排查', category: '设备维护', tags: ['维护'], summary: '先检查供电，再检查触点。',
  applicability: '断电且具备资质时适用。', key_points: [{ id: 'KP1', text: '先检查供电，再检查触点。', source_markers: ['S1'], source_excerpt: '先检查供电，再检查触点。' }],
  method: '按先供电后触点的顺序检查。', cautions: '不得带电操作。', example: '', warnings: [],
};
const question: api.LearningQuestion = {
  id: 'question-1', article_id: 'article-1', article_version: 1, review_status: 'draft', enabled: false, revision: 1, updated_at: '2026-11-20T01:00:00',
  payload: { question_type: 'single_choice', stem: '首先检查什么？', options: [{ key: 'A', text: '供电' }, { key: 'B', text: '触点' }],
    correct_answer: ['A'], explanation: '文章要求先检查供电。', point_ids: ['KP1'], source_excerpt: '先检查供电，再检查触点。', difficulty: 'medium' },
};
const detail = (overrides: Partial<api.ArticleDetail> = {}): api.ArticleDetail => ({
  id: 'article-1', title: content.title, category: content.category, draft: structuredClone(content), sources: [{ type: 'manual', marker: 'S1', label: '维护规范', content: '先检查供电，再检查触点。', provenance: 'v1' }],
  active_version: 0, enabled: false, revision: 1, created_at: '2026-11-20T01:00:00', versions: [], questions: [], generations: [], audits: [], ...overrides,
});
const summary: api.ArticleSummary = { id: 'article-1', title: content.title, category: content.category, has_draft: true, active_version: 0, enabled: false, revision: 3, question_count: 0, updated_at: '2026-11-20T01:00:00' };
const sourceTask: api.SourceTask = { id: '1', title: '充电故障', status: 'archived', summary: '充电桩断电，检查供电后仍无法启动。' };
const relatedTask: api.SourceTask = { id: '2', title: '充电接触不良', status: 'closed', summary: '充电触点松动，设备无法正常充电。' };
const taskSnapshots = (tasks: api.SourceTask[]): api.SourceSnapshot[] => tasks.map((task) => ({ type: 'work_order', id: task.id, marker: `S${task.id}`, label: task.title, content: task.summary }));
const wrap = (element: React.ReactNode) => render(<MemoryRouter>{element}</MemoryRouter>);
const getComputedStyle = window.getComputedStyle;

function ThemeColors({ label }: { label: string }) {
  const { token } = theme.useToken();
  return <output aria-label={label}>{[token.colorPrimary, token.colorSuccess, token.colorWarning, token.colorError].join(',')}</output>;
}

beforeAll(() => { vi.spyOn(window, 'getComputedStyle').mockImplementation((element) => getComputedStyle(element)); });
afterAll(() => { vi.mocked(window.getComputedStyle).mockRestore(); });

beforeEach(() => {
  Object.values(api).forEach((value) => { if (vi.isMockFunction(value)) value.mockReset(); });
  useAuthStore.setState({ permissions: [api.PERM_LEARNING] });
  vi.mocked(api.listLearningArticles).mockResolvedValue({ items: [summary], total: 1 });
  vi.mocked(api.listLearningQuestions).mockResolvedValue({ items: [question], total: 1 });
  vi.mocked(api.listSourceTasks).mockResolvedValue({ items: [], total: 0 });
  vi.mocked(api.getSimilarSourceTasks).mockResolvedValue({ source: sourceTask, items: [], matching_method: 'vector', retrieval_status: 'ok' });
  vi.mocked(api.getLearningArticle).mockResolvedValue(detail());
  vi.mocked(api.listLearningReviewers).mockResolvedValue({ items: [] });
});

describe('题目生成管理页', () => {
  it('仅在题目生成范围内使用马卡龙蓝主题，不改变外部页面', () => {
    wrap(<><LearningTheme><ThemeColors label="题目生成主题" /></LearningTheme><ThemeColors label="默认主题" /></>);
    expect(screen.getByLabelText('题目生成主题')).toHaveTextContent('#3697c3,#3697c3,#56b1da,#ff4d4f');
    expect(screen.getByLabelText('默认主题')).toHaveTextContent('#1677ff,#52c41a,#faad14,#ff4d4f');
  });

  it('页面引用的马卡龙变量均已在全局根节点定义', () => {
    const rootDeclarations = Array.from(globalStyles.matchAll(/:root\s*\{([^}]+)\}/g), (match) => match[1]).join('\n');
    const tokens = new Set(Array.from(learningStyles.matchAll(/var\((--mac-[\w-]+)/g), (match) => match[1]));
    expect(tokens.size).toBeGreaterThan(0);
    tokens.forEach((token) => expect(rootDeclarations).toMatch(new RegExp(`${token}\\s*:\\s*[^;]+;`)));
  });

  it('页面关键按钮使用马卡龙蓝底白字', async () => {
    wrap(<QuestionGeneration />);
    const button = await screen.findByRole('button', { name: /维护内容/ });
    expect(button).toHaveStyle({ backgroundColor: '#3697c3', color: '#fff' });
    expect(screen.getByRole('button', { name: '新建知识点' })).toHaveStyle({ backgroundColor: '#3697c3', color: '#fff' });
  });

  it('删除知识点前显示标题和关联题数，取消不发请求', async () => {
    vi.mocked(api.listLearningArticles).mockResolvedValue({ items: [{ ...summary, question_count: 5 }], total: 1 });
    wrap(<QuestionGeneration />);
    fireEvent.click(await screen.findByRole('button', { name: /删除知识点/ }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(content.title)).toBeInTheDocument();
    expect(dialog.getByText(/5 道关联题目/)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: /取\s*消/ }));
    expect(api.deleteLearningArticle).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: content.title })).toBeInTheDocument();
  });

  it('删除知识点失败可重试，成功后刷新列表和总数', async () => {
    vi.mocked(api.deleteLearningArticle).mockRejectedValueOnce(new Error('删除暂不可用')).mockResolvedValue({ id: summary.id, deleted: true });
    wrap(<QuestionGeneration />);
    fireEvent.click(await screen.findByRole('button', { name: /删除知识点/ }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: '确认删除' }));
    expect(await dialog.findByText('删除暂不可用')).toBeInTheDocument();
    expect(api.listLearningArticles).toHaveBeenCalledOnce();
    vi.mocked(api.listLearningArticles).mockResolvedValue({ items: [], total: 0 });
    fireEvent.click(dialog.getByRole('button', { name: '确认删除' }));
    expect(await screen.findByText(/还没有知识点/)).toBeInTheDocument();
    expect(screen.getByText('共 0 篇文章')).toBeInTheDocument();
    expect(api.deleteLearningArticle).toHaveBeenLastCalledWith(summary.id, summary.revision);
  });

  it('删除知识点后若当前页已空则回到上一页', async () => {
    vi.mocked(api.listLearningArticles).mockResolvedValue({ items: [summary], total: 21 });
    vi.mocked(api.deleteLearningArticle).mockResolvedValue({ id: summary.id, deleted: true });
    wrap(<QuestionGeneration />);
    fireEvent.click(await screen.findByTitle('2'));
    await waitFor(() => expect(api.listLearningArticles).toHaveBeenLastCalledWith('', '', 2));
    fireEvent.click(await screen.findByRole('button', { name: /删除知识点/ }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(api.listLearningArticles).toHaveBeenLastCalledWith('', '', 1));
  });

  it('无权限时拒绝直接访问，且不请求内容', async () => {
    useAuthStore.setState({ permissions: [] });
    wrap(<QuestionGeneration />);
    expect(screen.getByText('暂无题目生成与维护权限')).toBeInTheDocument();
    expect(api.listLearningArticles).not.toHaveBeenCalled();
    expect(api.getLearningArticle).not.toHaveBeenCalled();
  });

  it('加载文章并切换到日常题库维护', async () => {
    wrap(<QuestionGeneration />);
    expect(await screen.findByRole('heading', { name: content.title })).toBeInTheDocument();
    expect(screen.getByText('后台管理 / 其他 / 运营与数据')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: '题库维护' }));
    expect(await screen.findByRole('heading', { name: question.payload.stem })).toBeInTheDocument();
    expect(api.listLearningQuestions).toHaveBeenCalledWith('', '', 1);
  });

  it('请求失败可重试，不伪装成空列表', async () => {
    vi.mocked(api.listLearningArticles).mockRejectedValueOnce(new Error('服务暂不可用'));
    wrap(<QuestionGeneration />);
    expect(await screen.findByRole('alert')).toHaveTextContent('服务暂不可用');
    expect(screen.queryByText('还没有知识点，从一组相似工单或技术材料开始')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByRole('heading', { name: content.title })).toBeInTheDocument();
  });

  it('无需来源核验勾选即可仅用技术材料创建，并保留输入直到成功', async () => {
    vi.mocked(api.createLearningArticle).mockRejectedValueOnce(new Error('保存失败')).mockResolvedValueOnce(detail());
    wrap(<QuestionGeneration />);
    await screen.findByRole('heading', { name: content.title });
    fireEvent.click(screen.getByRole('button', { name: '新建知识点' }));
    const dialog = within(screen.getByRole('dialog', { name: '新建知识点 · 选择来源材料' }));
    fireEvent.change(dialog.getByLabelText('知识主题'), { target: { value: '供电排查' } });
    fireEvent.click(dialog.getByRole('button', { name: '添加技术材料' }));
    fireEvent.change(dialog.getByLabelText('材料名称'), { target: { value: '维护规范' } });
    fireEvent.change(dialog.getByLabelText('出处及版本'), { target: { value: '规范v1' } });
    fireEvent.change(dialog.getByLabelText('材料内容'), { target: { value: '先检查供电，再检查触点。' } });
    expect(dialog.queryByRole('checkbox')).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '创建草稿并继续' }));
    expect(await screen.findByText('保存失败')).toBeInTheDocument();
    expect(dialog.getByLabelText('知识主题')).toHaveValue('供电排查');
    fireEvent.click(dialog.getByRole('button', { name: '创建草稿并继续' }));
    await waitFor(() => expect(api.createLearningArticle).toHaveBeenCalledTimes(2));
    expect(api.createLearningArticle).toHaveBeenLastCalledWith('供电排查', { task_ids: [], materials: [{ name: '维护规范', provenance: '规范v1', text: '先检查供电，再检查触点。' }] });
    expect(await screen.findByText('知识点与题目维护')).toBeInTheDocument();
  });

  it('调整来源无需核验勾选，保留已有材料并可直接保存', async () => {
    const submit = vi.fn().mockResolvedValue(undefined);
    render(<SourceModal open replacing initialTitle={content.title} initialSources={detail().sources} onClose={vi.fn()} onSubmit={submit} />);
    const dialog = within(screen.getByRole('dialog', { name: '调整知识点来源' }));
    expect(dialog.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(dialog.getByLabelText('材料名称')).toHaveValue('维护规范');
    fireEvent.change(dialog.getByLabelText('出处及版本'), { target: { value: '规范v2' } });
    fireEvent.click(dialog.getByRole('button', { name: '保存来源' }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith(content.title, {
      task_ids: [], materials: [{ name: '维护规范', provenance: '规范v2', text: '先检查供电，再检查触点。' }],
    }));
  });

  it('移除来源核验后仍要求至少一份来源材料', async () => {
    const submit = vi.fn();
    render(<SourceModal open initialTitle={content.title} onClose={vi.fn()} onSubmit={submit} />);
    const dialog = within(screen.getByRole('dialog', { name: '新建知识点 · 选择来源材料' }));
    fireEvent.click(dialog.getByRole('button', { name: '创建草稿并继续' }));
    expect(await dialog.findByText('至少选择一个工单或填写一份技术材料')).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
  });
});

describe('来源工单摘要与相似推荐', () => {
  it('选中后展示摘要并查询相似工单，仅手动加入的推荐项进入来源', async () => {
    vi.mocked(api.listSourceTasks).mockResolvedValue({ items: [sourceTask], total: 1 });
    vi.mocked(api.getSimilarSourceTasks).mockResolvedValue({ source: sourceTask, items: [sourceTask, relatedTask], matching_method: 'vector', retrieval_status: 'ok' });
    const submit = vi.fn().mockResolvedValue(undefined);
    render(<SourceModal open initialTitle={content.title} onClose={vi.fn()} onSubmit={submit} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(api.getSimilarSourceTasks).not.toHaveBeenCalled();
    fireEvent.mouseDown(dialog.getByRole('combobox', { name: '来源工单' }));
    fireEvent.click(await screen.findByText('1 · 充电故障（已归档）'));
    const selected = within(await dialog.findByRole('article', { name: '已选工单 1' }));
    expect(selected.getByText(sourceTask.summary)).toBeInTheDocument();
    const recommendation = within(await dialog.findByRole('article', { name: '相似工单 2' }));
    expect(recommendation.getByText(relatedTask.summary)).toBeInTheDocument();
    expect(dialog.queryByRole('article', { name: '相似工单 1' })).not.toBeInTheDocument();
    expect(dialog.queryByRole('article', { name: '已选工单 2' })).not.toBeInTheDocument();
    fireEvent.click(recommendation.getByRole('button', { name: '加入来源工单 2' }));
    expect(await dialog.findByRole('article', { name: '已选工单 2' })).toBeInTheDocument();
    expect(dialog.queryByRole('article', { name: '相似工单 2' })).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '创建草稿并继续' }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith(content.title, { task_ids: ['1', '2'], materials: [] }));
  });

  it('切换参照工单后忽略旧请求，移除全部工单后清空推荐', async () => {
    const third = { ...sourceTask, id: '3', title: '新的相似工单' };
    const stale = { ...sourceTask, id: '4', title: '旧请求推荐' };
    let resolveOld!: (result: api.SourceRecommendations) => void;
    const oldRequest = new Promise<api.SourceRecommendations>((resolve) => { resolveOld = resolve; });
    vi.mocked(api.getSimilarSourceTasks).mockImplementation((id) => id === '2' ? oldRequest : Promise.resolve({ source: sourceTask, items: [third], matching_method: 'vector', retrieval_status: 'ok' }));
    render(<SourceModal open initialTitle={content.title} initialSources={taskSnapshots([sourceTask, relatedTask])} onClose={vi.fn()} onSubmit={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog'));
    await waitFor(() => expect(api.getSimilarSourceTasks).toHaveBeenCalledWith('2'));
    fireEvent.click(dialog.getByRole('button', { name: '查找工单 1 的相似工单' }));
    expect(await dialog.findByRole('article', { name: '相似工单 3' })).toBeInTheDocument();
    await act(async () => { resolveOld({ source: relatedTask, items: [stale], matching_method: 'vector', retrieval_status: 'ok' }); });
    expect(dialog.queryByText('旧请求推荐')).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '移除来源工单 2' }));
    fireEvent.click(dialog.getByRole('button', { name: '移除来源工单 1' }));
    await waitFor(() => expect(dialog.queryByRole('heading', { name: '相似工单推荐' })).not.toBeInTheDocument());
    expect(dialog.queryByRole('article', { name: '相似工单 3' })).not.toBeInTheDocument();
  });

  it('推荐失败可重试，不阻止用已选来源创建草稿', async () => {
    vi.mocked(api.getSimilarSourceTasks).mockRejectedValueOnce(new Error('推荐暂不可用')).mockResolvedValueOnce({ source: sourceTask, items: [relatedTask], matching_method: 'vector', retrieval_status: 'ok' });
    const submit = vi.fn().mockResolvedValue(undefined);
    render(<SourceModal open initialTitle={content.title} initialSources={taskSnapshots([sourceTask])} onClose={vi.fn()} onSubmit={submit} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(await dialog.findByText('推荐暂不可用')).toBeInTheDocument();
    expect(dialog.getByText(sourceTask.summary)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '创建草稿并继续' }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith(content.title, { task_ids: ['1'], materials: [] }));
    fireEvent.click(dialog.getByRole('button', { name: '重试相似工单' }));
    expect(await dialog.findByRole('article', { name: '相似工单 2' })).toBeInTheDocument();
  });

  it('来源达到十份时禁用推荐加入，无匹配时显示空状态', async () => {
    const tasks = Array.from({ length: 9 }, (_, index) => ({ ...sourceTask, id: String(index + 1) }));
    vi.mocked(api.getSimilarSourceTasks).mockResolvedValueOnce({ source: tasks[8], items: [{ ...relatedTask, id: '11' }], matching_method: 'vector', retrieval_status: 'ok' })
      .mockResolvedValue({ source: tasks[7], items: [], matching_method: 'vector', retrieval_status: 'ok' });
    render(<SourceModal open initialTitle={content.title} initialSources={[...taskSnapshots(tasks), detail().sources[0]]} onClose={vi.fn()} onSubmit={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(await dialog.findByRole('button', { name: '加入来源工单 11' })).toBeDisabled();
    fireEvent.click(dialog.getByRole('button', { name: '移除' }));
    expect(dialog.getByRole('button', { name: '加入来源工单 11' })).toBeEnabled();
    fireEvent.click(dialog.getByRole('button', { name: '移除来源工单 9' }));
    expect(await dialog.findByText('暂无相似的可用工单，可继续搜索或添加技术材料。')).toBeInTheDocument();
  });

  it('向量服务不可用时明确提示且可重试，不伪装为没有相似工单', async () => {
    vi.mocked(api.getSimilarSourceTasks).mockResolvedValueOnce({ source: sourceTask, items: [], matching_method: 'vector', retrieval_status: 'unavailable' })
      .mockResolvedValueOnce({ source: sourceTask, items: [relatedTask], matching_method: 'vector', retrieval_status: 'ok' });
    render(<SourceModal open initialTitle={content.title} initialSources={taskSnapshots([sourceTask])} onClose={vi.fn()} onSubmit={vi.fn()} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(await dialog.findByText('相似工单检索服务暂不可用，请重试')).toBeInTheDocument();
    expect(dialog.queryByText('暂无相似的可用工单，可继续搜索或添加技术材料。')).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '重试相似工单' }));
    expect(await dialog.findByRole('article', { name: '相似工单 2' })).toBeInTheDocument();
    expect(dialog.getByText(/使用与知识沉淀审核页相同的向量检索/)).toBeInTheDocument();
  });
});

describe('文章编辑与候选采用', () => {
  const editor = () => wrap(<LearningTheme><ArticleEditor articleId="article-1" refreshKey={0} onClose={vi.fn()} onChanged={vi.fn()} onPreview={vi.fn()} /></LearningTheme>);

  it('正文图片上传成功后解锁草稿，并保存图片标记和媒体', async () => {
    const image: api.ArticleMedia = { id: `${'a'.repeat(32)}.png`, kind: 'image', name: '示意图.png', caption: '' };
    const summary = `![示意图.png](media://${image.id})${content.summary}`;
    let completeUpload!: (value: api.ArticleMedia) => void;
    vi.mocked(api.uploadLearningMedia).mockReturnValue(new Promise((resolve) => { completeUpload = resolve; }));
    vi.mocked(api.getLearningMediaUrl).mockResolvedValue({ url: 'https://storage.example/signed' });
    vi.mocked(api.saveLearningArticle).mockResolvedValue(detail({ revision: 2, draft: { ...content, summary, media: [image] } }));
    wrap(<StrictMode><LearningTheme><ArticleEditor articleId="article-1" refreshKey={0} onClose={vi.fn()} onChanged={vi.fn()} onPreview={vi.fn()} /></LearningTheme></StrictMode>);
    const field = await screen.findByLabelText('知识结论');
    const save = screen.getByRole('button', { name: '保存草稿' });
    fireEvent.change(screen.getByLabelText('上传知识结论中的图片'), { target: { files: [new File(['image'], image.name)] } });
    expect(save).toBeDisabled();
    await act(async () => { completeUpload(image); });
    expect(field).toBeEnabled();
    expect(field).toHaveValue(summary);
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(api.saveLearningArticle).toHaveBeenCalledWith('article-1', 1,
      expect.objectContaining({ summary, media: [image] }), undefined));
  });

  it('核心知识点图片上传失败后解锁草稿并允许重试', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ draft: { ...content,
      key_points: [...content.key_points, { id: 'KP2', text: '另一条知识点', source_markers: [], source_excerpt: '' }] } }));
    let failUpload!: (error: Error) => void;
    const image: api.ArticleMedia = { id: `${'b'.repeat(32)}.png`, kind: 'image', name: '检查图.png', caption: '' };
    vi.mocked(api.uploadLearningMedia).mockReturnValueOnce(new Promise((_, reject) => { failUpload = reject; })).mockResolvedValueOnce(image);
    vi.mocked(api.getLearningMediaUrl).mockResolvedValue({ url: 'https://storage.example/signed' });
    editor();
    const field = await screen.findByLabelText('核心知识点 2');
    const save = screen.getByRole('button', { name: '保存草稿' });
    const remove = screen.getByRole('button', { name: '移除知识点2' });
    const upload = () => fireEvent.change(screen.getByLabelText('上传核心知识点 2中的图片'),
      { target: { files: [new File(['image'], image.name)] } });
    upload();
    expect(save).toBeDisabled();
    expect(remove).toBeDisabled();
    await act(async () => { failUpload(new Error('图片上传失败')); });
    expect(save).toBeEnabled();
    expect(remove).toBeEnabled();
    expect(field).toHaveValue('另一条知识点');
    expect(screen.getByText('图片上传失败')).toHaveAttribute('role', 'alert');
    await act(async () => { upload(); });
    expect(field).toHaveValue(`![检查图.png](media://${image.id})另一条知识点`);
    expect(save).toBeEnabled();
    expect(screen.queryByText('图片上传失败')).not.toBeInTheDocument();
  });

  it('人工上传期间禁止保存，上传后媒体与正文一起保存为草稿', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:article-image');
    URL.revokeObjectURL = vi.fn();
    const image: api.ArticleMedia = { id: `${'a'.repeat(32)}.png`, kind: 'image', name: '示意图.png', caption: '' };
    let completeUpload!: (value: api.ArticleMedia) => void;
    vi.mocked(api.uploadLearningMedia).mockReturnValue(new Promise((resolve) => { completeUpload = resolve; }));
    vi.mocked(api.saveLearningArticle).mockResolvedValue(detail({ revision: 2, draft: { ...content, media: [image] } }));
    vi.mocked(api.getLearningMediaUrl).mockResolvedValue({ url: 'https://storage.example/signed' });
    editor();
    await screen.findByLabelText('文章标题');
    fireEvent.change(screen.getByLabelText('上传图片或视频'), { target: { files: [new File(['x'], '示意图.png')] } });
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled();
    await act(async () => { completeUpload(image); });
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }));
    await waitFor(() => expect(api.saveLearningArticle).toHaveBeenCalledWith('article-1', 1,
      expect.objectContaining({ title: content.title, media: [image] }), undefined));
    await waitFor(() => expect(screen.getByText('内容已保存 · 修订 2')).toBeInTheDocument());
  });

  it('AI提炼文章按钮使用蓝底白字的主按钮并加粗文字', async () => {
    editor();
    const button = await screen.findByRole('button', { name: 'AI提炼文章' });
    expect(button).toHaveClass('ant-btn-primary');
    expect(button).toHaveStyle({ fontWeight: '700', backgroundColor: '#3697c3', color: '#fff' });
    const actions = within(screen.getByRole('group', { name: '知识点文章操作' }));
    expect(actions.getByRole('button', { name: 'AI提炼文章' })).toBe(button);
    expect(actions.getByRole('button', { name: '查看候选内容' })).toBeDisabled();
  });

  it('顶部查看最新成功文章候选，历史候选仍可独立查看', async () => {
    const latest: api.Generation = { id: 'latest', kind: 'article', state: 'succeeded', input_revision: 1, created_at: '2026-11-27T02:00:00', error: null, result: { content: { ...content, title: '最新候选文章' } } };
    const older: api.Generation = { ...latest, id: 'older', created_at: '2026-11-26T02:00:00', result: { content: { ...content, title: '历史候选文章' } } };
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ generations: [
      { ...latest, id: 'questions', kind: 'questions', result: { saved_count: 3 } },
      { ...latest, id: 'failed', state: 'failed', result: null }, latest, older,
    ] }));
    editor();
    const actions = within(await screen.findByRole('group', { name: '知识点文章操作' }));
    fireEvent.click(actions.getByRole('button', { name: '查看候选内容' }));
    expect(await screen.findByRole('heading', { name: '最新候选文章' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '采用到编辑草稿' })).toHaveStyle({ backgroundColor: '#3697c3', color: '#fff' });
    expect(api.adoptLearningArticle).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '暂不采用' }));
    fireEvent.click(screen.getAllByRole('button', { name: '查看该次候选' })[1]);
    expect(await screen.findByRole('heading', { name: '历史候选文章' })).toBeInTheDocument();
    expect(api.generateLearning).not.toHaveBeenCalled();
  });

  it('只有题目生成记录或失败记录时，不启用查看文章候选', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ generations: [
      { id: 'questions', kind: 'questions', state: 'succeeded', input_revision: 1, created_at: '2026-11-27T02:00:00', error: null, result: { saved_count: 3 } },
      { id: 'failed', kind: 'article', state: 'failed', input_revision: 1, created_at: '2026-11-27T01:00:00', error: '生成失败', result: null },
    ] }));
    editor();
    expect(await screen.findByRole('button', { name: '查看候选内容' })).toBeDisabled();
  });

  it('生成失败及题目校验错误保留醒目的红色错误样式', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ generations: [
      { id: 'failed', kind: 'article', state: 'failed', input_revision: 1, created_at: '2026-11-27T01:00:00', error: '模拟AI调用失败', result: null },
      { id: 'partial', kind: 'questions', state: 'succeeded', input_revision: 1, created_at: '2026-11-27T00:00:00', error: null, result: { saved_count: 1, errors: ['模拟题目字段不合法'] } },
    ] }));
    editor();
    const error = await screen.findByText('模拟AI调用失败');
    expect(error).toHaveStyle({ color: 'var(--danger)' });
    expect(screen.getByText('模拟题目字段不合法')).toHaveStyle({ color: 'var(--danger)' });
    expect(screen.getByText('失败')).toHaveStyle({ color: '#ff4d4f', backgroundColor: '#fff2f0' });
  });

  it('移至顶部的候选入口不绕过修订号校验', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ revision: 2, generations: [
      { id: 'stale', kind: 'article', state: 'succeeded', input_revision: 1, created_at: '2026-11-27T01:00:00', error: null, result: { content } },
    ] }));
    editor();
    fireEvent.click(await screen.findByRole('button', { name: '查看候选内容' }));
    expect(await screen.findByText('草稿已变更，此候选不能直接覆盖。请核对后手动整合，或保存草稿后重新生成。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '采用到编辑草稿' })).toBeDisabled();
  });

  it('未保存修改的关闭确认弹窗也继承马卡龙蓝主题', async () => {
    editor();
    fireEvent.change(await screen.findByLabelText('文章标题'), { target: { value: '未保存标题' } });
    fireEvent.click(screen.getByRole('button', { name: /关\s*闭/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: '放弃修改' })).toHaveStyle({ backgroundColor: '#3697c3', color: '#fff' }));
  });

  it('AI生成只展示候选，不自动覆盖，需手动采用', async () => {
    const job: api.Generation = { id: 'request-1', kind: 'article', state: 'succeeded', input_revision: 1, created_at: '2026-11-20T01:00:00', error: null, result: { content: { ...content, title: 'AI候选标题' } } };
    vi.mocked(api.generateLearning).mockResolvedValue(job);
    vi.mocked(api.getLearningArticle).mockResolvedValueOnce(detail()).mockResolvedValue(detail({ generations: [job] }));
    vi.mocked(api.adoptLearningArticle).mockResolvedValue(detail({ revision: 2, draft: job.result!.content! }));
    editor();
    await screen.findByLabelText('文章标题');
    fireEvent.click(screen.getByRole('button', { name: 'AI提炼文章' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '查看候选内容' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '查看候选内容' }));
    expect(api.adoptLearningArticle).not.toHaveBeenCalled();
    expect(screen.getByLabelText('文章标题')).toHaveValue(content.title);
    fireEvent.click(screen.getByRole('button', { name: '采用到编辑草稿' }));
    await waitFor(() => expect(api.adoptLearningArticle).toHaveBeenCalledWith('article-1', 'request-1', 1));
    await waitFor(() => expect(screen.getByLabelText('文章标题')).toHaveValue('AI候选标题'));
  });

  it('并发保存冲突保留未保存内容', async () => {
    vi.mocked(api.saveLearningArticle).mockRejectedValue(new Error('文章已变化，请刷新后重试'));
    editor();
    fireEvent.change(await screen.findByLabelText('文章标题'), { target: { value: '尚未保存的修改' } });
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }));
    expect(await screen.findByText('文章已变化，请刷新后重试')).toBeInTheDocument();
    expect(screen.getByLabelText('文章标题')).toHaveValue('尚未保存的修改');
  });

  it.each(['保存草稿', 'AI提炼文章'])('未完成草稿可以先修改主题再%s', async (action) => {
    const draft = { ...content, summary: '', applicability: '', key_points: [], method: '', cautions: '' };
    const saved = detail({ revision: 2, draft: { ...draft, title: '新主题' } });
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ draft }));
    vi.mocked(api.saveLearningArticle).mockResolvedValue(saved);
    vi.mocked(api.generateLearning).mockResolvedValue({ id: 'partial-draft', kind: 'article', state: 'succeeded',
      input_revision: 2, created_at: '2026-12-03T01:00:00', error: null, result: { content } });
    editor();
    fireEvent.change(await screen.findByLabelText('文章标题'), { target: { value: '新主题' } });
    fireEvent.click(screen.getByRole('button', { name: action }));
    await waitFor(() => expect(api.saveLearningArticle).toHaveBeenCalledWith('article-1', 1,
      expect.objectContaining({ title: '新主题', summary: '', applicability: '', key_points: [] }), undefined));
    if (action === 'AI提炼文章') {
      await waitFor(() => expect(api.generateLearning).toHaveBeenCalledWith('article-1',
        expect.objectContaining({ revision: 2, kind: 'article' })));
      expect(vi.mocked(api.saveLearningArticle).mock.invocationCallOrder[0])
        .toBeLessThan(vi.mocked(api.generateLearning).mock.invocationCallOrder[0]);
    } else expect(api.generateLearning).not.toHaveBeenCalled();
    expect(screen.queryByText('请先补全文章中标记的字段')).not.toBeInTheDocument();
  });

  it('未完成草稿即使没有未保存修改也不能确认文章版本', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({
      draft: { ...content, summary: '', applicability: '', key_points: [] },
    }));
    editor();
    await screen.findByLabelText('文章标题');
    fireEvent.click(screen.getByRole('button', { name: '确认文章版本' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '已核验知识准确性、来源证据、适用边界及完整脱敏结果' }));
    fireEvent.click(screen.getByRole('button', { name: '确认并生成不可变版本' }));
    expect((await screen.findAllByText('请先补全文章中标记的字段')).length).toBeGreaterThan(0);
    expect(api.confirmLearningArticle).not.toHaveBeenCalled();
    expect(api.saveLearningArticle).not.toHaveBeenCalled();
  });

  it('确认文章必须先人工核验', async () => {
    vi.mocked(api.confirmLearningArticle).mockResolvedValue(detail({ draft: null, active_version: 1, enabled: true, revision: 2, versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }] }));
    editor();
    await screen.findByLabelText('文章标题');
    fireEvent.click(screen.getByRole('button', { name: '确认文章版本' }));
    expect(screen.getByRole('button', { name: '确认并生成不可变版本' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: '已核验知识准确性、来源证据、适用边界及完整脱敏结果' }));
    fireEvent.click(screen.getByRole('button', { name: '确认并生成不可变版本' }));
    await waitFor(() => expect(api.confirmLearningArticle).toHaveBeenCalledWith('article-1', 1));
  });
});

describe('题目审核及开卷预览', () => {
  it('后台手动新增题目使用当前文章修订，并复用完整题目表单', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ draft: null, active_version: 1, enabled: true,
      revision: 3, versions: [{ version: 1, content, created_at: summary.updated_at }] }));
    vi.mocked(api.createLearningQuestion).mockResolvedValue(question);
    const saved = vi.fn();
    render(<QuestionEditor question={null} articleId="article-1" onClose={vi.fn()} onSaved={saved} />);
    const dialog = within(screen.getByRole('dialog', { name: '新增题目' }));
    await waitFor(() => expect(dialog.getByRole('button', { name: '新增题目' })).toBeEnabled());
    fireEvent.change(dialog.getByRole('textbox', { name: '题干' }), { target: { value: question.payload.stem } });
    fireEvent.change(dialog.getByRole('textbox', { name: '选项1内容' }), { target: { value: '供电' } });
    fireEvent.change(dialog.getByRole('textbox', { name: '选项2内容' }), { target: { value: '触点' } });
    fireEvent.change(dialog.getByRole('textbox', { name: '答案解析' }), { target: { value: question.payload.explanation } });
    fireEvent.change(dialog.getByRole('textbox', { name: '文章依据摘录' }), { target: { value: question.payload.source_excerpt } });
    fireEvent.mouseDown(dialog.getByRole('combobox', { name: '正确答案' }));
    fireEvent.click(await screen.findByText('A. 供电', { selector: '.ant-select-item-option-content' }));
    fireEvent.mouseDown(dialog.getByRole('combobox', { name: '关联知识点' }));
    fireEvent.click(await screen.findByText(`KP1 · ${content.key_points[0].text}`, { selector: '.ant-select-item-option-content' }));
    fireEvent.click(dialog.getByRole('button', { name: '新增题目' }));
    await waitFor(() => expect(api.createLearningQuestion).toHaveBeenCalledWith('article-1', 3, question.payload));
    expect(saved).toHaveBeenCalledOnce();
  });

  it('同篇待审题目仅有一组审核按钮，并携带工单修订号整篇审核', async () => {
    const pending = { ...question, review_status: 'pending_review' as const, review_revision: 7 };
    vi.mocked(api.actLearningQuestion).mockResolvedValue({ ...pending, review_status: 'approved' });
    render(<QuestionList questions={[pending, { ...pending, id: 'question-2' }]} onEdit={vi.fn()} onChanged={vi.fn()} />);
    expect(screen.getAllByRole('button', { name: '审核通过' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '审核通过' }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('checkbox'));
    fireEvent.click(dialog.getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(api.actLearningQuestion).toHaveBeenCalledWith('question-1', 1, 'approve', '', undefined, 7));
  });

  it('后台删除题目需要确认，失败保留弹窗并允许重试', async () => {
    vi.mocked(api.deleteLearningQuestion).mockRejectedValueOnce(new Error('删除暂不可用')).mockResolvedValue({ id: question.id, deleted: true });
    const changed = vi.fn();
    render(<QuestionList questions={[question]} onEdit={vi.fn()} onChanged={changed} />);
    fireEvent.click(screen.getByRole('button', { name: '删除题目' }));
    expect(api.deleteLearningQuestion).not.toHaveBeenCalled();
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: /确\s*认/ }));
    expect(await dialog.findByText('删除暂不可用')).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(api.deleteLearningQuestion).toHaveBeenLastCalledWith('question-1', 1);
  });

  it('多选改为单选时同步清理多余答案，避免显示与保存不一致', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ active_version: 1,
      versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }],
    }));
    vi.mocked(api.saveLearningQuestion).mockResolvedValue(question);
    render(<QuestionEditor question={{ ...question, payload: { ...question.payload,
      question_type: 'multiple_choice', correct_answer: ['A', 'B'] } }} onClose={vi.fn()} onSaved={vi.fn()} />);
    fireEvent.mouseDown(await screen.findByLabelText('题型'));
    fireEvent.click(await screen.findByText('单选题', { selector: '.ant-select-item-option-content' }));
    fireEvent.click(screen.getByRole('button', { name: '保存草稿，重新审核' }));
    await waitFor(() => expect(api.saveLearningQuestion).toHaveBeenCalledWith(question.id, 1,
      expect.objectContaining({ question_type: 'single_choice', correct_answer: ['A'] })));
  });

  it('关联题目编辑弹窗位于维护抽屉上方，保存后刷新题目且保留文章未保存修改', async () => {
    let currentQuestion = question;
    vi.mocked(api.getLearningArticle).mockImplementation(async () => detail({
      active_version: 1, enabled: true, questions: [currentQuestion],
      versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }],
    }));
    vi.mocked(api.saveLearningQuestion).mockImplementation(async (_id, _revision, payload) => {
      currentQuestion = { ...question, payload, revision: 2 };
      return currentQuestion;
    });
    wrap(<QuestionGeneration />);
    fireEvent.click(await screen.findByRole('button', { name: /维护内容/ }));
    const drawer = await screen.findByRole('dialog');
    fireEvent.change(await within(drawer).findByLabelText('文章标题'), { target: { value: '未保存的文章主题' } });
    fireEvent.click(within(drawer).getByRole('tab', { name: '关联题目（1）' }));
    fireEvent.click(within(drawer).getByRole('button', { name: '编辑题目' }));
    const editor = (await screen.findByText('编辑题目', { selector: '.ant-modal-title' })).closest('[role="dialog"]') as HTMLElement;
    const modalLayer = editor.closest('.ant-modal-wrap')!;
    const drawerLayer = drawer.closest('.ant-drawer')!;
    expect(Number(window.getComputedStyle(modalLayer).zIndex)).toBeGreaterThan(Number(window.getComputedStyle(drawerLayer).zIndex));
    fireEvent.change(within(editor).getByLabelText('题干'), { target: { value: '依据文章，首先应检查什么？' } });
    fireEvent.change(within(editor).getByLabelText('选项1内容'), { target: { value: '电源供电情况' } });
    fireEvent.change(within(editor).getByLabelText('答案解析'), { target: { value: '文章说明应当先确认供电。' } });
    await waitFor(() => expect(within(editor).getByRole('button', { name: '保存草稿，重新审核' })).toBeEnabled());
    fireEvent.click(within(editor).getByRole('button', { name: '保存草稿，重新审核' }));
    await waitFor(() => expect(api.saveLearningQuestion).toHaveBeenCalledWith(question.id, 1, expect.objectContaining({
      stem: '依据文章，首先应检查什么？', options: [{ key: 'A', text: '电源供电情况' }, { key: 'B', text: '触点' }], explanation: '文章说明应当先确认供电。',
    })));
    expect(await within(drawer).findByRole('heading', { name: '依据文章，首先应检查什么？' })).toBeInTheDocument();
    await waitFor(() => expect(editor).not.toBeVisible());
    fireEvent.click(within(drawer).getByRole('tab', { name: '知识点文章' }));
    expect(within(drawer).getByLabelText('文章标题')).toHaveValue('未保存的文章主题');
    expect(api.saveLearningArticle).not.toHaveBeenCalled();
  });

  it('关联题目放弃修改确认位于编辑弹窗上方，关闭后可重新编辑且不关闭维护抽屉', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ active_version: 1, questions: [question],
      versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }],
    }));
    wrap(<QuestionGeneration />);
    fireEvent.click(await screen.findByRole('button', { name: /维护内容/ }));
    const drawer = await screen.findByRole('dialog');
    fireEvent.click(await within(drawer).findByRole('tab', { name: '关联题目（1）' }));
    fireEvent.click(within(drawer).getByRole('button', { name: '编辑题目' }));
    const editor = (await screen.findByText('编辑题目', { selector: '.ant-modal-title' })).closest('[role="dialog"]') as HTMLElement;
    fireEvent.change(within(editor).getByLabelText('题干'), { target: { value: '临时修改的题干' } });
    fireEvent.click(within(editor).getByRole('button', { name: 'Close' }));
    const discard = await screen.findByRole('button', { name: '放弃修改' });
    expect(Number(window.getComputedStyle(discard.closest('.ant-modal-wrap')!).zIndex))
      .toBeGreaterThan(Number(window.getComputedStyle(editor.closest('.ant-modal-wrap')!).zIndex));
    await waitFor(() => expect(discard).toHaveStyle({ backgroundColor: '#3697c3', color: '#fff' }));
    fireEvent.click(screen.getByRole('button', { name: '继续编辑' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: '放弃修改' })).not.toBeInTheDocument());
    expect(within(editor).getByLabelText('题干')).toHaveValue('临时修改的题干');
    fireEvent.click(within(editor).getByRole('button', { name: 'Close' }));
    fireEvent.click(await screen.findByRole('button', { name: '放弃修改' }));
    await waitFor(() => expect(editor).not.toBeInTheDocument());
    expect(drawer).toBeVisible();
    fireEvent.click(within(drawer).getByRole('button', { name: '编辑题目' }));
    const reopened = (await screen.findByText('编辑题目', { selector: '.ant-modal-title' })).closest('[role="dialog"]') as HTMLElement;
    expect(within(reopened).getByLabelText('题干')).toHaveValue(question.payload.stem);
    expect(api.saveLearningQuestion).not.toHaveBeenCalled();
  }, 10000);

  it('题库维护入口仍可编辑，保存失败保留输入并支持重试', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ active_version: 1,
      versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }],
    }));
    vi.mocked(api.saveLearningQuestion).mockRejectedValueOnce(new Error('保存暂不可用')).mockResolvedValue({ ...question, revision: 2 });
    wrap(<QuestionGeneration />);
    fireEvent.click(screen.getByRole('tab', { name: '题库维护' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑题目' }));
    const editor = (await screen.findByText('编辑题目', { selector: '.ant-modal-title' })).closest('[role="dialog"]') as HTMLElement;
    fireEvent.change(within(editor).getByLabelText('题干'), { target: { value: '修改后的题库题目' } });
    const save = within(editor).getByRole('button', { name: '保存草稿，重新审核' });
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    expect(await within(editor).findByText('保存暂不可用')).toBeInTheDocument();
    expect(within(editor).getByLabelText('题干')).toHaveValue('修改后的题库题目');
    fireEvent.click(save);
    await waitFor(() => expect(editor).not.toBeInTheDocument());
    expect(api.saveLearningQuestion).toHaveBeenCalledTimes(2);
    expect(api.saveLearningQuestion).toHaveBeenLastCalledWith(question.id, question.revision, expect.objectContaining({ stem: '修改后的题库题目' }));
  });

  it('编辑被驳回题目时显示原因，并保存为待重新审核的草稿', async () => {
    vi.mocked(api.getLearningArticle).mockResolvedValue(detail({ active_version: 1, enabled: true,
      versions: [{ version: 1, content, created_at: '2026-11-20T01:00:00' }],
      audits: [{ action: 'question.reject', question_id: question.id, operator_id: 'manager', created_at: '2026-11-20T01:00:00', snapshot: { reason: '题干需要说明排查前提' } }],
    }));
    vi.mocked(api.saveLearningQuestion).mockResolvedValue({ ...question, revision: 2 });
    const saved = vi.fn();
    render(<QuestionEditor question={{ ...question, review_status: 'rejected' }} onClose={vi.fn()} onSaved={saved} />);
    expect(await screen.findByText('驳回原因：题干需要说明排查前提')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('题干'), { target: { value: '依据文章，在断电条件下首先检查什么？' } });
    fireEvent.click(screen.getByRole('button', { name: '保存草稿，重新审核' }));
    await waitFor(() => expect(api.saveLearningQuestion).toHaveBeenCalledWith('question-1', 1, expect.objectContaining({ stem: '依据文章，在断电条件下首先检查什么？' })));
    await waitFor(() => expect(saved).toHaveBeenCalled());
  });

  it('提交审核可从全部在职用户按部门筛选，失败保留所选审核人并可重试', async () => {
    vi.mocked(api.listLearningReviewers).mockResolvedValue({ items: [
      { id: 'alice', name: '爱丽丝', username: 'alice', department_id: 'rd', department: '研发部' },
      { id: 'bob', name: '鲍勃', username: 'bob', department_id: 'ops', department: '运营部' },
      { id: 'carol', name: '卡萝', username: 'carol', department_id: null, department: '' },
    ] });
    vi.mocked(api.actLearningQuestion).mockRejectedValueOnce(new Error('提交暂不可用')).mockResolvedValue({ ...question, review_status: 'pending_review' });
    const changed = vi.fn();
    render(<QuestionList questions={[question]} onEdit={vi.fn()} onChanged={changed} />);
    fireEvent.click(screen.getByRole('button', { name: '提交审核' }));
    expect(await screen.findByText(/提交后将在系统任务/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('combobox', { name: '审核人' })).not.toBeDisabled());
    const openSelect = (label: string) => fireEvent.mouseDown(screen.getByRole('combobox', { name: label }).closest('.ant-select')!.querySelector('.ant-select-selector')!);
    openSelect('审核人');
    expect(await screen.findByText('鲍勃（bob） · 运营部', { selector: '.ant-select-item-option-content' })).toBeInTheDocument();
    fireEvent.click(screen.getByText('鲍勃（bob） · 运营部', { selector: '.ant-select-item-option-content' }));
    openSelect('按部门筛选审核人');
    fireEvent.click(await screen.findByText('研发部', { selector: '.ant-select-item-option-content' }));
    expect(screen.getByText('当前未指定审核人，将自动派单。', { exact: false })).toBeInTheDocument();
    openSelect('审核人');
    fireEvent.click(await screen.findByText('爱丽丝（alice） · 研发部', { selector: '.ant-select-item-option-content' }));
    const confirm = within(screen.getByRole('dialog')).getByRole('button', { name: /确\s*认/ });
    fireEvent.change(screen.getByLabelText('审核奖金（元）'), { target: { value: '12.34' } });
    fireEvent.click(confirm);
    expect(await screen.findByText('提交暂不可用')).toBeInTheDocument();
    expect(screen.getByText('将直接指派给所选审核人。', { exact: false })).toBeInTheDocument();
    expect(api.actLearningQuestion).toHaveBeenCalledWith('question-1', 1, 'submit', '', 'alice', undefined, 1234);
    expect(screen.getByLabelText('审核奖金（元）')).toHaveValue('12.34');
    fireEvent.click(confirm);
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(api.actLearningQuestion).toHaveBeenCalledTimes(2);
  });

  it('未选择审核人可自动派单，人员列表加载失败仍可提交，取消不发起审核', async () => {
    vi.mocked(api.listLearningReviewers).mockRejectedValue(new Error('人员列表暂不可用'));
    vi.mocked(api.actLearningQuestion).mockResolvedValue({ ...question, review_status: 'pending_review' });
    const changed = vi.fn();
    render(<QuestionList questions={[question]} onEdit={vi.fn()} onChanged={changed} />);
    fireEvent.click(screen.getByRole('button', { name: '提交审核' }));
    expect(await screen.findByText('人员列表暂不可用')).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /取\s*消/ }));
    expect(api.actLearningQuestion).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '提交审核' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(api.actLearningQuestion).toHaveBeenCalledWith('question-1', 1, 'submit', '', undefined, undefined, 0);
  });

  it('奖金不接受负数、超额和超过两位小数，重新打开恢复零元', async () => {
    render(<QuestionList questions={[question]} onEdit={vi.fn()} onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '提交审核' }));
    const input = screen.getByLabelText('审核奖金（元）');
    await waitFor(() => expect(screen.getByRole('combobox', { name: '审核人' })).not.toBeDisabled());
    for (const value of ['-1', '1.001', '21474836.48', 'abc']) {
      fireEvent.change(input, { target: { value } });
      expect(within(screen.getByRole('dialog')).getByRole('button', { name: /确\s*认/ })).toBeDisabled();
    }
    expect(api.actLearningQuestion).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: '0.01' } });
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: /确\s*认/ })).toBeEnabled();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /取\s*消/ }));
    fireEvent.click(screen.getByRole('button', { name: '提交审核' }));
    expect(screen.getByLabelText('审核奖金（元）')).toHaveValue('0');
    await waitFor(() => expect(screen.getByRole('combobox', { name: '审核人' })).not.toBeDisabled());
  });

  it('审核通过前需要人工核验，默认不直接启用', async () => {
    const pending = { ...question, review_status: 'pending_review' as const };
    vi.mocked(api.actLearningQuestion).mockResolvedValue({ ...pending, review_status: 'approved' });
    render(<QuestionList questions={[pending]} onEdit={vi.fn()} onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '审核通过' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByRole('button', { name: /确\s*认/ })).toBeDisabled();
    fireEvent.click(dialog.getByRole('checkbox'));
    fireEvent.click(dialog.getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(api.actLearningQuestion).toHaveBeenCalledWith('question-1', 1, 'approve', ''));
  });

  it('文章先于问题展示，首次不显示答案，模拟提交后显示反馈', async () => {
    vi.mocked(api.getLearningPreview).mockResolvedValue({ article: content, version: 1, questions: [{ id: question.id, question_type: 'single_choice', stem: question.payload.stem, options: question.payload.options }] });
    vi.mocked(api.answerLearningPreview).mockResolvedValue({ is_correct: true, correct_answer: ['A'], explanation: question.payload.explanation, source_excerpt: question.payload.source_excerpt });
    render(<LearningPreviewModal articleId="article-1" onClose={vi.fn()} />);
    const article = await screen.findByRole('heading', { name: content.title });
    const stem = screen.getByText(/首先检查什么/);
    expect(article.compareDocumentPosition(stem) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(/正确答案/)).not.toBeInTheDocument();
    expect(screen.queryByText('维护规范')).not.toBeInTheDocument();
    expect(screen.queryByText(/来源依据/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: 'A. 供电' }));
    fireEvent.click(screen.getByRole('button', { name: '模拟提交' }));
    expect(await screen.findByText('回答正确')).toBeInTheDocument();
    expect(api.answerLearningPreview).toHaveBeenCalledWith('article-1', 'question-1', ['A']);
    expect(screen.getByRole('heading', { name: content.title })).toBeInTheDocument();
  });

  it('可选仅查看当前已审核启用的题目', async () => {
    vi.mocked(api.getLearningPreview).mockResolvedValue({ article: content, version: 1, questions: [] });
    render(<LearningPreviewModal articleId="article-1" onClose={vi.fn()} />);
    await screen.findByRole('heading', { name: content.title });
    fireEvent.click(screen.getByRole('checkbox', { name: '仅预览已审核且启用的题目' }));
    await waitFor(() => expect(api.getLearningPreview).toHaveBeenLastCalledWith('article-1', true));
    await act(async () => {});
  });
});
