/**
 * 详情页「添加需求文档」入口：
 * - 按钮挂在「问题描述」标题行右侧（与「详细问题文档」并列）
 * - 弹窗内：
 *   - 已关联的需求文档链接展示（蓝色可跳转）+「解除关联」
 *   - 输入框：粘贴智库中已创建的需求文档 URL → 关联
 *   - 「在智库中创建新需求文档」按钮 → 跳转 KB_PORTAL_URL
 * - 仅需求单（ticket_type=requirement）时渲染
 */
import { useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';
import { AppButton } from '@/shared/components/AppButton';
import { linkRequirementDoc } from '@/api/ticket';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';
import { isPC } from '@/shared/utils/device';

interface Props {
  taskId: number | string;
  /** 当前已关联的需求文档 URL（来自 detail.metadata_info.requirement_doc_url） */
  currentDocUrl?: string;
  /** 是否可编辑（处理人/创建人） */
  canEdit: boolean;
  /** 关联成功后回调（刷新详情） */
  onLinked?: () => void;
}

export default function RequirementDocButton({ taskId, currentDocUrl, canEdit, onLinked }: Props) {
  const [visible, setVisible] = useState(false);
  const [urlInput, setUrlInput] = useState(currentDocUrl || '');
  const [saving, setSaving] = useState(false);
  const pc = isPC();

  if (!canEdit) return null;

  const handleLink = async () => {
    const url = urlInput.trim();
    setSaving(true);
    try {
      await linkRequirementDoc(taskId, url);
      Toast({ message: url ? '需求文档已关联' : '已解除关联', theme: 'success' });
      setVisible(false);
      onLinked?.();
    } catch (e) {
      Toast({ message: `操作失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setSaving(false);
    }
  };

  const openCreatePage = () => {
    // 跳转智库需求文档列表页（该页有「新建」按钮，创建后复制 URL 回来关联）
    const listUrl = `${KB_PORTAL_URL.replace(/\/+$/, '')}/usp/requirements`;
    window.open(listUrl, '_blank');
  };

  return (
    <>
      <button
        type="button"
        className="detail-card__h-action"
        style={{ marginLeft: 8 }}
        onClick={() => {
          setUrlInput(currentDocUrl || '');
          setVisible(true);
        }}
      >
        {currentDocUrl ? '需求文档 ✓' : '添加需求文档'}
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

            {/* 已关联展示 */}
            {currentDocUrl && (
              <div style={{ marginBottom: 16, padding: '10px 12px', background: 'var(--secondary)', borderRadius: 8 }}>
                <div style={{ fontSize: 12, color: 'var(--muted-foreground)', marginBottom: 4 }}>当前已关联：</div>
                <a
                  href={currentDocUrl}
                  target="_blank"
                  rel="noreferrer"
                  style={{ color: 'var(--blue-2)', fontSize: 13, wordBreak: 'break-all' }}
                >
                  {currentDocUrl}
                </a>
              </div>
            )}

            {/* 输入框 */}
            <div style={{ marginBottom: 12 }}>
              <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--foreground)', display: 'block', marginBottom: 6 }}>
                需求文档 URL
              </label>
              <input
                type="text"
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                placeholder="粘贴智库中已创建的需求文档链接（留空解除关联）"
                style={{
                  width: '100%', padding: '8px 10px', border: '1px solid var(--border)',
                  borderRadius: 8, fontSize: 13, background: 'var(--background)',
                  color: 'var(--foreground)', boxSizing: 'border-box',
                }}
              />
            </div>

            {/* 操作按钮 */}
            <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
              <AppButton size="small" theme="primary" onClick={handleLink} loading={saving}>
                {currentDocUrl ? '更新关联' : '关联文档'}
              </AppButton>
              {currentDocUrl && (
                <AppButton size="small" theme="default" onClick={() => setUrlInput('')} disabled={saving}>
                  清除
                </AppButton>
              )}
            </div>

            {/* 跳转创建 */}
            <div style={{ borderTop: '1px solid var(--border)', paddingTop: 12 }}>
              <div style={{ fontSize: 12, color: 'var(--muted-foreground)', marginBottom: 6 }}>
                还没有需求文档？在智库需求列表中新建，然后复制文档链接回到这里关联：
              </div>
              <AppButton size="small" theme="default" onClick={openCreatePage}>
                前往智库需求列表
              </AppButton>
            </div>
          </div>
        )}
      </Popup>
    </>
  );
}
