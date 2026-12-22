import { Button, Popup, Form, FormItem, Textarea } from 'tdesign-mobile-react';
import { DatePicker } from 'antd';
import dayjs from 'dayjs';
import { AlarmClock, Lightbulb } from 'lucide-react';
import { useMemo } from 'react';
import type { ComponentProps } from 'react';
import { useState } from 'react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { Toast } from 'tdesign-mobile-react';
import type { useStepNegotiation, StepNegotiationTicket } from '@/shared/hooks/useStepNegotiation';
import { getDeadlineRange, makeDisabledDate, makeDisabledTime, parseDeadlineString } from '@/shared/utils/deadline';
import { formatRawDateTime } from '@/shared/utils/url';
import RequirementInfoCard from '@/shared/components/RequirementInfoCard';
import RequirementStepProgress from '@/shared/components/RequirementStepProgress';
import UserSelect from '@/shared/components/UserSelect';

function TestMarkedButton({
  testId,
  ...props
}: ComponentProps<typeof Button> & { testId: string }) {
  return (
    <>
      <span data-testid={testId} hidden />
      <Button {...props} />
    </>
  );
}

/** 特殊 step（等待外部条件 sequence=-2 / 等待前置工单 sequence=-1）的条件输入块。
 *  协商弹窗与完成弹窗复用：label 自适应 step 类型；等待前置工单时额外显示已有前置工单卡片 + +添加 按钮。 */
function SpecialStepConditionBlock({
  step,
  reason,
  onReasonChange,
  predecessorIds,
  onAddPredecessor,
  testIdPrefix,
}: {
  step: { id: number; step_name: string; sequence: number } | null | undefined;
  reason: string;
  onReasonChange: (v: string) => void;
  predecessorIds?: number[];
  onAddPredecessor?: () => void;
  testIdPrefix?: string;
}) {
  if (!step || step.sequence >= 0) return null;
  const label = step.sequence === -2 ? '等待外部条件的理由' : '等待前置工单的理由';
  const placeholder = step.sequence === -2
    ? '请说明需要等待的外部条件是什么（例如：等待客户确认方案 / 等待第三方接口上线 / 等待安全审计通过）'
    : '请说明为什么需要等待前置工单（例如：当前工单依赖工单 #123 的修复结果）';
  return (
    <>
      <div style={{ marginBottom: 12 }}>
        <label style={{ display: 'block', fontSize: 13, color: 'var(--muted-foreground)', marginBottom: 4 }}>
          {label}<span style={{ color: 'var(--danger)' }}>*</span>
        </label>
        <Textarea
          data-testid={testIdPrefix ? `${testIdPrefix}-reason` : undefined}
          value={reason}
          onChange={(v) => onReasonChange(String(v))}
          placeholder={placeholder}
          autosize={{ minRows: 3, maxRows: 6 }}
          maxlength={500}
        />
      </div>
      {step.sequence === -1 && (
        <div style={{ marginBottom: 12, padding: 10, background: 'var(--muted)', borderRadius: 'var(--radius-sm)' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
            <span style={{ fontSize: 13, fontWeight: 600 }}>前置工单</span>
            <Button size="small" theme="primary" onClick={onAddPredecessor}>+ 添加</Button>
          </div>
          {(predecessorIds ?? []).length === 0 ? (
            <div style={{ fontSize: 12, color: 'var(--muted-foreground)' }}>尚无前置工单，点击上方 + 添加</div>
          ) : (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {(predecessorIds ?? []).map((pid) => (
                <span key={pid} style={{
                  padding: '2px 8px', background: 'var(--card)', borderRadius: 4,
                  fontSize: 12, color: 'var(--foreground)', border: '1px solid var(--border)',
                }}>#{pid}</span>
              ))}
            </div>
          )}
        </div>
      )}
    </>
  );
}

/** 工单阶段性处理卡所需的工单信息（阶段字段 + 展示/弹窗所需的基础字段） */
export interface StepCardTicket extends StepNegotiationTicket {
  status?: string;
  priority?: string;
  created_at?: string;
  comments?: Array<{ content?: string; created_at?: string }>;
  metadata_info?: Record<string, unknown>;
  predecessor_ids?: number[];
  /** 工单参与人（后端 TicketParticipantItem 精简字段） */
  participants?: Array<{ username: string; name?: string | null; avatar_resource_id?: number | null }>;
}

interface StepRoles {
  isAssignee: boolean;
  isReporter: boolean;
  /** 代他人提单：被代理人（**仅已确认跟进**时方可参与协商，归 creator 侧）。
   *  pending 期间由调用方传 false（决策 10：待确认期只读、不参与回合协商）。 */
  isPrincipal?: boolean;
}

type StepNegotiation = ReturnType<typeof useStepNegotiation>;

interface StepNegotiationCardProps {
  /** useStepNegotiation 的返回值（由页面顶层调用，与顶部操作按钮共享 stepTemplate/弹窗状态） */
  negotiation: StepNegotiation;
  detail: StepCardTicket | null;
  roles: StepRoles;
  /** 工单类型：需求单需在标题栏显示「需求进度」快捷按钮，打开后在弹窗展示进度条 + 需求信息 */
  ticketType?: string;
  /** 最末阶段结束 → 父组件结束工单（打开解决方式弹窗） */
  onResolve: () => void;
  /** 有异议升级上报 → 父组件打开升级上报弹窗 */
  onEscalate: (round: number, maxRound: number) => void;
  /** 重新指派 → 父组件打开重新指派弹窗 */
  onReassign: () => void;
  /** 暂停请求回应：确认暂停（→pending，无理由）或驳回（→in_progress，必须带理由） */
  onPauseResponse?: (nextStatus: 'pending' | 'in_progress', rejectReason?: string) => void;
  /** 无法解决请求回应：确认（→unsolvable，无理由）或驳回（→in_progress，必须带理由） */
  onUnsolvableResponse?: (nextStatus: 'unsolvable' | 'in_progress', rejectReason?: string) => void;
  /** 需求单/版本单专属：隐藏主卡片内容（header/body），只渲染内部弹窗（完成阶段/打回重开/协商节点时间等） */
  hideContent?: boolean;
  /** DRAFT/NEW + curr_step_id 为空时，卡片渲染引导态而非隐藏；点击启动按钮回调父组件打开启动工单弹窗 */
  onStartTicket?: () => void;
}

/**
 * 工单阶段性处理（协商节点）卡片：系统任务详情页与历史工单详情页复用。
 * 内部不调用 hook，由页面顶层调用 useStepNegotiation 后把返回值传入（与顶部「未解决打回」等按钮共享状态）。
 * 渲染：协商卡 + 协商节点时间 / 完成阶段 / 设置节点时间 3 个弹窗。
 * 结束工单 / 升级上报 / 重新指派通过回调委托父组件。
 */
export default function StepNegotiationCard({
  negotiation,
  detail,
  roles,
  ticketType,
  onResolve,
  onEscalate,
  onReassign,
  onPauseResponse,
  onUnsolvableResponse,
  hideContent,
  onStartTicket,
}: StepNegotiationCardProps) {
  const isRequirement = ticketType === 'requirement';
  const isRelease = ticketType === 'release';
  const [showRequirementPopup, setShowRequirementPopup] = useState(false);
  const {
    stepTemplate, responding, completing,
    showNegotiateStepPopup, setShowNegotiateStepPopup,
    negotiateStepId, setNegotiateStepId,
    negotiateEndTime, setNegotiateEndTime,
    negotiateReason, setNegotiateReason, submittingNegotiate,
    showCompleteStepPopup, setShowCompleteStepPopup,
    completeNextStepId, setCompleteNextStepId,
    completeNextEndTime, setCompleteNextEndTime,
    nextAssigneeId, setNextAssigneeId,
    submittingComplete,
    showSetStepTimePopup, setShowSetStepTimePopup,
    setStepTimeValue, setSetStepTimeValue, submittingSetStepTime,
    handleRespond, handleStepComplete, handleSetStepTime, handleNegotiateStep,
    openNegotiate, openCompleteStep,
    refreshDetail,
  } = negotiation;

  // 稳定 DatePicker 受控 value 引用（内联 parse 每次渲染生成新 dayjs 实例会触发 rc-picker 受控同步，重置面板暂存值）
  const negotiateEndTimeValue = useMemo(
    () => (negotiateEndTime ? parseDeadlineString(negotiateEndTime) : null),
    [negotiateEndTime],
  );
  const completeNextEndTimeValue = useMemo(
    () => (completeNextEndTime ? parseDeadlineString(completeNextEndTime) : null),
    [completeNextEndTime],
  );
  const setStepTimePickerValue = useMemo(
    () => (setStepTimeValue ? parseDeadlineString(setStepTimeValue) : null),
    [setStepTimeValue],
  );

  const { isAssignee, isReporter, isPrincipal = false } = roles;
  // 被代理人（已确认跟进）与代理人同侧（creator 侧，代表问题方）：
  // 谈判对象始终是「问题方 ↔ 处理人」，与后端 _actor_side 口径一致（决策 7）。
  const isCreatorSide = isReporter || isPrincipal;

  const status = (detail?.status || '').toLowerCase();
  // 终态标记（仅用于内部按钮/文案显示判断；整体卡片隐藏由下方引导态之后的 inactiveStatuses 处理）
  const isTerminal = ['resolved', 'closed', 'canceled', 'cancelled'].includes(status);
  // 暂停请求中：处理人已请求暂停、等待提单人确认——节点信息保留、回合协商冻结
  const isPauseRequested = status === 'pending_requested';
  // 无法解决确认中：处理人标记无法解决、等待提单人确认——同暂停，协商冻结
  const isUnsolvableRequested = status === 'unsolvable_requested';
  // 特殊 step（等待外部条件 sequence=-2 / 等待前置工单 sequence=-1）：与正常推进序无关
  const normalSteps = stepTemplate.filter((s) => s.sequence >= 0);
  const specialSteps = stepTemplate.filter((s) => s.sequence < 0);
  const total = normalSteps.length;
  const currIdx = normalSteps.findIndex((s) => s.id === detail?.curr_step_id);
  const stepName = detail?.curr_step_name || (currIdx >= 0 ? normalSteps[currIdx].step_name : '');
  // 当前 step 是否特殊 step（用于卡片正文展示条件理由）
  const currentStepRow = stepTemplate.find((s) => s.id === detail?.curr_step_id);
  const currIsSpecial = !!currentStepRow && currentStepRow.sequence < 0;
  // 暂停请求理由（metadata_info.pause_reason，仅 pending_requested 状态存在）
  const pauseReason = (detail?.metadata_info as Record<string, unknown> | undefined)?.pause_reason as string | undefined;
  // 无法解决理由（metadata_info.unsolvable_reason，仅 unsolvable_requested 状态存在）
  const unsolvableReason = (detail?.metadata_info as Record<string, unknown> | undefined)?.unsolvable_reason as string | undefined;
  // 上一次驳回理由（metadata_info.reject_reason，仅 IN_PROGRESS 状态存在，处理人侧可见）
  const rejectReason = (detail?.metadata_info as Record<string, unknown> | undefined)?.reject_reason as string | undefined;
  // 特殊 step 条件理由
  const waitingExternalReason = (detail?.metadata_info as Record<string, unknown> | undefined)?.waiting_external_reason as string | undefined;
  const waitingPredecessorReason = (detail?.metadata_info as Record<string, unknown> | undefined)?.waiting_predecessor_reason as string | undefined;

  // 驳回暂停理由弹窗（本地 state，仅组件内部使用）
  const [showRejectPopup, setShowRejectPopup] = useState(false);
  const [rejectReasonDraft, setRejectReasonDraft] = useState('');
  // 完成弹窗：特殊 step 条件理由草稿
  const [completeReasonDraft, setCompleteReasonDraft] = useState('');
  // 等待前置工单 +添加 弹窗
  const [showAddPredecessorPopup, setShowAddPredecessorPopup] = useState(false);
  const [predecessorIdInput, setPredecessorIdInput] = useState('');

  const openAddPredecessorPopup = () => {
    setPredecessorIdInput('');
    setShowAddPredecessorPopup(true);
  };

  const handleAddPredecessor = async () => {
    const raw = predecessorIdInput.trim().replace(/^#/, '');
    const targetId = Number(raw);
    if (!detail?.id || !targetId || Number.isNaN(targetId)) {
      Toast({ message: '请输入有效的工单 ID（如 #123）', theme: 'warning' });
      return;
    }
    if (targetId === Number(detail.id)) {
      Toast({ message: '不能把自己设为前置工单', theme: 'warning' });
      return;
    }
    try {
      const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
      await request(`/${detail.id}/relations`, {
        method: 'POST',
        body: JSON.stringify({ target_task_id: targetId, relation_type: 'predecessor' }),
      });
      Toast({ message: '前置工单已添加', theme: 'success' });
      setShowAddPredecessorPopup(false);
      await refreshDetail();
    } catch (err: any) {
      Toast({ message: err?.message || '添加失败', theme: 'error' });
    }
  };
  // 尚未开始阶段性处理（当前节点未初始化）→ 默认整卡隐藏；但若有 onStartTicket 回调且非 hideContent（普通工单 DRAFT/NEW），
  // 则渲染引导态：显示步骤全灰预览 + 启动工单按钮，让用户知道"该启动了"
  if (!stepName) {
    if (hideContent || !onStartTicket) return null;
    return (
      <div className="detail-card">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 10 }}>
          <h4 className="detail-card__h" style={{ marginBottom: 0 }}>工单阶段性处理</h4>
        </div>
        <p style={{ color: 'var(--muted-foreground)', fontSize: 13, margin: '0 0 12px' }}>
          工单尚未启动，启动后将自动初始化处理阶段，可在此进行时间节点协商。
        </p>
        {normalSteps.length > 0 && (
          <RequirementStepProgress
            steps={stepTemplate}
            currStepId={null}
            ticketType={ticketType}
          />
        )}
        <div style={{ marginTop: 12 }}>
          <Button size="small" theme="primary" onClick={onStartTicket}>启动工单</Button>
        </div>
      </div>
    );
  }

  // 非活跃生命周期终态（已有关联步骤但工单已完结）：整体隐藏「工单阶段性处理」卡片
  // 活跃态保留：new / in_progress / pending / pending_requested / unsolvable_requested / planning / testing / publishing
  const inactiveStatuses = new Set([
    'draft',                      // 草稿（一定没有 stepName，上方引导态分支已提前拦截；此处兜底）
    'resolved', 'closed', 'canceled', 'cancelled',
    'unsolvable',                 // 无法解决终态（虽可回到 in_progress，但默认视为结束）
    'archiving', 'archived',      // 知识沉淀中/已沉淀
    'published',                  // 版本单终态
  ]);
  if (inactiveStatuses.has(status)) return null;

  const endtimeText = detail?.curr_step_endtime ? formatRawDateTime(detail.curr_step_endtime) : '';
  // 最新协商理由：从系统评论中解析（negotiate-step 评论含"缘由："/旧文案"理由："）。
  const latestNegotiateReason = (() => {
    const list = detail?.comments ?? [];
    const sorted = [...list].sort(
      (a, b) => new Date(a.created_at ?? '').getTime() - new Date(b.created_at ?? '').getTime(),
    );
    for (let i = sorted.length - 1; i >= 0; i--) {
      const c = sorted[i]?.content || '';
      if (c.includes('完成阶段「') || c.includes('标记工单未解决') || c.includes('打回重开')) return '';
      const m = c.match(/[理缘]由：([\s\S]+)$/);
      if (m && (c.includes('预期「') || c.includes('协商节点') || c.includes('协商将节点'))) {
        return m[1]
          .replace(/（本轮协商回合[\s\S]*$/, '')
          .replace(/（首次响应[\s\S]*$/, '')
          .replace(/⚠️[\s\S]*$/, '')
          .trim();
      }
    }
    return '';
  })();
  const stepAgreed = !!detail?.curr_step_agreed;
  // 暂停请求中 / 无法解决确认中 均冻结协商/响应操作
  const canRespond = !isPauseRequested && !isUnsolvableRequested && !!detail?.curr_step_id && (status === 'new' || (status === 'in_progress' && !stepAgreed));
  const canNegotiate = !isPauseRequested && !isUnsolvableRequested && !!detail?.curr_step_id;
  const currSeq = currIdx >= 0 ? normalSteps[currIdx].sequence : null;
  // hasNext：当前在正常 step 且有后续正常 step → true
  // 当前在特殊 step 或 currIdx=-1（当前是特殊 step） → 也认为有"继续推进"的选项（特殊 step 之后可以回到正常 step）
  const hasNext = currSeq === null
    ? (specialSteps.length > 0 || normalSteps.length > 0)
    : normalSteps.some((s) => s.sequence > currSeq);
  // 回合展示
  const round = detail?.step_negotiation_round ?? 0;
  const maxRound = detail?.step_neg_max_rounds ?? 3;
  const isEscalated = (detail?.escalate_count ?? 0) > 0;
  const escalateCount = detail?.escalate_count ?? 0;
  const reachedMax = !isEscalated && round >= maxRound;
  const lastStepBy = detail?.step_last_updated_by;
  const canOperate = isAssignee || isCreatorSide;
  const myTurn = (!lastStepBy && isAssignee)
    || (lastStepBy === 'assigned' && isCreatorSide)
    || (lastStepBy === 'creator' && isAssignee);
  let pillBg = 'var(--muted)';
  let pillColor = 'var(--muted-foreground)';
  if (round >= maxRound) { pillBg = 'var(--rose-soft)'; pillColor = 'var(--danger)'; }
  else if (round === maxRound - 1) { pillBg = 'var(--apricot-soft)'; pillColor = 'var(--apricot)'; }
  else if (myTurn) { pillBg = 'var(--blue-soft)'; pillColor = 'var(--blue-2)'; }
  const respondBtnDisabled = !canRespond || reachedMax;
  const negotiateDisabled = !canNegotiate || reachedMax;
  const completeDisabled = !hasNext;

  return (
    <>
      {!hideContent && (
      <div className="detail-card">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h4 className="detail-card__h" style={{ marginBottom: 0 }}>工单阶段性处理</h4>
            {/* 需求单：标题栏插入「需求进度」快捷按钮，点击弹窗展示进度条 + 需求信息 */}
            {isRequirement && (
              <button
                type="button"
                onClick={() => setShowRequirementPopup(true)}
                title="查看需求进度和需求信息"
                style={{
                  fontSize: 11.5, padding: '3px 10px', borderRadius: 999,
                  background: 'var(--purple-soft)', color: 'var(--purple-2)',
                  fontWeight: 600, border: 'none', cursor: 'pointer',
                  display: 'inline-flex', alignItems: 'center', gap: 4,
                  whiteSpace: 'nowrap', transition: 'background 0.15s',
                }}
                onMouseEnter={(e) => { (e.currentTarget as HTMLButtonElement).style.background = 'var(--purple-5)'; }}
                onMouseLeave={(e) => { (e.currentTarget as HTMLButtonElement).style.background = 'var(--purple-soft)'; }}
              >
                <Lightbulb size={12} strokeWidth={2.2} />
                需求进度
              </button>
            )}
            {myTurn && !reachedMax && !stepAgreed && !isTerminal && !isPauseRequested && !isUnsolvableRequested && (
              <span style={{ fontSize: 12, color: 'var(--blue-2)', fontWeight: 500 }}>
                ● 轮到你确认/答复
              </span>
            )}
            {isPauseRequested && (
              <span style={{ fontSize: 12, color: 'var(--apricot)', fontWeight: 500 }}>
                ● 处理人已请求暂停工单，等待提单人确认
              </span>
            )}
            {isUnsolvableRequested && (
              <span style={{ fontSize: 12, color: 'var(--danger)', fontWeight: 500 }}>
                ● 处理人标记无法解决，等待提单人确认
              </span>
            )}
            {reachedMax && !stepAgreed && (
              <span style={{ fontSize: 12, color: 'var(--danger)', fontWeight: 500 }}>
                {myTurn
                  ? '● 已达最大回合。'
                  : '● 已达最大回合，待你确认/升级'}
              </span>
            )}
            {isEscalated && (
              <span style={{ fontSize: 12, color: 'var(--apricot)', fontWeight: 500 }}>
                ● 已升级上报（第{escalateCount}次），协商不受回合限制
              </span>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span
              title={isEscalated ? `已升级上报（第${escalateCount}次），协商不受回合限制` : "协商回合：接单人↔提单人来回应答计数"}
              style={{
                display: 'inline-block', padding: '3px 10px', borderRadius: 999,
                background: isEscalated ? 'var(--apricot-soft)' : pillBg, color: isEscalated ? 'var(--apricot)' : pillColor, fontSize: 12, fontWeight: 500, lineHeight: 1.4,
              }}
            >
              {isEscalated ? `已升级×${escalateCount} · 不受回合限制` : `交涉回合 ${round} / ${maxRound}`}
            </span>
          </div>
        </div>
        <div style={{ marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 6 }}>
            <span data-testid="task-current-step" className="detail-step-current">
              <span className="detail-step-current__label">当前阶段</span>
              <span className="detail-step-current__name">「{stepName}」</span>
            </span>
            {total > 0 && (
              <span style={{
                fontSize: 11, color: 'var(--muted-foreground)',
                padding: '1px 8px', borderRadius: 999, background: 'var(--muted)',
              }}>
                第 {currIdx >= 0 ? currIdx + 1 : '-'} / {total} 步
              </span>
            )}
            <span style={{
              fontSize: 11, fontWeight: 500, padding: '1px 8px', borderRadius: 999,
              background: stepAgreed ? 'var(--sky-soft)' : 'var(--apricot-soft)',
              color: stepAgreed ? 'var(--sky)' : 'var(--apricot)',
            }}>
              {stepAgreed ? '已达成一致' : (myTurn ? '待你确认' : '待对方确认')}
            </span>
          </div>
          {endtimeText && (
            <div style={{ fontSize: 12, color: 'var(--muted-foreground)', lineHeight: 1.6, display: 'flex', alignItems: 'center', gap: 4 }}>
              <AlarmClock size={13} strokeWidth={2} />
              {stepAgreed ? (
                <span>预计解决时间 <span style={{ color: 'var(--foreground)', fontWeight: 500 }}>{endtimeText}</span></span>
              ) : (
                (() => {
                  const proposerIsMe =
                    (lastStepBy === 'assigned' && isAssignee) ||
                    (lastStepBy === 'creator' && isCreatorSide);
                  return (
                    <span>
                      {proposerIsMe ? '你期望在' : '对方期望在'}{' '}
                      <span style={{ color: 'var(--foreground)', fontWeight: 500 }}>{endtimeText}</span>{' '}
                      前完成本阶段
                    </span>
                  );
                })()
              )}
            </div>
          )}
        </div>
        {latestNegotiateReason && !stepAgreed && (() => {
          const proposerIsMe =
            (lastStepBy === 'assigned' && isAssignee) ||
            (lastStepBy === 'creator' && isCreatorSide);
          return (
            <div style={{
              fontSize: 12, color: 'var(--foreground)', marginBottom: 12, lineHeight: 1.7,
              padding: '8px 12px', background: 'var(--muted)',
              borderRadius: 'var(--radius-sm)', borderLeft: '3px solid var(--border)',
            }}>
              <div style={{ color: 'var(--muted-foreground)', marginBottom: 2 }}>
                {proposerIsMe ? '你的提议理由' : '对方提议理由'}
              </div>
              “{latestNegotiateReason}”
            </div>
          );
        })()}
        {!isTerminal && !isPauseRequested ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {canOperate ? (
              <>
                {/* 处理人：无论 stepAgreed 与否、回合在谁，都可直接完成当前阶段（创建人未确认节点时间也不阻止推进） */}
                {isAssignee && (
                  hasNext ? (
                    <TestMarkedButton
                      testId="task-complete-step"

                      size="small"
                      theme="primary"
                      block
                      loading={completing}
                      disabled={completeDisabled}
                      onClick={openCompleteStep}
                    >
                      当前阶段完成
                    </TestMarkedButton>
                  ) : (
                    <TestMarkedButton
                      testId="task-resolve"

                      size="small"
                      theme="primary"
                      block
                      onClick={onResolve}
                    >
                      最末阶段结束，处理完成
                    </TestMarkedButton>
                  )
                )}
                {/* 已达成一致：双方均可随时重新协商节点时间；
                     未达成一致：处理人侧·对方待确认时仍可修改之前设置的节点时间 */}
                {canNegotiate && !reachedMax && (
                  (stepAgreed && canOperate)
                  || (!stepAgreed && isAssignee && !myTurn)
                ) && (
                  <Button

                    size="small"
                    theme="default"
                    block
                    disabled={negotiateDisabled}
                    onClick={openNegotiate}
                  >
                    重新协商节点时间
                  </Button>
                )}
                {/* 协商/响应按钮：仅回合到我方、且未达成一致时显示 */}
                {!reachedMax && !stepAgreed && myTurn && (
                  <>
                    {isAssignee && (
                      <Button

                        size="small"
                        theme="default"
                        block
                        onClick={onReassign}
                      >
                        重新指派
                      </Button>
                    )}
                    {isAssignee && isEscalated && (
                      <Button

                        size="small"
                        theme="primary"
                        block
                        onClick={() => { setSetStepTimeValue(null); setShowSetStepTimePopup(true); }}
                      >
                        设置节点时间
                      </Button>
                    )}
                    <Button

                      size="small"
                      theme="default"
                      block
                      disabled={negotiateDisabled}
                      onClick={openNegotiate}
                    >
                      协商节点时间
                    </Button>
                    <TestMarkedButton
                      testId="task-accept"

                      size="small"
                      theme="primary"
                      block
                      loading={responding}
                      disabled={respondBtnDisabled}
                      onClick={handleRespond}
                    >
                      确认同意
                    </TestMarkedButton>
                  </>
                )}
                {reachedMax && !stepAgreed && myTurn && (
                  <>
                    <TestMarkedButton
                      testId="task-accept"

                      size="small"
                      theme="primary"
                      block
                      loading={responding}
                      disabled={!canRespond}
                      onClick={handleRespond}
                    >
                      确认同意
                    </TestMarkedButton>
                    <Button block size="small" theme="danger" onClick={() => onEscalate(round, maxRound)}>
                      有异议，升级上报
                    </Button>
                  </>
                )}
              </>
            ) : (
              <span style={{ fontSize: 12, color: 'var(--muted-foreground)' }}>
                仅工单创建人和处理人可执行操作
              </span>
            )}
          </div>
        ) : isPauseRequested ? (
          // 暂停请求中：阶段协商/推进操作已冻结，回应按钮放在卡内
          <div style={{
            padding: '10px 14px', background: 'var(--apricot-soft)',
            borderRadius: 'var(--radius-sm)', borderLeft: '3px solid var(--apricot)',
            fontSize: 13, color: 'var(--foreground)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: pauseReason ? 8 : 0 }}>
              <span style={{ fontSize: 18 }}>⏸</span>
              <span>
                {isAssignee
                  ? '暂停请求已发送，等待提单人确认后将进入"已挂起"状态。'
                  : '处理人已请求暂停此工单，请查看理由后决定是否同意。'}
              </span>
            </div>
            {pauseReason && (
              <div style={{
                padding: '8px 12px', background: 'var(--background)',
                borderRadius: 'var(--radius-sm)', fontSize: 13, lineHeight: 1.6,
                color: 'var(--foreground)', whiteSpace: 'pre-wrap', wordBreak: 'break-word',
              }}>
                <span style={{ color: 'var(--muted-foreground)', fontSize: 12 }}>暂停理由：</span>
                {pauseReason}
              </div>
            )}
            {isCreatorSide && onPauseResponse && (
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 12 }}>
                <Button size="small" theme="default" onClick={() => { setRejectReasonDraft(''); setShowRejectPopup(true); }}>驳回暂停</Button>
                <Button size="small" theme="primary" onClick={() => onPauseResponse('pending')}>确认暂停</Button>
              </div>
            )}
          </div>
        ) : isUnsolvableRequested ? (
          // 无法解决确认中：协商冻结，提单人侧显示确认/驳回按钮
          <div style={{
            padding: '10px 14px', background: 'var(--rose-soft)',
            borderRadius: 'var(--radius-sm)', borderLeft: '3px solid var(--danger)',
            fontSize: 13, color: 'var(--foreground)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: unsolvableReason ? 8 : 0 }}>
              <span style={{ fontSize: 18 }}>✕</span>
              <span>
                {isAssignee
                  ? '无法解决请求已发送，等待提单人确认后工单进入"无法解决"终态。'
                  : '处理人标记无法解决此工单，请查看理由后决定是否确认。'}
              </span>
            </div>
            {unsolvableReason && (
              <div style={{
                padding: '8px 12px', background: 'var(--background)',
                borderRadius: 'var(--radius-sm)', fontSize: 13, lineHeight: 1.6,
                color: 'var(--foreground)', whiteSpace: 'pre-wrap', wordBreak: 'break-word',
              }}>
                <span style={{ color: 'var(--muted-foreground)', fontSize: 12 }}>无法解决理由：</span>
                {unsolvableReason}
              </div>
            )}
            {isCreatorSide && onUnsolvableResponse && (
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 12 }}>
                <Button size="small" theme="default" onClick={() => { setRejectReasonDraft(''); setShowRejectPopup(true); }}>驳回</Button>
                <Button size="small" theme="primary" onClick={() => onUnsolvableResponse('unsolvable')}>确认无法解决</Button>
              </div>
            )}
          </div>
        ) : currIsSpecial ? (
          // 当前处于特殊 step：展示条件理由
          <div style={{
            padding: '10px 14px', background: 'var(--muted)',
            borderRadius: 'var(--radius-sm)', borderLeft: '3px solid var(--blue-2)',
            fontSize: 13, color: 'var(--foreground)', marginBottom: 10,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
              <span style={{ fontSize: 16 }}>{currentStepRow?.sequence === -2 ? '⏳' : '🔗'}</span>
              <span style={{ fontWeight: 600 }}>{currentStepRow?.step_name || '等待条件'}</span>
            </div>
            {waitingExternalReason && (
              <div style={{ padding: '6px 10px', background: 'var(--background)', borderRadius: 'var(--radius-sm)', fontSize: 13, lineHeight: 1.6, color: 'var(--foreground)', whiteSpace: 'pre-wrap' }}>
                <span style={{ color: 'var(--muted-foreground)', fontSize: 12 }}>等待理由：</span>{waitingExternalReason}
              </div>
            )}
            {waitingPredecessorReason && (
              <div style={{ padding: '6px 10px', background: 'var(--background)', borderRadius: 'var(--radius-sm)', fontSize: 13, lineHeight: 1.6, color: 'var(--foreground)', whiteSpace: 'pre-wrap' }}>
                <span style={{ color: 'var(--muted-foreground)', fontSize: 12 }}>等待理由：</span>{waitingPredecessorReason}
              </div>
            )}
          </div>
        ) : rejectReason && isAssignee && status === 'in_progress' ? (
          // 刚被驳回暂停（IN_PROGRESS 状态保留 reject_reason），提示处理人上次为什么被驳回
          <div style={{
            padding: '8px 14px', background: 'var(--apricot-soft)',
            borderRadius: 'var(--radius-sm)', borderLeft: '3px solid var(--apricot)',
            fontSize: 13, color: 'var(--foreground)', marginBottom: 10,
          }}>
            <span style={{ color: 'var(--muted-foreground)', fontSize: 12 }}>上次驳回理由：</span>
            <span style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{rejectReason}</span>
          </div>
        ) : null}
      </div>
      )}

      {/* 协商节点时间弹窗 */}
      <Popup
        visible={showNegotiateStepPopup}
        onClose={() => { if (!submittingNegotiate) setShowNegotiateStepPopup(false); }}
        placement="bottom"
        showOverlay
        destroyOnClose
      >
        <div className="ticket-edit">
          <h4 className="ticket-edit__title">协商节点时间</h4>
          <p style={{ color: 'var(--muted-foreground)', fontSize: '13px', marginBottom: '12px', lineHeight: 1.6 }}>
            可将节点调整为当前或之后的任一节点，并设置节点结束时间（SLA），协商理由必填。
          </p>
          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 13, color: 'var(--muted-foreground)', marginBottom: 4 }}>
              协商节点<span style={{ color: 'var(--danger)' }}>*</span>
            </label>
            <select
              value={negotiateStepId ?? ''}
              onChange={(e) => setNegotiateStepId(e.target.value ? Number(e.target.value) : null)}
              style={{
                width: '100%', padding: '8px 10px', fontSize: 14,
                border: '1px solid var(--border)', borderRadius: 'var(--radius-sm)',
                background: 'var(--card)', color: 'var(--foreground)',
              }}
            >
              {(() => {
                const isPhaseRound0 = !(detail?.step_phase_round) || detail.step_phase_round === 0;
                const curSeqForNegotiate = normalSteps.find((s) => s.id === detail?.curr_step_id)?.sequence ?? -1;
                // 正常 step：当前及之后（或 round0 全可选）
                const normalSelectable = (normalSteps.length > 0 ? normalSteps : [])
                  .filter((s) => isPhaseRound0 || s.sequence >= curSeqForNegotiate)
                  .sort((a, b) => a.sequence - b.sequence);
                // 特殊 step（等待外部条件 / 等待前置工单）始终可选，追加在后面
                const selectable = [...normalSelectable, ...specialSteps];
                const fallback = detail?.curr_step_id
                  ? [{ id: detail.curr_step_id, step_name: detail.curr_step_name || '当前节点', sequence: 0 }]
                  : [];
                return (selectable.length > 0 ? selectable : fallback);
              })().map((s) => {
                const isSpecial = s.sequence < 0;
                return (
                  <option key={s.id} value={s.id}>{isSpecial ? `★ ${s.step_name}` : `第${s.sequence}步 · ${s.step_name}`}</option>
                );
              })}
            </select>
          </div>
          {(() => {
            const range = getDeadlineRange(detail?.priority, detail?.created_at);
            return (
              <DatePicker
                style={{ width: '100%', marginBottom: 12 }}
                placeholder="点击选择节点结束时间"
                format="YYYY-MM-DD HH:mm"
                showTime={{ defaultValue: dayjs().hour(18).minute(0), format: 'HH:mm', showNow: false }}
                showNow={false}
                placement="topLeft"
                getPopupContainer={() => document.body}
                value={negotiateEndTimeValue}
                disabledDate={range ? makeDisabledDate(range.min) : undefined}
                disabledTime={range ? makeDisabledTime(range.min) : undefined}
                onChange={(d: dayjs.Dayjs | null) =>
                  setNegotiateEndTime(d ? d.second(0).millisecond(0).toISOString() : null)
                }
                allowClear
                styles={{ popup: { root: { zIndex: 13000 } } }}
              />
            );
          })()}
          {(() => {
            const selectedNegotiateStep = stepTemplate.find((s) => s.id === negotiateStepId);
            const isNegotiateSpecial = !!selectedNegotiateStep && selectedNegotiateStep.sequence < 0;
            if (isNegotiateSpecial) {
              return (
                <SpecialStepConditionBlock
                  step={selectedNegotiateStep}
                  reason={negotiateReason}
                  onReasonChange={setNegotiateReason}
                  predecessorIds={detail?.predecessor_ids}
                  onAddPredecessor={openAddPredecessorPopup}
                  testIdPrefix="negotiate-step"
                />
              );
            }
            return (
              <Form initialData={{}}>
                <FormItem label="协商理由" name="negotiateReason" labelAlign="top" requiredMark>
                  <Textarea
                    value={negotiateReason}
                    onChange={(v) => setNegotiateReason(String(v))}
                    placeholder="请输入协商理由（必填）"
                    autosize={{ minRows: 3, maxRows: 6 }}
                    maxlength={500}
                  />
                </FormItem>
              </Form>
            );
          })()}
          <div className="ticket-edit__btns">
            <Button theme="default" disabled={submittingNegotiate} onClick={() => setShowNegotiateStepPopup(false)}>取消</Button>
            <Button theme="primary" loading={submittingNegotiate} onClick={handleNegotiateStep} disabled={!negotiateEndTime || !negotiateStepId || !negotiateReason.trim()}>保存</Button>
          </div>
        </div>
      </Popup>

      {/* 当前阶段完成弹窗：选择下一阶段 + 节点结束时间 */}
      {(() => {
        const currIdxLocal = normalSteps.findIndex((s) => s.id === detail?.curr_step_id);
        const currSeqLocal = currIdxLocal >= 0 ? normalSteps[currIdxLocal].sequence : null;
        // 需求单/版本单/基线缺陷：允许跳到任意步骤（可回退）；其他工单严格限制只能选后续 step
        const allowAnyStep = ticketType === 'requirement' || ticketType === 'release' || ticketType === 'fix';
        const normalNextOptions = (normalSteps.length > 0 ? normalSteps : [])
          .filter((s) => allowAnyStep || currSeqLocal === null || s.sequence > currSeqLocal)
          .sort((a, b) => a.sequence - b.sequence);
        const nextStepOptions = [...normalNextOptions, ...specialSteps];
        const range = getDeadlineRange(detail?.priority, detail?.created_at);
        const selectedStep = stepTemplate.find((s) => s.id === completeNextStepId);
        const isCompleteSpecial = !!selectedStep && selectedStep.sequence < 0;
        return (
          <Popup
            visible={showCompleteStepPopup}
            onClose={() => {
              if (!submittingComplete) {
                setShowCompleteStepPopup(false);
                setCompleteReasonDraft('');
              }
            }}
            placement="bottom"
            showOverlay
            destroyOnClose
          >
            <div className="ticket-edit">
              <h4 className="ticket-edit__title">请选择下一阶段</h4>
              <p style={{ color: 'var(--muted-foreground)', fontSize: '13px', marginBottom: '12px', lineHeight: 1.6 }}>
                完成当前阶段后，工单将进入"未一致"状态，回合交给创建人确认。
              </p>
              <div style={{ marginBottom: 12 }}>
                <label style={{ display: 'block', fontSize: 13, color: 'var(--muted-foreground)', marginBottom: 4 }}>
                  下一阶段<span style={{ color: 'var(--danger)' }}>*</span>
                </label>
                <select
                  data-testid="task-step-next"
                  value={completeNextStepId ?? ''}
                  onChange={(e) => setCompleteNextStepId(e.target.value ? Number(e.target.value) : null)}
                  style={{
                    width: '100%', padding: '8px 10px', fontSize: 14,
                    border: '1px solid var(--border)', borderRadius: 'var(--radius-sm)',
                    background: 'var(--card)', color: 'var(--foreground)',
                  }}
                >
                  {nextStepOptions.length === 0 && (
                    <option value="" disabled>无可选下一阶段</option>
                  )}
                  {nextStepOptions.map((s) => {
                    const isSpecial = s.sequence < 0;
                    return (
                      <option key={s.id} value={s.id}>{isSpecial ? `★ ${s.step_name}` : `第${s.sequence}步 · ${s.step_name}`}</option>
                    );
                  })}
                </select>
              </div>
              <DatePicker
                data-testid="task-step-endtime"
                style={{ width: '100%', marginBottom: 12 }}
                placeholder="点击选择下一阶段结束时间"
                format="YYYY-MM-DD HH:mm"
                showTime={{ defaultValue: dayjs().hour(18).minute(0), format: 'HH:mm', showNow: false }}
                showNow={false}
                placement="topLeft"
                getPopupContainer={() => document.body}
                value={completeNextEndTimeValue}
                disabledDate={range ? makeDisabledDate(range.min) : undefined}
                disabledTime={range ? makeDisabledTime(range.min) : undefined}
                onChange={(d: dayjs.Dayjs | null) =>
                  setCompleteNextEndTime(d ? d.second(0).millisecond(0).toISOString() : null)
                }
                allowClear
                styles={{ popup: { root: { zIndex: 13000 } } }}
              />
              {/* 版本单/需求单/FIX：正常 step 推进时必须指派下一阶段处理人 */}
              {(isRelease || isRequirement || ticketType === 'fix') && !isCompleteSpecial && (
                <div style={{ marginBottom: 12 }}>
                  <label style={{ display: 'block', fontSize: 13, color: 'var(--muted-foreground)', marginBottom: 4 }}>
                    下一阶段处理人<span style={{ color: 'var(--danger)' }}>*</span>
                  </label>
                  <UserSelect
                    value={nextAssigneeId}
                    onChange={(u) => {
                      if (!u) { setNextAssigneeId(null); return; }
                      setNextAssigneeId(String(u.id ?? ''));
                    }}
                    placeholder="请选择下一阶段的处理人"
                    title="选择下一阶段处理人"
                    participantUsernames={detail?.participants?.map((p) => p.username)}
                  />
                </div>
              )}
              {/* 特殊 step 的条件输入区域 */}
              <SpecialStepConditionBlock
                step={isCompleteSpecial ? selectedStep : null}
                reason={completeReasonDraft}
                onReasonChange={setCompleteReasonDraft}
                predecessorIds={detail?.predecessor_ids}
                onAddPredecessor={openAddPredecessorPopup}
                testIdPrefix="task-step-complete"
              />
              <div className="ticket-edit__btns">
                <Button theme="default" disabled={submittingComplete} onClick={() => setShowCompleteStepPopup(false)}>取消</Button>
                <TestMarkedButton
                  testId="task-step-submit"
                  theme="primary"
                  loading={submittingComplete}
                  onClick={() => handleStepComplete(completeReasonDraft, nextAssigneeId)}
                  disabled={
                    !completeNextStepId
                    || !completeNextEndTime
                    || (isCompleteSpecial && !completeReasonDraft.trim())
                    || ((isRelease || isRequirement || ticketType === 'fix') && !isCompleteSpecial && !nextAssigneeId)
                  }
                >
                  确认
                </TestMarkedButton>
              </div>
            </div>
          </Popup>
        );
      })()}

      {/* 设置节点时间弹窗（已升级工单，处理人一锤定音） */}
      {(() => {
        const range = getDeadlineRange(detail?.priority, detail?.created_at);
        return (
          <Popup
            visible={showSetStepTimePopup}
            onClose={() => { if (!submittingSetStepTime) setShowSetStepTimePopup(false); }}
            placement="bottom"
            showOverlay
            destroyOnClose
          >
            <div className="ticket-edit">
              <h4 className="ticket-edit__title">设置节点时间</h4>
              <p style={{ color: 'var(--muted-foreground)', fontSize: '13px', marginBottom: '12px', lineHeight: 1.6 }}>
                升级上报后的工单，处理人可直接设置节点时间，无需协商（一锤定音）。
              </p>
              <DatePicker
                style={{ width: '100%', marginBottom: 12 }}
                placeholder="点击选择节点结束时间"
                format="YYYY-MM-DD HH:mm"
                showTime={{ defaultValue: dayjs().hour(18).minute(0), format: 'HH:mm', showNow: false }}
                showNow={false}
                placement="topLeft"
                getPopupContainer={() => document.body}
                value={setStepTimePickerValue}
                disabledDate={range ? makeDisabledDate(range.min) : undefined}
                disabledTime={range ? makeDisabledTime(range.min) : undefined}
                onChange={(d: dayjs.Dayjs | null) =>
                  setSetStepTimeValue(d ? d.second(0).millisecond(0).toISOString() : null)
                }
                allowClear
                styles={{ popup: { root: { zIndex: 13000 } } }}
              />
              <div className="ticket-edit__btns">
                <Button theme="default" disabled={submittingSetStepTime} onClick={() => setShowSetStepTimePopup(false)}>取消</Button>
                <Button theme="primary" loading={submittingSetStepTime} onClick={handleSetStepTime} disabled={!setStepTimeValue}>确认</Button>
              </div>
            </div>
          </Popup>
        );
      })()}

      {/* 驳回请求理由弹窗（暂停 / 无法解决 共用，文案与回调随当前状态切换） */}
      <Popup
        visible={showRejectPopup}
        onClose={() => { setShowRejectPopup(false); setRejectReasonDraft(''); }}
        placement="bottom"
        showOverlay
        destroyOnClose
      >
        <div className="ticket-edit">
          <h4 className="ticket-edit__title">{isUnsolvableRequested ? '驳回无法解决请求' : '驳回暂停请求'}</h4>
          <p style={{ color: 'var(--muted-foreground)', fontSize: '13px', marginBottom: '12px', lineHeight: 1.6 }}>
            请说明驳回理由，处理人将看到。
          </p>
          <Form initialData={{}}>
            <FormItem label="驳回理由" name="rejectReason" labelAlign="top" requiredMark>
              <Textarea
                value={rejectReasonDraft}
                onChange={(v) => setRejectReasonDraft(String(v))}
                placeholder={isUnsolvableRequested ? '请说明为什么不同意标记无法解决' : '请说明为什么不同意暂停'}
                autosize={{ minRows: 3, maxRows: 6 }}
                maxlength={500}
              />
            </FormItem>
          </Form>
          <div className="ticket-edit__btns">
            <Button theme="default" onClick={() => { setShowRejectPopup(false); setRejectReasonDraft(''); }}>取消</Button>
            <Button
              theme="primary"
              disabled={!rejectReasonDraft.trim()}
              onClick={() => {
                if (isUnsolvableRequested) {
                  onUnsolvableResponse?.('in_progress', rejectReasonDraft.trim());
                } else {
                  onPauseResponse?.('in_progress', rejectReasonDraft.trim());
                }
                setShowRejectPopup(false);
                setRejectReasonDraft('');
              }}
            >
              确认驳回
            </Button>
          </div>
        </div>
      </Popup>

      {/* 等待前置工单 → +添加 弹窗：输入已有工单 ID 建立 predecessor 关系 */}
      <Popup
        visible={showAddPredecessorPopup}
        onClose={() => { setShowAddPredecessorPopup(false); setPredecessorIdInput(''); }}
        placement="bottom"
        showOverlay
        destroyOnClose
      >
        <div className="ticket-edit">
          <h4 className="ticket-edit__title">添加前置工单</h4>
          <p style={{ color: 'var(--muted-foreground)', fontSize: '13px', marginBottom: '12px', lineHeight: 1.6 }}>
            前置工单完成前，当前工单会被阻塞。已有的前置工单会自动显示在下方。
          </p>
          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 13, color: 'var(--muted-foreground)', marginBottom: 4 }}>
              前置工单 ID<span style={{ color: 'var(--danger)' }}>*</span>
            </label>
            <input
              type="text"
              value={predecessorIdInput}
              onChange={(e) => setPredecessorIdInput(e.target.value)}
              placeholder="输入工单 ID，如 123 或 #123"
              style={{
                width: '100%', padding: '8px 10px', fontSize: 14,
                border: '1px solid var(--border)', borderRadius: 'var(--radius-sm)',
                background: 'var(--card)', color: 'var(--foreground)',
              }}
              onKeyDown={(e) => { if (e.key === 'Enter') handleAddPredecessor(); }}
            />
          </div>
          <div className="ticket-edit__btns">
            <Button theme="default" onClick={() => { setShowAddPredecessorPopup(false); setPredecessorIdInput(''); }}>取消</Button>
            <Button theme="primary" disabled={!predecessorIdInput.trim()} onClick={handleAddPredecessor}>确认添加</Button>
          </div>
        </div>
      </Popup>

      {/* 需求单专属：需求进度弹窗 — 横向进度条 + 需求信息 */}
      {isRequirement && (
        <Popup
          visible={showRequirementPopup}
          onClose={() => setShowRequirementPopup(false)}
          placement="bottom"
          showOverlay
          destroyOnClose
        >
          <div className="ticket-edit">
            <h4 className="ticket-edit__title" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <Lightbulb size={15} strokeWidth={2} style={{ color: 'var(--purple-2)' }} />
              需求进度
            </h4>
            <RequirementInfoCard metadata_info={detail?.metadata_info} />
            <RequirementStepProgress
              steps={normalSteps}
              currStepId={detail?.curr_step_id}
            />
            <div className="ticket-edit__btns">
              <Button theme="default" onClick={() => setShowRequirementPopup(false)}>关闭</Button>
            </div>
          </div>
        </Popup>
      )}
    </>
  );
}
