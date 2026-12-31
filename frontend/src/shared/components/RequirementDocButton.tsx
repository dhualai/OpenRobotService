/**
 * 详情页「添加需求文档」入口：
 * - 按钮挂在「问题描述」标题行右侧（与「详细问题文档」并列）
 * - 弹窗内：
 *   - 已关联的需求文档列表（标题 + 蓝色下划线链接，点击跳转智库详情）
 *   - 下拉选择器：从智库拉取需求文档列表，支持多选（点击添加到已关联列表）
 *   - 「保存」按钮整体提交列表
 * - 仅需求单（ticket_type=requirement）时渲染
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';
import AppButton from '@/shared/components/AppButton';
import { linkRequirementDoc, type RequirementDocItem } from '@/api/ticket';
import { fetchTopologyDocuments, topologyDocumentUrl, type TopologyDocumentOption } from '@/api/productDocuments';
import { isPC } from '@/shared/utils/device';

interface Props {
  taskId: number | string;
  /** 当前已关联的需求文档列表（来自 detail.metadata_info.requirement_docs） */
  currentDocs?: RequirementDocItem[];
  /** 是否可编辑（处理人/创建人） */
  canEdit: boolean;
  /** 关联成功后回调（刷新详情） */
  onLinked?: () => void;
}

export default function RequirementDocButton({ taskId, currentDocs = [], canEdit, onLinked }: Props) {
  const [visible, setVisible] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadingOptions, setLoadingOptions] = useState(false);
  const [options, setOptions] = useState<TopologyDocumentOption[]>([]);
  const [selectedId, setSelectedId] = useState<string>('');
  const [docs, setDocs] = useState<RequirementDocItem[]>([]);
  const pc = isPC();

  if (!canEdit) return null;

  // 打开弹窗时：初始化已关联列表 + 拉取智库需求文档列表
  // 只在 visible 从 false → true 时初始化一次，避免父组件重新渲染时覆盖用户已添加但未保存的文档
  const prevVisibleRef = useRef(false);
  useEffect(() => {
    if (!visible) {
      prevVisibleRef.current = false;
      return;
    }
    if (prevVisibleRef.current) return; // 已初始化过，跳过
    prevVisibleRef.current = true;

    setDocs(currentDocs);
    setSelectedId('');
    setLoadingOptions(true);
    fetchTopologyDocuments('usp')
      .then((list) => {
        // 只保留 requirement 类型（智库需求文档），过滤掉 module
        setOptions(list.filter((o) => o.type === 'requirement'));
      })
      .catch(() => {
        Toast({ message: '拉取智库需求文档列表失败', theme: 'error' });
      })
      .finally(() => setLoadingOptions(false));
    // 故意不依赖 currentDocs：只在弹窗打开时初始化一次，之后用户操作不被重置
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);

  // 已关联文档 id 集合（用于下拉选项禁用）
  const linkedIds = useMemo(() => new Set(docs.map((d) => d.id)), [docs]);

  const handleAdd = () => {
    if (!selectedId) {
      Toast({ message: '请先选择要关联的需求文档', theme: 'warning' });
      return;
    }
    const opt = options.find((o) => o.id === selectedId);
    if (!opt) return;
    if (linkedIds.has(opt.id)) {
      Toast({ message: '该文档已在已关联列表中', theme: 'warning' });
      return;
    }
    const url = topologyDocumentUrl('usp', opt);
    setDocs((prev) => [...prev, { id: opt.id, title: opt.title, url }]);
    setSelectedId('');
  };

  const handleRemove = (id: string) => {
    setDocs((prev) => prev.filter((d) => d.id !== id));
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      await linkRequirementDoc(taskId, docs);
      Toast({ message: docs.length ? `已关联 ${docs.length} 篇需求文档` : '已清空关联', theme: 'success' });
      setVisible(false);
      onLinked?.();
    } catch (e) {
      Toast({ message: `操作失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <button
        type="button"
        className="detail-card__h-action"
        style={{ marginLeft: 8 }}
        onClick={() => setVisible(true)}
      >
        {currentDocs.length > 0 ? `需求文档 ✓ (${currentDocs.length})` : '添加需求文档'}
      </button>

      <Popup
        visible={visible}
        placement={pc ? 'center' : 'bottom'}
        onClose={() => setVisible(false)}
        showOverlay
        closeOnOverlayClick
        style={{ zIndex: 12000 }}
      >
        {visible && (
          <div style={{ padding: '20px 16px', maxWidth: 480, margin: '0 auto' }}>
            <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 600 }}>关联需求文档</h3>

            {/* 已关联文档列表 */}
            {docs.length > 0 && (
              <div style={{ marginBottom: 16 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--foreground)', marginBottom: 8 }}>
                  已关联（{docs.length}）
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {docs.map((doc) => {
                    // URL 协议白名单：仅允许 http:// 或 https://，拦截 javascript: 等恶意协议
                    const safeUrl = /^https?:\/\//i.test(doc.url) ? doc.url : '';
                    return (
                    <div
                      key={doc.id || doc.url}
                      style={{
                        display: 'flex', alignItems: 'center', gap: 8,
                        padding: '8px 10px',
                        background: 'var(--secondary)', borderRadius: 8,
                      }}
                    >
                      {safeUrl ? (
                        <a
                          href={safeUrl}
                          target="_blank"
                          rel="noreferrer"
                          style={{
                            flex: 1, fontSize: 13, color: 'var(--blue-2)',
                            textDecoration: 'underline', wordBreak: 'break-all',
                          }}
                        >
                          {doc.title || doc.url}
                        </a>
                      ) : (
                        <span
                          style={{
                            flex: 1, fontSize: 13, color: 'var(--muted-foreground)',
                            wordBreak: 'break-all',
                          }}
                        >
                          {doc.title || doc.url}（链接已被拦截）
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={() => handleRemove(doc.id || doc.url)}
                        style={{
                          flex: '0 0 auto', border: 'none', background: 'transparent',
                          color: 'var(--muted-foreground)', fontSize: 16, cursor: 'pointer',
                          padding: '0 4px',
                        }}
                        aria-label="移除"
                      >
                        ×
                      </button>
                    </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* 下拉选择器：从智库拉取需求文档列表 */}
            <div style={{ marginBottom: 12 }}>
              <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--foreground)', display: 'block', marginBottom: 6 }}>
                从智库选择需求文档
              </label>
              <div style={{ display: 'flex', gap: 8, alignItems: 'stretch' }}>
                <select
                  value={selectedId}
                  onChange={(e) => setSelectedId(e.target.value)}
                  disabled={loadingOptions}
                  style={{
                    flex: '1 1 auto', minWidth: 0, padding: '8px 10px',
                    border: '1px solid var(--border)', borderRadius: 8,
                    fontSize: 13, background: 'var(--background)',
                    color: 'var(--foreground)',
                  }}
                >
                  <option value="">{loadingOptions ? '加载中…' : '请选择需求文档…'}</option>
                  {options.map((opt) => (
                    <option key={opt.id} value={opt.id} disabled={linkedIds.has(opt.id)}>
                      {opt.title}{linkedIds.has(opt.id) ? '（已关联）' : ''}
                    </option>
                  ))}
                </select>
                <AppButton size="small" theme="default" onClick={handleAdd} disabled={!selectedId || loadingOptions} style={{ flex: '0 0 auto' }}>
                  添加
                </AppButton>
              </div>
              {options.length === 0 && !loadingOptions && (
                <div style={{ fontSize: 12, color: 'var(--muted-foreground)', marginTop: 6 }}>
                  智库中暂无需求文档
                </div>
              )}
              {/* 「新建文档」入口：跳转到「我要摇人」聊天页，以智库 Agent 模式开启新对话。
                  路径用 import.meta.env.BASE_URL 拼接：测试 /t/app/、生产 /p/app/，dev / */}
              <a
                href={`${import.meta.env.BASE_URL}call?mode=knowledge&task_id=${encodeURIComponent(String(taskId))}`}
                target="_blank"
                rel="noreferrer"
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 4,
                  fontSize: 12, color: 'var(--blue-2)', textDecoration: 'underline',
                  marginTop: 8,
                }}
              >
                没有要关联的文档？前往 AI 助手新建需求文档 →
              </a>
            </div>

            {/* 操作按钮 */}
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <AppButton size="small" theme="default" onClick={() => setVisible(false)} disabled={saving}>
                取消
              </AppButton>
              <AppButton size="small" theme="primary" onClick={handleSave} loading={saving}>
                保存
              </AppButton>
            </div>
          </div>
        )}
      </Popup>
    </>
  );
}
