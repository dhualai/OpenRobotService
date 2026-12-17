// 用户自助知识补充（ORS-1332）：先看 AI 现在怎么回答，再写标题/正文；可勾选关联 USP 版本。
// 入口：我要摇人导航栏 / 空会话卡片 / AI 回答下方「补充答案」。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Navbar, Toast } from 'tdesign-mobile-react';
import { ApiError } from '@/api/client';
import {
  fetchAnswerPreview,
  fetchMyKnowledgeDetail,
  submitKnowledge,
  updateMyKnowledge,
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
.kc-input { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px 12px; font-size: 14px; background: #fff; outline: none; font-family: inherit; }
.kc-input:focus { border-color: #93c5fd; }
.kc-preview { margin-top: 10px; border: 1px solid #e0e7ff; background: #f8faff; border-radius: 10px; padding: 10px 12px; font-size: 13.5px; line-height: 1.7; color: #1f2937; }
.kc-preview--loading { color: #6b7280; }
.kc-preview-title { font-weight: 600; color: #3730a3; margin-bottom: 4px; }
.kc-preview-note { margin-top: 8px; font-size: 12px; color: #6b7280; line-height: 1.6; }
.kc-usp { display: flex; align-items: center; gap: 8px; font-size: 14px; color: #374151; }
.kc-usp input { width: 16px; height: 16px; }
.kc-version { margin-top: 8px; }
.kc-version select { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 10px 12px; font-size: 14px; background: #fff; }
.kc-submit { width: 100%; margin-top: 16px; border: none; border-radius: 12px; padding: 13px; font-size: 15px; font-weight: 600; color: #fff; background: #2563eb; }
.kc-submit:disabled { background: #93c5fd; }
.kc-mine { display: inline-flex; margin-top: 8px; font-size: 12.5px; color: #2563eb; }
.kc-error { margin-top: 8px; font-size: 12.5px; color: #dc2626; }
`;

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
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [loadingEdit, setLoadingEdit] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [preview, setPreview] = useState<{ answer: string; has_knowledge: boolean; degraded?: boolean } | null>(null);
  const previewSeq = useRef(0);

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

  // 标题停顿 1 秒自动生成 AI 回答预览（旧请求结果按 seq 丢弃）
  useEffect(() => {
    const q = title.trim();
    const seq = ++previewSeq.current;
    setPreview(null);
    if (q.length < 2) {
      setPreviewLoading(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setPreviewLoading(true);
      fetchAnswerPreview(q)
        .then((data) => {
          if (seq !== previewSeq.current) return;
          setPreview({ answer: data.answer || '', has_knowledge: Boolean(data.has_knowledge), degraded: data.degraded });
        })
        .catch(() => {
          if (seq !== previewSeq.current) return;
          setPreview({ answer: '', has_knowledge: false, degraded: true });
        })
        .finally(() => {
          if (seq === previewSeq.current) setPreviewLoading(false);
        });
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [title]);

  const canSubmit = useMemo(() => {
    if (submitting || loadingEdit) return false;
    return title.trim().length >= 2 && content.trim().length >= 10;
  }, [content, loadingEdit, submitting, title]);

  const doSubmit = useCallback(async () => {
    if (!canSubmit) {
      Toast({ message: '请填写完整标题和内容', theme: 'warning' });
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
        });
        Toast({ message: '已提交，等待审核', theme: 'success' });
      } else {
        await submitKnowledge({
          title: title.trim(),
          content: content.trim(),
          related_usp: relatedUsp,
          usp_version: relatedUsp && version ? version : null,
          feedback_id: feedbackId || null,
        });
        Toast({ message: '已提交，审核通过后有奖励', theme: 'success' });
      }
      nav('/knowledge/mine', { replace: true });
    } catch (e) {
      if (e instanceof ApiError) {
        const detail = (e.errorBody as { detail?: Record<string, unknown> } | undefined)?.detail;
        if (e.statusCode === 409 && detail?.code === 'ALREADY_EXISTS') {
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
  }, [canSubmit, content, editId, feedbackId, nav, relatedUsp, title, version]);

  return (
    <div className="kc-page">
      <style>{CSS}</style>
      <Navbar title={editId ? '修改知识补充' : '补充知识'} leftArrow onLeftClick={() => nav(-1)} fixed />
      <div style={{ height: 56 }} />
      <div className="kc-wrap">
        <section className="kc-card">
          <h1 className="kc-title">{editId ? '修改后重新提交' : '先看看 AI 现在怎么回答'}</h1>
          <p className="kc-sub">
            输入标题后会自动基于已入库知识生成 AI 回答，帮你判断是否已经有相关知识。
          </p>
          <label className="kc-label">知识点标题</label>
          <input
            className="kc-input"
            value={title}
            maxLength={100}
            disabled={Boolean(editId)}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="输入知识点标题"
          />
          {title.trim().length >= 2 && (
            <div>
              {previewLoading && !preview && (
                <div className="kc-preview kc-preview--loading">AI 正在阅读知识库…</div>
              )}
              {preview && (
                <div className="kc-preview">
                  {preview.answer ? (
                    <>
                      <div className="kc-preview-title">AI 现在会这样回答：</div>
                      <MarkdownRenderer content={preview.answer} compact />
                      <div className="kc-preview-note">
                        如果 AI 已经能回答，请确认是否还有缺失或差异；仍可继续补充提交，审核人会再核对。
                      </div>
                    </>
                  ) : preview.degraded ? (
                    'AI 预览暂时不可用，可以继续提交。'
                  ) : (
                    '知识库暂无相关内容，欢迎补充。'
                  )}
                </div>
              )}
            </div>
          )}
        </section>

        <section className="kc-card">
          <h1 className="kc-title">{editId ? '修改后重新提交' : '补充一条知识'}</h1>
          <p className="kc-sub">
            写清楚现象、操作步骤和结论。审核通过后会发放奖励。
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
            {submitting ? '提交中…' : '提交审核'}
          </button>
          <span className="kc-mine" onClick={() => nav('/knowledge/mine')}>我的投稿 →</span>
        </section>
      </div>
    </div>
  );
}
