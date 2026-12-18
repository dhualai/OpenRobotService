import { useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import { setAiParticipationMode, type AiParticipationMode } from '@/api/ticket';
import './AiParticipationToggle.css';

interface AiParticipationToggleProps {
  taskId?: string | number | null;
  mode: AiParticipationMode;
  onChange?: (mode: AiParticipationMode) => void;
}

/**
 * 工单讨论区标题右侧的 U老师 主动回复开关。
 *
 * 开着时 ai_summary 更新后 U老师 可主动判断并加入讨论；关掉后只在用户显式
 * @U老师 时回复（单张工单的 metadata_info.ai_participation_mode = "manual"）。
 */
export default function AiParticipationToggle({
  taskId,
  mode,
  onChange,
}: AiParticipationToggleProps) {
  const [saving, setSaving] = useState(false);
  if (taskId === undefined || taskId === null || taskId === '') return null;
  const active = mode !== 'manual';

  const toggle = async () => {
    if (saving) return;
    const next: AiParticipationMode = active ? 'manual' : 'active';
    setSaving(true);
    try {
      const res = await setAiParticipationMode(taskId, next);
      const saved: AiParticipationMode =
        res?.data?.ai_participation_mode === 'manual' ? 'manual' : next;
      onChange?.(saved);
      Toast({
        message: saved === 'manual'
          ? '已关闭主动回复，U老师 仅在被 @ 时回复'
          : '已开启 U老师 主动回复',
        theme: 'success',
      });
    } catch (err) {
      Toast({
        message: `设置失败：${err instanceof Error ? err.message : '请稍后重试'}`,
        theme: 'error',
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <button
      type="button"
      role="switch"
      aria-checked={active}
      aria-label="U老师主动回复"
      title={active
        ? 'U老师 会在合适时机主动加入讨论；点击关闭后仅在你 @U老师 时回复'
        : '已关闭主动回复；点击开启 U老师 主动加入讨论'}
      className={`ai-participation-toggle${active ? ' is-active' : ''}${saving ? ' is-saving' : ''}`}
      disabled={saving}
      onClick={(e) => {
        e.stopPropagation();
        void toggle();
      }}
    >
      <span className="ai-participation-toggle__dot" aria-hidden="true" />
      <span className="ai-participation-toggle__label">主动回复</span>
      <span className="ai-participation-toggle__state">{saving ? '…' : (active ? '开' : '关')}</span>
    </button>
  );
}
