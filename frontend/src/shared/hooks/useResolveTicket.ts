import { useEffect, useMemo, useRef, useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import { createRequest, ApiError } from '@/api/client';
import API_CONFIG from '@/config/api';
import type { BlockedErrorDetail } from '@/api/ticket';

/** 结束工单弹窗展示所需的最小工单信息 */
export interface ResolveTicketInfo {
  id?: string;
  title?: string;
  description?: string;
}

/**
 * 结束工单（确认完成）逻辑 hook：系统任务详情页与历史工单详情页复用。
 * 封装：解决方式弹窗状态、AI 生成解决方式（POST /{id}/resolution-summary）、轮询回读、
 * 确认完成（PATCH /{id}/status → resolved）。afterResolve 用于确认完成后触发全局列表刷新。
 * onBlocked 用于处理 422 阻塞校验失败时的回调（展示阻塞详情）。
 */
export function useResolveTicket(
  taskId: string | number,
  detail: ResolveTicketInfo | null,
  refreshDetail: () => Promise<void>,
  afterResolve?: () => void,
  onBlocked?: (detail: BlockedErrorDetail) => void,
) {
  const request = useMemo(() => createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务'), []);

  const [showResolutionPopup, setShowResolutionPopup] = useState(false);
  const [resolutionText, setResolutionText] = useState('');
  const [resolutionLoading, setResolutionLoading] = useState(false);
  const [resolutionFailed, setResolutionFailed] = useState(false);
  const [resolutionPolling, setResolutionPolling] = useState(false);
  // AI 判定当前无解决方案（仅占位提示，不填入输入框）
  const [resolutionNoSolution, setResolutionNoSolution] = useState(false);
  // 确认完成提交中（防重复提交）
  const [resolutionSubmitting, setResolutionSubmitting] = useState(false);
  // 标记是否已"确认完成"成功（成功后关闭弹窗不应清除草稿；取消/遮罩关闭才清除）
  const resolveConfirmedRef = useRef(false);
  // 取消、切换工单和重试时使上一轮异步响应失效。
  const generation = useRef(0);
  const deadline = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const invalidate = () => {
    generation.current += 1;
    clearTimeout(deadline.current);
  };
  useEffect(() => () => {
    generation.current += 1;
    clearTimeout(deadline.current);
  }, [taskId, detail?.id]);

  const handleResolveClick = () => {
    if (!detail?.id) return;
    invalidate();
    resolveConfirmedRef.current = false; // 重置确认标志（新一次打开）
    setShowResolutionPopup(true);
    setResolutionText('');
    setResolutionLoading(false);
    setResolutionFailed(false);
    setResolutionPolling(false);
    setResolutionNoSolution(false);
  };

  const handleGenerateResolution = async () => {
    if (!detail?.id || resolutionLoading) return;
    invalidate();
    const run = generation.current;
    setResolutionLoading(true);
    setResolutionFailed(false);
    setResolutionPolling(false);
    setResolutionNoSolution(false);

    const finish = (failed: boolean) => {
      if (run !== generation.current) return;
      invalidate();
      setResolutionLoading(false);
      setResolutionPolling(false);
      setResolutionFailed(failed);
    };
    // 总时限覆盖首次发起、等待轮询及网络请求本身。
    deadline.current = setTimeout(() => finish(true), 30_000);
    let start = true;
    while (run === generation.current) {
      try {
        const res = await request<{ status: string; resolution_summary?: string }>(
          `/${detail.id}/resolution-summary`,
          { method: 'POST', body: start ? JSON.stringify({ force: true }) : undefined,
            skipCache: true, timeout: 8000 },
        );
        if (run !== generation.current) return;
        if (res?.status !== 'pending') {
          const text = res?.resolution_summary?.trim();
          if (text && (res?.status === 'done' || res?.status === 'confirmed')) {
            setResolutionText(text);
            finish(false);
          } else if (res?.status === 'empty') {
            setResolutionNoSolution(true);
            finish(false);
          } else {
            finish(true);
          }
          return;
        }
      } catch {
        if (run !== generation.current) return;
        if (start) {
          finish(true);
          return;
        }
        // 暂时的网络错误只重试查询，不重新提交生成任务。
      }
      start = false;
      setResolutionPolling(true);
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  };

  const handleRetryResolution = handleGenerateResolution;

  const handleResolveCancel = async () => {
    invalidate();
    setResolutionPolling(false);
    setResolutionLoading(false);
    if (resolveConfirmedRef.current) {
      setShowResolutionPopup(false);
      resolveConfirmedRef.current = false;
      return;
    }
    setShowResolutionPopup(false);
    try {
      if (detail?.id) {
        await request<{ status: string }>(`/${detail.id}/resolution-summary`, {
          method: 'POST',
          body: JSON.stringify({ clear: true }),
          skipCache: true,
        });
      }
    } catch {
      // 清除失败不影响：下次点击仍会重新生成
    }
  };

  const handleConfirmResolve = async () => {
    if (!detail?.id) return;
    const finalText = resolutionText.trim();
    if (!finalText) {
      Toast({ message: '请填写解决方式', theme: 'warning' });
      return;
    }
    if (resolutionSubmitting) return;
    setResolutionSubmitting(true);
    try {
      await request(`/${detail.id}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status: 'resolved', resolution_summary: finalText }),
      });
      afterResolve?.();
      await refreshDetail();
      resolveConfirmedRef.current = true;
      setShowResolutionPopup(false);
      setResolutionText('');
      Toast({ message: '工单已处理完成', theme: 'success' });
    } catch (err) {
      // 422 阻塞校验失败
      if (err instanceof ApiError && err.statusCode === 422) {
        const body = (err.errorBody as { detail?: BlockedErrorDetail })?.detail;
        if (body?.code === 'blocked_by_related_tasks') {
          onBlocked?.(body);
          Toast({ message: `被 ${body.blocked.length} 个工单阻塞`, theme: 'error' });
          return;
        }
      }
      Toast({ message: `处理完成失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setResolutionSubmitting(false);
    }
  };

  return {
    showResolutionPopup,
    setShowResolutionPopup,
    resolutionText,
    setResolutionText,
    resolutionLoading,
    resolutionFailed,
    resolutionPolling,
    resolutionNoSolution,
    resolutionSubmitting,
    handleResolveClick,
    handleGenerateResolution,
    handleRetryResolution,
    handleResolveCancel,
    handleConfirmResolve,
  };
}
