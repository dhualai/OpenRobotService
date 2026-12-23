import type { TicketStep } from '@/api/ai';

/** 等待类特殊阶段（sequence < 0：等待外部条件 / 等待前置工单）不应作为新单默认阶段。 */
export function isWaitingTicketStep(step: TicketStep): boolean {
  return typeof step.sequence === 'number' && step.sequence < 0;
}

/**
 * 规整提单弹窗的处理阶段列表：
 * 1. 按阶段名称去重（测试库/历史数据可能存在同名重复行）；
 * 2. 正常业务阶段排前（按 sequence 升序），等待类特殊阶段排后；
 * 3. sequence/id 作为稳定排序键。
 */
export function normalizeTicketSteps(steps: TicketStep[] | null | undefined): TicketStep[] {
  const sorted = [...(steps || [])].sort((a, b) => {
    const aWaiting = isWaitingTicketStep(a) ? 1 : 0;
    const bWaiting = isWaitingTicketStep(b) ? 1 : 0;
    if (aWaiting !== bWaiting) return aWaiting - bWaiting;
    const aSeq = Number.isFinite(Number(a.sequence)) ? Number(a.sequence) : 0;
    const bSeq = Number.isFinite(Number(b.sequence)) ? Number(b.sequence) : 0;
    if (aSeq !== bSeq) return aSeq - bSeq;
    return Number(a.id) - Number(b.id);
  });
  const seen = new Set<string>();
  return sorted.filter((step) => {
    const name = String(step?.step_name ?? '').trim().toLowerCase();
    if (!name) return true;
    if (seen.has(name)) return false;
    seen.add(name);
    return true;
  });
}

/** 默认选中第一个正常业务阶段；没有任何正常阶段时才回退到首个可选阶段。 */
export function pickDefaultTicketStep(steps: TicketStep[] | null | undefined): TicketStep | null {
  const normalized = normalizeTicketSteps(steps);
  if (!normalized.length) return null;
  return normalized.find((step) => !isWaitingTicketStep(step)) || normalized[0];
}
