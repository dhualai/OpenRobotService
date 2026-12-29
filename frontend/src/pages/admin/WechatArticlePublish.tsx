// 后台「微信文章」发布页面（支持多图文，最多8篇）
//
// 入口：后台管理 → 其他 → 运营与数据 → 微信文章
// 流程：逐篇填写标题/正文/封面 → 添加下一篇 → 创建草稿 → 提交发布 → 轮询状态
// 后端接口：POST /api/wechat/draft/create、POST /api/wechat/publish/submit、GET /api/wechat/publish/status/{id}
import { useState, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button, Input, Navbar, Textarea, Toast, Tag } from 'tdesign-mobile-react';
import { ArrowLeft, Upload, Plus, Trash2, GripVertical, Sparkles, BarChart3, FileText } from 'lucide-react';
import {
  createDraft,
  submitPublish,
  queryPublishStatus,
  uploadCoverImage,
  uploadContentImage,
  getPublishedArticles,
  getCourseStats,
  generateCourseSummary,
  PUBLISH_STATUS_LABELS,
  type DraftArticle,
  type PublishedArticleItem,
  type CourseStatsItem,
} from '@/api/wechatPublish';
import { markdownToHtml } from '@/shared/utils/reportExport';

/** 单篇文章的编辑状态 */
interface ArticleEditor {
  title: string;
  author: string;
  digest: string;
  content: string;
  contentSourceUrl: string;
  thumbMediaId: string;
  coverPreview: string;
  needComment: boolean;
  coverUploading: boolean;
  contentImageUploading: boolean;
}

const EMPTY_ARTICLE: ArticleEditor = {
  title: '',
  author: '',
  digest: '',
  content: '',
  contentSourceUrl: '',
  thumbMediaId: '',
  coverPreview: '',
  needComment: false,
  coverUploading: false,
  contentImageUploading: false,
};

const MAX_ARTICLES = 8;

export default function WechatArticlePublish() {
  const navigate = useNavigate();

  // 每篇文章独立的 file input ref
  const coverInputRefs = useRef<Map<number, HTMLInputElement>>(new Map());
  const contentImageInputRefs = useRef<Map<number, HTMLInputElement>>(new Map());

  const [articles, setArticles] = useState<ArticleEditor[]>([{ ...EMPTY_ARTICLE }]);

  // 发布状态
  const [saving, setSaving] = useState(false);
  const [draftMediaId, setDraftMediaId] = useState('');
  const [publishId, setPublishId] = useState('');
  const [publishStatus, setPublishStatus] = useState<number | null>(null);
  const [polling, setPolling] = useState(false);

  // 已发布文章列表
  const [publishedArticles, setPublishedArticles] = useState<PublishedArticleItem[]>([]);
  const [publishedTotal, setPublishedTotal] = useState(0);
  const [publishedLoading, setPublishedLoading] = useState(false);
  const [publishedOffset, setPublishedOffset] = useState(0);

  // ---- 课程发布概述生成 ----
  const [courseStartDate, setCourseStartDate] = useState('');
  const [courseEndDate, setCourseEndDate] = useState('');
  const [courseList, setCourseList] = useState<CourseStatsItem[]>([]);
  const [courseStatsLoading, setCourseStatsLoading] = useState(false);
  const [courseStatsSummary, setCourseStatsSummary] = useState<{ count: number; questions: number } | null>(null);
  const [generatedSummary, setGeneratedSummary] = useState<{
    title: string;
    digest: string;
    markdown: string;
  } | null>(null);
  const [generatingSummary, setGeneratingSummary] = useState(false);

  // 加载已发布文章列表
  const loadPublishedArticles = async (offset = 0) => {
    setPublishedLoading(true);
    try {
      const res = await getPublishedArticles(offset, 10, 1);
      if (res.code === 200 && res.data?.item) {
        setPublishedArticles(res.data.item);
        setPublishedTotal(res.data.total_count ?? res.data.item.length);
        setPublishedOffset(offset);
      } else {
        Toast({ message: res.message || '加载已发布文章失败', theme: 'error' });
      }
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '加载已发布文章失败', theme: 'error' });
    } finally {
      setPublishedLoading(false);
    }
  };

  // 格式化时间戳
  const formatTime = (ts: number) => {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleString('zh-CN', {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit',
    });
  };

  // ---- 课程发布概述 ----

  const handleCourseStats = async () => {
    if (!courseStartDate || !courseEndDate) {
      Toast({ message: '请选择统计开始时间和结束时间', theme: 'warning' });
      return;
    }
    if (courseStartDate > courseEndDate) {
      Toast({ message: '开始时间不能晚于结束时间', theme: 'warning' });
      return;
    }
    setCourseStatsLoading(true);
    setGeneratedSummary(null);
    try {
      const res = await getCourseStats(courseStartDate, courseEndDate);
      if (res.code === 200 && res.data?.items) {
        setCourseList(res.data.items);
        setCourseStatsSummary({
          count: res.data.total_count ?? res.data.items.length,
          questions: res.data.total_questions ?? 0,
        });
        Toast({
          message: `统计完成：${res.data.items.length}门课程 / ${res.data.total_questions ?? 0}道题`,
          theme: 'success',
        });
      } else {
        Toast({ message: res.message || '统计失败', theme: 'error' });
      }
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '统计失败', theme: 'error' });
    } finally {
      setCourseStatsLoading(false);
    }
  };

  const handleGenerateSummary = async () => {
    if (courseList.length === 0) {
      Toast({ message: '请先点击「统计」获取课程列表', theme: 'warning' });
      return;
    }
    setGeneratingSummary(true);
    try {
      const res = await generateCourseSummary({
        start_date: courseStartDate,
        end_date: courseEndDate,
        articles: courseList,
      });
      if (res.code === 200 && res.data?.content_markdown) {
        setGeneratedSummary({
          title: res.data.title ?? '',
          digest: res.data.digest ?? '',
          markdown: res.data.content_markdown,
        });
        Toast({ message: '概述生成成功，可在下方预览或一键填入编辑器', theme: 'success' });
      } else {
        Toast({ message: res.message || '生成失败', theme: 'error' });
      }
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '生成失败', theme: 'error' });
    } finally {
      setGeneratingSummary(false);
    }
  };

  /** 一键将生成好的概述填入第一篇文章的标题/摘要/正文 */
  const applySummaryToEditor = () => {
    if (!generatedSummary) return;
    updateArticle(0, {
      title: generatedSummary.title,
      digest: generatedSummary.digest,
      content: generatedSummary.markdown,
    });
    Toast({ message: '已填入第1篇文章编辑器，请补充封面图后发布', theme: 'success' });
  };

  // ---- 文章列表操作 ----

  const updateArticle = (index: number, patch: Partial<ArticleEditor>) => {
    setArticles((prev) => prev.map((a, i) => (i === index ? { ...a, ...patch } : a)));
  };

  const addArticle = () => {
    if (articles.length >= MAX_ARTICLES) {
      Toast({ message: `最多支持${MAX_ARTICLES}篇图文`, theme: 'warning' });
      return;
    }
    setArticles((prev) => [...prev, { ...EMPTY_ARTICLE }]);
  };

  const removeArticle = (index: number) => {
    if (articles.length === 1) {
      Toast({ message: '至少保留1篇文章', theme: 'warning' });
      return;
    }
    setArticles((prev) => prev.filter((_, i) => i !== index));
  };

  // ---- 图片上传 ----

  const handleCoverSelect = async (index: number, e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    updateArticle(index, { coverUploading: true });
    try {
      const mediaId = await uploadCoverImage(file, file.name);
      updateArticle(index, {
        thumbMediaId: mediaId,
        coverPreview: URL.createObjectURL(file),
        coverUploading: false,
      });
      Toast({ message: `第${index + 1}篇封面图上传成功`, theme: 'success' });
    } catch (err) {
      updateArticle(index, { coverUploading: false });
      Toast({ message: err instanceof Error ? err.message : '封面图上传失败', theme: 'error' });
    } finally {
      coverInputRefs.current.get(index) && (coverInputRefs.current.get(index)!.value = '');
    }
  };

  const handleContentImageSelect = async (index: number, e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    updateArticle(index, { contentImageUploading: true });
    try {
      const imgUrl = await uploadContentImage(file, file.name);
      // 插入 Markdown 格式图片标签（提交时会统一转成 HTML）
      const imgTag = `\n![图片](${imgUrl})\n`;
      const current = articles[index];
      const newContent = current.content
        ? current.content + '\n' + imgTag
        : imgTag;
      updateArticle(index, { content: newContent, contentImageUploading: false });
      Toast({ message: `第${index + 1}篇正文图片已插入（Markdown）`, theme: 'success' });
    } catch (err) {
      updateArticle(index, { contentImageUploading: false });
      Toast({ message: err instanceof Error ? err.message : '正文图片上传失败', theme: 'error' });
    } finally {
      contentImageInputRefs.current.get(index) && (contentImageInputRefs.current.get(index)!.value = '');
    }
  };

  // ---- 发布流程 ----

  const validate = (): string | null => {
    for (let i = 0; i < articles.length; i++) {
      const a = articles[i];
      if (!a.title.trim()) return `第${i + 1}篇标题不能为空`;
      if (a.title.length > 32) return `第${i + 1}篇标题不能超过32字`;
      if (!a.content.trim()) return `第${i + 1}篇正文不能为空`;
      if (!a.thumbMediaId.trim()) return `第${i + 1}篇请先上传封面图`;
    }
    return null;
  };

  const handleCreateDraft = async () => {
    const err = validate();
    if (err) {
      Toast({ message: err, theme: 'error' });
      return;
    }
    setSaving(true);
    try {
      // 把每篇正文从 Markdown 转成微信需要的 HTML
      const draftArticles: DraftArticle[] = await Promise.all(
        articles.map(async (a) => ({
          title: a.title.trim(),
          content: await markdownToHtml(a.content.trim()),
          thumb_media_id: a.thumbMediaId.trim(),
          author: a.author.trim(),
          digest: a.digest.trim(),
          content_source_url: a.contentSourceUrl.trim(),
          need_open_comment: a.needComment ? 1 : 0,
          only_fans_can_comment: 0,
        })),
      );

      const res = await createDraft({ articles: draftArticles });
      if (res.code === 200 && res.media_id) {
        setDraftMediaId(res.media_id);
        Toast({ message: res.message || '草稿创建成功', theme: 'success' });
      } else {
        Toast({ message: res.message || '草稿创建失败', theme: 'error' });
      }
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '草稿创建失败', theme: 'error' });
    } finally {
      setSaving(false);
    }
  };

  const handleSubmitPublish = async () => {
    if (!draftMediaId) {
      Toast({ message: '请先创建草稿', theme: 'error' });
      return;
    }
    setSaving(true);
    try {
      const res = await submitPublish(draftMediaId);
      if (res.code === 200 && res.publish_id) {
        setPublishId(res.publish_id);
        Toast({ message: '发布提交成功，正在轮询状态...', theme: 'success' });
        startPolling(res.publish_id);
      } else {
        Toast({ message: res.message || '发布提交失败', theme: 'error' });
      }
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '发布提交失败', theme: 'error' });
    } finally {
      setSaving(false);
    }
  };

  const startPolling = async (pid: string) => {
    setPolling(true);
    let attempts = 0;
    const maxAttempts = 20;
    const timer = setInterval(async () => {
      attempts++;
      try {
        const res = await queryPublishStatus(pid);
        if (res.code === 200 && res.data?.publish_status !== undefined) {
          const status = res.data.publish_status;
          setPublishStatus(status);
          if (status === 0 || status === 2 || status === 3 || attempts >= maxAttempts) {
            clearInterval(timer);
            setPolling(false);
            if (status === 0) {
              Toast({ message: '文章发布成功', theme: 'success' });
            }
          }
        }
      } catch { /* 单次轮询失败不中断 */ }
      if (attempts >= maxAttempts) {
        clearInterval(timer);
        setPolling(false);
      }
    }, 3000);
  };

  // ---- 渲染 ----

  return (
    <div className="admin-view">
      <Navbar
        title={`微信文章（${articles.length}/${MAX_ARTICLES}）`}
        leftArrow
        onLeftClick={() => navigate('/admin/entries/operations')}
        fixed
      />
      <div style={{ padding: '12px 16px', paddingBottom: '40px' }}>

        {/* ============ 一键生成课程发布概述 ============ */}
        <div
          style={{
            border: '1px solid var(--secondary)',
            borderRadius: '10px',
            padding: '12px',
            marginBottom: '16px',
            background: 'linear-gradient(135deg, rgba(0,82,217,0.04), rgba(2,150,52,0.04))',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '10px' }}>
            <Sparkles size={16} color="#0052d9" />
            <span style={{ fontSize: '14px', fontWeight: 600 }}>一键生成「课程发布概述」</span>
          </div>

          {/* 时间选择 + 统计按钮 */}
          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap', marginBottom: '10px' }}>
            <label style={{ fontSize: '12px', color: 'var(--muted-foreground)' }}>统计时间：</label>
            <input
              type="date"
              value={courseStartDate}
              onChange={(e) => setCourseStartDate(e.target.value)}
              style={{
                padding: '4px 8px',
                fontSize: '12px',
                border: '1px solid var(--secondary)',
                borderRadius: '4px',
              }}
            />
            <span style={{ fontSize: '12px', color: 'var(--muted-foreground)' }}>至</span>
            <input
              type="date"
              value={courseEndDate}
              onChange={(e) => setCourseEndDate(e.target.value)}
              style={{
                padding: '4px 8px',
                fontSize: '12px',
                border: '1px solid var(--secondary)',
                borderRadius: '4px',
              }}
            />
            <Button
              theme="primary"
              size="small"
              icon={<BarChart3 size={12} />}
              loading={courseStatsLoading}
              onClick={handleCourseStats}
            >
              统计
            </Button>
            <Button
              theme="default"
              size="small"
              icon={<FileText size={12} />}
              loading={generatingSummary}
              disabled={courseList.length === 0}
              onClick={handleGenerateSummary}
            >
              生成概述
            </Button>
          </div>

          {/* 统计结果摘要 */}
          {courseStatsSummary && (
            <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '8px' }}>
              统计范围：<Tag size="small" theme="primary" style={{ marginRight: '6px' }}>
                {courseStartDate} ~ {courseEndDate}
              </Tag>
              共 <strong style={{ color: '#0052d9' }}>{courseStatsSummary.count}</strong> 门课程，
              <strong style={{ color: '#0052d9' }}>{courseStatsSummary.questions}</strong> 道题
            </div>
          )}

          {/* 课程列表预览 */}
          {courseList.length > 0 && (
            <div style={{
              maxHeight: '160px',
              overflowY: 'auto',
              border: '1px solid var(--secondary)',
              borderRadius: '6px',
              padding: '8px',
              marginBottom: '8px',
              background: '#fff',
            }}>
              {courseList.map((c) => (
                <div key={c.id} style={{ fontSize: '12px', padding: '3px 0', borderBottom: '1px dashed var(--secondary)' }}>
                  <Tag size="small" theme="default" style={{ marginRight: '6px' }}>{c.category}</Tag>
                  <span style={{ fontWeight: 500 }}>{c.title}</span>
                  <span style={{ color: 'var(--muted-foreground)', marginLeft: '8px' }}>
                    {c.question_count} 题 · {c.updated_at}
                  </span>
                </div>
              ))}
            </div>
          )}

          {/* 生成的 Markdown 预览 */}
          {generatedSummary && (
            <div style={{
              border: '1px solid var(--secondary)',
              borderRadius: '6px',
              padding: '10px',
              background: '#fff',
              marginBottom: '8px',
            }}>
              <div style={{ fontSize: '12px', fontWeight: 600, marginBottom: '6px' }}>
                文章标题：{generatedSummary.title}
              </div>
              <div style={{
                fontSize: '11px',
                color: 'var(--muted-foreground)',
                marginBottom: '8px',
                paddingBottom: '6px',
                borderBottom: '1px dashed var(--secondary)',
              }}>
                摘要：{generatedSummary.digest}
              </div>
              <pre style={{
                fontSize: '11px',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
                fontFamily: 'monospace',
                margin: 0,
                maxHeight: '240px',
                overflowY: 'auto',
              }}>
                {generatedSummary.markdown}
              </pre>
              <Button
                theme="primary"
                size="small"
                onClick={applySummaryToEditor}
                style={{ marginTop: '8px', width: '100%' }}
              >
                一键填入第1篇文章编辑器
              </Button>
            </div>
          )}
        </div>
        {/* ============ /一键生成课程发布概述 ============ */}

        {articles.map((article, index) => (
          <div
            key={index}
            style={{
              border: '1px solid var(--secondary)',
              borderRadius: '10px',
              padding: '12px',
              marginBottom: '16px',
              position: 'relative',
            }}
          >
            {/* 文章序号 + 删除按钮 */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '10px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <GripVertical size={14} color="var(--muted-foreground)" />
                <span style={{ fontSize: '14px', fontWeight: 600 }}>
                  第 {index + 1} 篇{index === 0 && <span style={{ fontSize: '11px', color: 'var(--muted-foreground)', marginLeft: '4px' }}>（头条·大封面）</span>}
                </span>
              </div>
              <Button
                theme="danger"
                size="small"
                variant="text"
                icon={<Trash2 size={14} />}
                onClick={() => removeArticle(index)}
              >
                删除
              </Button>
            </div>

            {/* 标题 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                标题 <span style={{ color: '#e34d59' }}>*</span>（≤32字）
              </div>
              <Input
                value={article.title}
                onChange={(v) => updateArticle(index, { title: String(v) })}
                placeholder="请输入文章标题"
                maxlength={32}
                style={{ width: '100%' }}
              />
            </div>

            {/* 作者 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                作者（≤16字，选填）
              </div>
              <Input
                value={article.author}
                onChange={(v) => updateArticle(index, { author: String(v) })}
                placeholder="作者名"
                maxlength={16}
                style={{ width: '100%' }}
              />
            </div>

            {/* 摘要 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                摘要（≤120字，不填自动抓正文前54字）
              </div>
              <Textarea
                value={article.digest}
                onChange={(v) => updateArticle(index, { digest: String(v) })}
                placeholder="摘要"
                maxlength={120}
                autosize={{ minRows: 1, maxRows: 3 }}
                style={{ width: '100%' }}
              />
            </div>

            {/* 正文 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                正文 Markdown <span style={{ color: '#e34d59' }}>*</span>（支持标题/列表/表格/图片等）
              </div>
              <input
                ref={(el) => { if (el) contentImageInputRefs.current.set(index, el); else contentImageInputRefs.current.delete(index); }}
                type="file"
                accept="image/jpeg,image/png"
                style={{ display: 'none' }}
                onChange={(e) => handleContentImageSelect(index, e)}
              />
              <Button
                theme="default"
                size="small"
                icon={<Upload size={12} />}
                loading={article.contentImageUploading}
                onClick={() => contentImageInputRefs.current.get(index)?.click()}
                style={{ marginBottom: '6px' }}
              >
                上传正文图片（自动插入 Markdown）
              </Button>
              <Textarea
                value={article.content}
                onChange={(v) => updateArticle(index, { content: String(v) })}
                placeholder={'在此编写正文，支持 Markdown 语法：\n# 标题\n**加粗**\n- 列表项\n| 表格 |\n> 引用'}
                autosize={{ minRows: 8, maxRows: 20 }}
                style={{ width: '100%', fontFamily: 'monospace', fontSize: '12px' }}
              />
            </div>

            {/* 阅读原文 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                阅读原文链接（选填）
              </div>
              <Input
                value={article.contentSourceUrl}
                onChange={(v) => updateArticle(index, { contentSourceUrl: String(v) })}
                placeholder="https://..."
                style={{ width: '100%' }}
              />
            </div>

            {/* 封面图 */}
            <div style={{ marginBottom: '8px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '2px' }}>
                封面图 <span style={{ color: '#e34d59' }}>*</span>
              </div>
              <input
                ref={(el) => { if (el) coverInputRefs.current.set(index, el); else coverInputRefs.current.delete(index); }}
                type="file"
                accept="image/jpeg,image/png"
                style={{ display: 'none' }}
                onChange={(e) => handleCoverSelect(index, e)}
              />
              <Button
                theme="default"
                size="small"
                icon={<Upload size={12} />}
                loading={article.coverUploading}
                onClick={() => coverInputRefs.current.get(index)?.click()}
                style={{ marginBottom: '6px' }}
              >
                选择封面图（≤10MB）
              </Button>
              {article.coverPreview && (
                <img
                  src={article.coverPreview}
                  alt="封面预览"
                  style={{ width: '100px', height: '56px', objectFit: 'cover', borderRadius: '4px', border: '1px solid var(--secondary)', display: 'block', marginBottom: '6px' }}
                />
              )}
              <Input
                value={article.thumbMediaId}
                onChange={(v) => updateArticle(index, { thumbMediaId: String(v) })}
                placeholder="上传后自动填充，也可手动粘贴"
                style={{ width: '100%' }}
              />
            </div>

            {/* 评论开关 */}
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <input
                type="checkbox"
                id={`comment-${index}`}
                checked={article.needComment}
                onChange={(e) => updateArticle(index, { needComment: e.target.checked })}
              />
              <label htmlFor={`comment-${index}`} style={{ fontSize: '12px' }}>
                打开评论
              </label>
            </div>
          </div>
        ))}

        {/* 添加文章按钮 */}
        <Button
          theme="default"
          icon={<Plus size={16} />}
          onClick={addArticle}
          style={{ width: '100%', marginBottom: '16px' }}
          disabled={articles.length >= MAX_ARTICLES}
        >
          {articles.length >= MAX_ARTICLES ? `已达上限（${MAX_ARTICLES}篇）` : '添加下一篇文章'}
        </Button>

        {/* 操作按钮 */}
        <div style={{ display: 'flex', gap: '12px' }}>
          <Button
            theme="primary"
            variant="outline"
            loading={saving}
            onClick={handleCreateDraft}
            style={{ flex: 1 }}
          >
            创建草稿（{articles.length}篇）
          </Button>
          <Button
            theme="primary"
            loading={saving || polling}
            disabled={!draftMediaId || polling}
            onClick={handleSubmitPublish}
            style={{ flex: 1 }}
          >
            {polling ? '发布中...' : '提交发布'}
          </Button>
        </div>

        {/* 发布状态展示 */}
        {(draftMediaId || publishId || publishStatus !== null) && (
          <div style={{ marginTop: '20px', padding: '12px', background: 'var(--secondary)', borderRadius: '8px' }}>
            <div style={{ fontSize: '13px', fontWeight: 600, marginBottom: '8px' }}>发布状态</div>
            {draftMediaId && (
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '4px' }}>
                草稿 media_id: <code style={{ fontSize: '11px' }}>{draftMediaId.substring(0, 40)}...</code>
              </div>
            )}
            {publishId && (
              <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', marginBottom: '4px' }}>
                publish_id: <code style={{ fontSize: '11px' }}>{publishId}</code>
              </div>
            )}
            {publishStatus !== null && (
              <div style={{ marginTop: '8px' }}>
                <Tag
                  theme={publishStatus === 0 ? 'success' : publishStatus === 1 ? 'warning' : 'danger'}
                  size="small"
                >
                  {PUBLISH_STATUS_LABELS[publishStatus] ?? `未知状态(${publishStatus})`}
                </Tag>
              </div>
            )}
          </div>
        )}

        {/* 已发布文章列表 */}
        <div style={{ marginTop: '24px', borderTop: '1px solid var(--secondary)', paddingTop: '16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
            <span style={{ fontSize: '15px', fontWeight: 600 }}>已发布文章（{publishedTotal}）</span>
            <Button
              theme="default"
              size="small"
              loading={publishedLoading}
              onClick={() => loadPublishedArticles(0)}
            >
              刷新列表
            </Button>
          </div>

          {publishedArticles.length === 0 && !publishedLoading && (
            <div style={{ fontSize: '12px', color: 'var(--muted-foreground)', textAlign: 'center', padding: '20px 0' }}>
              暂无已发布文章，点击「刷新列表」加载
            </div>
          )}

          {publishedArticles.map((item) => {
            const firstArticle = item.content?.news_item?.[0];
            return (
              <div
                key={item.article_id}
                style={{
                  border: '1px solid var(--secondary)',
                  borderRadius: '8px',
                  padding: '10px',
                  marginBottom: '8px',
                }}
              >
                <div style={{ display: 'flex', gap: '10px' }}>
                  {firstArticle?.thumb_url ? (
                    <img
                      src={firstArticle.thumb_url}
                      alt="封面"
                      style={{ width: '60px', height: '60px', objectFit: 'cover', borderRadius: '4px', flexShrink: 0 }}
                    />
                  ) : (
                    <div style={{ width: '60px', height: '60px', background: 'var(--secondary)', borderRadius: '4px', flexShrink: 0 }} />
                  )}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: '13px', fontWeight: 500, marginBottom: '4px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {firstArticle?.title || '(无标题)'}
                    </div>
                    {firstArticle?.digest && (
                      <div style={{ fontSize: '11px', color: 'var(--muted-foreground)', marginBottom: '4px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {firstArticle.digest}
                      </div>
                    )}
                    <div style={{ fontSize: '10px', color: 'var(--muted-foreground)' }}>
                      {firstArticle?.author ? `${firstArticle.author} · ` : ''}{formatTime(item.update_time)}
                      {item.content?.news_item && item.content.news_item.length > 1 && (
                        <Tag size="small" theme="primary" style={{ marginLeft: '6px' }}>
                          {item.content.news_item.length}篇
                        </Tag>
                      )}
                    </div>
                    {firstArticle?.url && (
                      <a
                        href={firstArticle.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{ fontSize: '11px', color: '#0052d9', marginTop: '4px', display: 'inline-block' }}
                      >
                        查看原文 →
                      </a>
                    )}
                  </div>
                </div>
              </div>
            );
          })}

          {/* 分页 */}
          {publishedTotal > 10 && (
            <div style={{ display: 'flex', justifyContent: 'center', gap: '8px', marginTop: '12px' }}>
              <Button
                theme="default"
                size="small"
                disabled={publishedOffset === 0 || publishedLoading}
                onClick={() => loadPublishedArticles(Math.max(0, publishedOffset - 10))}
              >
                上一页
              </Button>
              <Button
                theme="default"
                size="small"
                disabled={publishedOffset + 10 >= publishedTotal || publishedLoading}
                onClick={() => loadPublishedArticles(publishedOffset + 10)}
              >
                下一页
              </Button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
