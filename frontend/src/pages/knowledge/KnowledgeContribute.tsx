// 用户自助知识补充（ORS-1332）：先搜相似知识，再写标题/正文；可勾选关联 USP 版本。
// 入口：我要摇人导航栏 / 空会话卡片 / AI 回答下方「补充答案」。
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar, Toast } from 'tdesign-mobile-react';
import { ApiError } from '@/api/client';
import {
  fetchAnswerPreview,
  fetchMyKnowledgeDetail,
  fetchSimilarKnowledge,
  submitKnowledge,
  updateMyKnowledge,
  type SimilarKnowledgeItem,
  type SimilarKnowledgeResult,
} from '@/api/kbSupplement';
import { fetchUspManagedVersions, type UspManagedVersion } from '@/api/usp';
import KbSupplementEditor from '@/shared/components/KbSupplementEditor';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';

const CSS = `
.kc-page { min-height: 100vh; background: #f6f7f9; padding-bottom: 96px; }
.kc-wrap { padding: 12px 14px 0; }
.kc-card { background: #fff; border-radius: 14px; padding: 14px; margin-bottom: 12px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.kc-title { font-size: 17px; font-weight: 700; color: #111827; margin: 0 0 6px; }
.kc-sub { font-size: 13px; color: #6b7280; line-height: 1.6; margin: 0; }
.kc-reward { display: inline-flex; align-items: center; gap: 4px; margin-top: 8px; padding: 3px 8px; border-radius: 999px; background: #fff7ed; color: #c2410c; font-size: 12px; }
.kc-label { display: block; font-size: 13px; font-weight: 600; color: #374151; margin: 14px 0 6px; }
.kc-input, .kc-textarea { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px 12px; font-size: 14px; background: #fff; outline: none; font-family: inherit; }
.kc-input:focus, .kc-textarea:focus { border-color: #93c5fd; }
.kc-textarea { min-height: 150px; resize: vertical; line-height: 1.7; }
.kc-search { display: flex; gap: 8px; }
.kc-search .kc-input { flex: 1; }
.kc-search button { flex: none; border: 1px solid #2563eb; background: #fff; color: #2563eb; border-radius: 10px; padding: 0 14px; font-size: 13px; }
.kc-results { margin-top: 10px; display: grid; gap: 8px; }
.kc-hit { border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px; background: #fbfdff; }
.kc-hit .t { font-size: 14px; font-weight: 600; color: #111827; line-height: 1.5; }
.kc-hit .s { margin-top: 4px; font-size: 12.5px; color: #6b7280; line-height: 1.6; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.kc-hit .m { margin-top: 6px; display: flex; gap: 6px; flex-wrap: wrap; font-size: 11.5px; color: #475569; }
.kc-hit .m span { background: #f1f5f9; border-radius: 5px; padding: 1px 6px; }
.kc-warn { margin-top: 10px; border: 1px solid #fcd34d; background: #fffbeb; border-radius: 10px; padding: 10px; font-size: 13px; color: #92400e; line-height: 1.6; }
.kc-ack { display: flex; align-items: flex-start; gap: 8px; margin-top: 10px; font-size: 13px; color: #92400e; }
.kc-ack input { margin-top: 2px; }
.kc-ok { margin-top: 10px; font-size: 12.5px; color: #16a34a; }
.kc-usp { display: flex; align-items: center; gap: 8px; font-size: 14px; color: #374151; }
.kc-usp input { width: 16px; height: 16px; }
.kc-version { margin-top: 8px; }
.kc-version select { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px 12px; font-size: 14px; background: #fff; }
.kc-submit { width: 100%; margin-top: 16px; border: none; border-radius: 12px; padding: 13px; font-size: 15px; font-weight: 600; color: #fff; background: #2563eb; }
.kc-submit:disabled { background: #93c5fd; }
.kc-mine { display: inline-flex; margin-top: 8px; font-size: 12.5px; color: #2563eb; }
.kc-error { margin-top: 8px; font-size: 12.5px; color: #dc2626; }
.kc-ai-btn { border: 1px solid #c7d2fe; background: #eef2ff; color: #4338ca; border-radius: 10px; padding: 8px 12px; font-size: 13px; cursor: pointer; }
.kc-ai-btn:disabled { opacity: .6; }
.kc-preview { margin-top: 8px; border: 1px solid #e0e7ff; background: #f8faff; border-radius: 10px; padding: 10px 12px; font-size: 13.5px; line-height: 1.7; color: #1f2937; }
.kc-preview-title { font-weight: 600; color: #3730a3; margin-bottom: 4px; }
.kc-preview-note { margin-top: 8px; font-size: 12px; color: #6b7280; line-height: 1.6; }
`;

function scoreLabel(item: SimilarKnowledgeItem): string {
  if (item.kind === 'supplement') {
    if (item.status === 'approved') return '已入库';
    if (item.status === 'submitted' || item.status === 'reviewing') return '待审核投稿';
    return '知识补充';
  }
  return '官方知识';
}

export default function KnowledgeContribute() {
  const nav = useNavigate();
  const [params] = useSearchParams();
  const editId = params.get('edit') || '';
  const feedbackId = params.get('feedback_id') || '';
  const [title, setTitle] = useState(params.get('title') || '');
  const [content, setContent] = useState(params.get('content') || '');
  const [relatedUsp, setRelatedUsp] = useState(false);
  const [version, setVersion] = useState('');
  const [versions, setVersions] = useState<UspManagedVersion[]>([]);
  const [versionError, setVersionError] = useState('');
  const [similar, setSimilar] = useState<SimilarKnowledgeResult | null>(null);
  const [searching, setSearching] = useState(false);
  const [ack, setAck] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [loadingEdit, setLoadingEdit] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [preview, setPreview] = useState<{ answer: string; has_knowledge: boolean; degraded?: boolean } | null>(null);

  // 编辑已驳回/待审核的投稿：回填正文与版本
  useEffect(() => {
    if (!editId) return;
    setLoadingEdit(true);
    fetchMyKnowledgeDetail(editId)
      .then((data) => {
        setTitle(data.title);
        setContent(data.content || '');
        setRelatedUsp(Boolean(data.related_usp));
        setVersion(data.usp_version || '');
      })
      .catch(() => Toast({ message: '投稿加载失败', theme: 'error' }))
      .finally(() => setLoadingEdit(false));
  }, [editId]);

  // 版本列表：登录即可读（快速提单同款接口）
  useEffect(() => {
    if (!relatedUsp || versions.length) return;
    fetchUspManagedVersions()
      .then((data) => {
        setVersions(data.items || []);
        setVersion((current) => current || data.current_version_id || data.items?.[0]?.version_id || '');
        setVersionError('');
      })
      .catch(() => setVersionError('版本列表加载失败，可先不关联版本'));
  }, [relatedUsp, versions.length]);

  // 标题输入后防抖检索；高相似时要求勾选确认
  useEffect(() => {
    const q = title.trim();
    if (q.length < 2) {
      setSimilar(null);
      return;
    }
    const timer = window.setTimeout(() => {
      setSearching(true);
      fetchSimilarKnowledge(q)
        .then((data) => setSimilar(data))
        .catch(() => setSimilar(null))
        .finally(() => setSearching(false));
    }, 600);
    return () => window.clearTimeout(timer);
  }, [title]);

  const highSimilarity = Boolean(similar?.high_similarity);
  const canSubmit = useMemo(() => {
    if (submitting || loadingEdit) return false;
    if (title.trim().length < 2 || content.trim().length < 10) return false;
    if (highSimilarity && !ack) return false;
    return true;
  }, [ack, content, highSimilarity, loadingEdit, submitting, title]);

  const doSubmit = useCallback(async () => {
    if (!canSubmit) {
      if (highSimilarity && !ack) Toast({ message: '请先勾选确认「已知有相似知识」', theme: 'warning' });
      else Toast({ message: '请填写完整标题和内容', theme: 'warning' });
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      if (editId) {
        await updateMyKnowledge(editId, {
          content: content.trim(),
          related_usp: relatedUsp,
          usp_version: relatedUsp && version ? version : null,
          duplicate_ack: ack,
        });
        Toast({ message: '已提交，等待审核', theme: 'success' });
      } else {
        await submitKnowledge({
          title: title.trim(),
          content: content.trim(),
          related_usp: relatedUsp,
          usp_version: relatedUsp && version ? version : null,
          duplicate_ack: ack,
          feedback_id: feedbackId || null,
        });
        Toast({ message: '已提交，审核通过后有奖励', theme: 'success' });
      }
      nav('/knowledge/mine', { replace: true });
    } catch (e) {
      if (e instanceof ApiError) {
        const detail = (e.errorBody as { detail?: Record<string, unknown> } | undefined)?.detail;
        if (e.statusCode === 409 && detail?.code === 'DUPLICATE_WARNING') {
          setSimilar({
            items: (detail.items as SimilarKnowledgeItem[]) || [],
            high_similarity: true,
            threshold: Number(detail.threshold || 0.55),
          });
          setAck(false);
          Toast({ message: '发现相似知识，请先确认', theme: 'warning' });
        } else if (e.statusCode === 409 && detail?.code === 'ALREADY_EXISTS') {
          Toast({ message: String(detail.message || '相同标题已存在'), theme: 'warning' });
        } else {
          setError(e.message || '提交失败，请稍后重试');
        }
      } else {
        setError('提交失败，请稍后重试');
      }
    } finally {
      setSubmitting(false);
    }
  }, [ack, canSubmit, content, editId, feedbackId, highSimilarity, nav, relatedUsp, title, version]);

  return (
    <div className="kc-page">
      <style>{CSS}</style>
      <Navbar title={editId ? '修改知识补充' : '补充知识'} leftArrow onLeftClick={() => nav(-1)} fixed />
      <div style={{ height: 56 }} />
      <div className="kc-wrap">
        <section className="kc-card">
          <h1 className="kc-title">{editId ? '修改后重新提交' : '先搜一下，避免重复补充'}</h1>
          <p className="kc-sub">
            输入标题会自动检索已有知识；确认没有重复后，再写正文提交审核。
          </p>
          <label className="kc-label">知识点标题</label>
          <div className="kc-search">
            <input
              className="kc-input"
              value={title}
              maxLength={100}
              disabled={Boolean(editId)}
              onChange={(e) => { setTitle(e.target.value); setSimilar(null); setAck(false); setPreview(null); }}
              placeholder="输入标题，自动检索相似知识"
            />
            <button type="button" onClick={() => {
              const q = title.trim();
              if (q.length < 2) return;
              setSearching(true);
              fetchSimilarKnowledge(q).then(setSimilar).catch(() => setSimilar(null)).finally(() => setSearching(false));
            }}>{searching ? '搜索中' : '搜索'}</button>
          </div>
          {similar?.items?.length ? (
            <div className="kc-results">
              {similar.items.map((item) => (
                <div key={`${item.kind}-${item.id || item.source_file || item.title}`} className="kc-hit">
                  <div className="t">{item.title || '(无标题)'}</div>
                  {item.snippet && <div className="s">{item.snippet}</div>}
                  <div className="m">
                    <span>{scoreLabel(item)}</span>
                    <span>相似度 {Math.round(Number(item.score || 0) * 100)}%</span>
                    {item.usp_version && <span>v{item.usp_version}</span>}
                  </div>
                </div>
              ))}
            </div>
          ) : (!searching && title.trim().length >= 2 && similar ? (
            <div className="kc-ok">没有找到相似知识，可以补充。</div>
          ) : null)}
          {highSimilarity && (
            <div className="kc-warn">
              已有相似知识，请先确认；如果你认为确实缺失，请勾选后提交，审核人会再核对。
              <label className="kc-ack">
                <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                <span>我已确认，仍要补充（并说明与已有知识的差异）</span>
              </label>
            </div>
          )}
          {title.trim().length >= 2 && (
            <div style={{ marginTop: 10 }}>
              <button
                type="button"
                className="kc-ai-btn"
                disabled={previewLoading}
                onClick={() => {
                  const q = title.trim();
                  if (q.length < 2) return;
                  setPreviewLoading(true);
                  fetchAnswerPreview(q)
                    .then((data) => setPreview({ answer: data.answer || '', has_knowledge: Boolean(data.has_knowledge), degraded: data.degraded }))
                    .catch(() => setPreview({ answer: '', has_knowledge: false, degraded: true }))
                    .finally(() => setPreviewLoading(false));
                }}
              >
                {previewLoading ? 'AI 回答生成中…' : '看看 AI 现在怎么回答这个问题'}
              </button>
              {preview && (
                <div className="kc-preview">
                  {preview.degraded && !preview.answer
                    ? 'AI 预览暂时不可用，请以检索结果为准。'
                    : preview.answer
                      ? (
                        <>
                          <div className="kc-preview-title">AI 现在会这样回答：</div>
                          <MarkdownRenderer content={preview.answer} compact />
                          <div className="kc-preview-note">如果 AI 已经能回答，说明知识库可能已有相关内容，请先确认是否有必要补充。</div>
                        </>
                      )
                      : '知识库暂无相关内容，欢迎补充。'}
                </div>
              )}
            </div>
          )}
        </section>

        <section className="kc-card">
          <h1 className="kc-title">{editId ? '修改后重新提交' : '补充一条知识'}</h1>
          <p className="kc-sub">
            写清楚现象、操作步骤和结论。审核通过后会发放奖励；已经有相似知识时，请先确认再提交。
          </p>
          <span className="kc-reward">审核通过有奖励 · 由审核人按质量定档</span>
          <label className="kc-label">知识点内容</label>
          <KbSupplementEditor value={content} onChange={setContent} />
          <label className="kc-label">关联 USP</label>
          <label className="kc-usp">
            <input type="checkbox" checked={relatedUsp} onChange={(e) => setRelatedUsp(e.target.checked)} />
            <span>这条知识与 USP 某个版本相关</span>
          </label>
          {relatedUsp && (
            <div className="kc-version">
              <select value={version} onChange={(e) => setVersion(e.target.value)}>
                <option value="">不确定 / 最新版本</option>
                {versions.map((item) => (
                  <option key={item.version_id} value={item.version_id}>{item.version_id}</option>
                ))}
              </select>
              {versionError && <div className="kc-error">{versionError}</div>}
            </div>
          )}
          {error && <div className="kc-error">{error}</div>}
          <button type="button" className="kc-submit" disabled={!canSubmit} onClick={() => void doSubmit()}>
            {submitting ? '提交中…' : highSimilarity && !ack ? '请先勾选确认' : '提交审核'}
          </button>
          <span className="kc-mine" onClick={() => nav('/knowledge/mine')}>我的投稿 →</span>
        </section>
      </div>
    </div>
  );
}
