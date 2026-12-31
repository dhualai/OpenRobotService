// 「待我处理」（relevance='mine'）代他人提单分支的口径回归（ORS-1022）：
// 被代理人与提单人同口径——不再因「关系存在 + 在办」常驻，只在其真实回合出现：
//  · pending：待我确认跟进；
//  · acknowledged：在办看回合协商、已解决看确认关闭；
//  · declined：一律不进待办。
// 目的：消除「没轮到我却挂在待我处理、点开无可操作按钮」。
import { describe, it, expect } from 'vitest';

import { buildRelevanceFilters, buildStatusFilterConditions, DEFAULT_TASK_STATUS_VALUES } from '../ticketFilters';
import type { TicketFilterCondition } from '../ticketFilters';

type Cond = TicketFilterCondition;

/** 递归展平 or/and 树，便于在分支内部任意层级查找条件。 */
const flatten = (conds: Cond[]): Cond[] =>
  conds.flatMap((c) => [c, ...flatten(c.and ?? []), ...flatten(c.or ?? [])]);

/** 分支内（含嵌套 or/and）是否存在指定 field（可同时校验 value）。 */
const hasCond = (conds: Cond[], field: string, value?: unknown): boolean =>
  flatten(conds).some((c) => c.field === field && (value === undefined || c.value === value));

/** 取顶层 [{ or: [...] }] 里的各个分支。 */
const branchesOf = (conds: Cond[]): Cond[] => conds.flatMap((c) => c.or ?? []);

const WORKING_STATUSES = ['new', 'in_progress', 'pending'];

describe('buildRelevanceFilters', () => {
  it('待办各分组复用全部待办的条件，不遗漏代提、协商和评审', () => {
    const mine = (sub?: string) => branchesOf(buildRelevanceFilters('mine', 'u1', [], sub));
    const work = mine('work');
    const confirm = mine('confirm');
    const review = mine('review');
    const draft = mine('draft');
    expect(work).toHaveLength(1);
    expect(hasCond(work, 'assigneeAction', true)).toBe(true);
    expect(hasCond(confirm, 'status', 'resolved')).toBe(true);
    expect(hasCond(confirm, 'proxyRelationStatus', 'pending')).toBe(true);
    expect(hasCond(confirm, 'stepUpdatedBy', 'assigned')).toBe(true);
    expect(review).toEqual([{ field: 'reviewParticipantBy', op: 'eq', value: true }]);
    expect(draft).toHaveLength(1);
    expect(hasCond(draft, 'status', 'draft')).toBe(true);
    expect(mine('all')).toEqual(mine());
    expect(mine()).toEqual(expect.arrayContaining([...work, ...confirm, ...review, ...draft]));
    expect(mine()).toHaveLength(work.length + confirm.length + review.length + draft.length);
  });

  it('mine：自己的草稿进入「待我处理」（draft + createdBy）', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));
    const draftBranch = branches.find((b) => hasCond([b], 'status', 'draft'));
    expect(draftBranch).toBeDefined();
    expect(hasCond([draftBranch!], 'createdBy', 'u1')).toBe(true);
    // 草稿不按 assignedTo 归属，避免出现在被指派人的待办
    expect(hasCond([draftBranch!], 'assignedTo')).toBe(false);
  });

  it('global：不做任何相关性限制', () => {
    expect(buildRelevanceFilters('global', 'u1', ['p1'])).toEqual([]);
  });

  it('mine 缺 username：回退为项目维度，不退化成全量', () => {
    expect(buildRelevanceFilters('mine', '', ['p1', 'p2'])).toEqual([
      {
        or: [
          { field: 'projectId', op: 'eq', value: 'p1' },
          { field: 'projectId', op: 'eq', value: 'p2' },
        ],
      },
    ]);
  });

  it('mine：被代理人只在 acknowledged 时才看到 resolved 单（收紧「看得见无按钮」）', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));

    const principalResolved = branches.filter(
      (b) => hasCond([b], 'principalBy') && hasCond([b], 'status', 'resolved'),
    );

    // 恰好一个 resolved 分支，且必须带 proxyRelationStatus=acknowledged
    expect(principalResolved).toHaveLength(1);
    expect(hasCond([principalResolved[0]], 'proxyRelationStatus', 'acknowledged')).toBe(true);

    // 反向断言：不存在「principalBy + resolved 且不限关系状态」的宽松分支
    expect(
      branches.filter(
        (b) =>
          hasCond([b], 'principalBy') &&
          hasCond([b], 'status', 'resolved') &&
          !hasCond([b], 'proxyRelationStatus'),
      ),
    ).toHaveLength(0);
  });

  it('mine：被代理人在办单只有 pending 关系常驻（待我确认跟进，ORS-1022）', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));

    const principalPendingWorking = branches.filter(
      (b) =>
        hasCond([b], 'principalBy') &&
        hasCond([b], 'proxyRelationStatus', 'pending') &&
        WORKING_STATUSES.every((s) => hasCond([b], 'status', s)),
    );

    // 恰好一条：仅「未确认待我确认跟进」属于他的待办
    expect(principalPendingWorking).toHaveLength(1);
  });

  it('mine：acknowledged 在办单不再靠关系常驻，只保留真轮次分支（ORS-1022）', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));

    const principalAckWorking = branches.filter(
      (b) =>
        hasCond([b], 'principalBy') &&
        hasCond([b], 'proxyRelationStatus', 'acknowledged') &&
        ['new', 'in_progress'].every((s) => hasCond([b], 'status', s)),
    );

    // 唯一一条 acknowledged 在办分支必须是「轮到被代理人答复」的回合协商
    expect(principalAckWorking).toHaveLength(1);
    expect(hasCond(principalAckWorking, 'status', 'pending')).toBe(false);
    expect(hasCond(principalAckWorking, 'currStepId')).toBe(true);
    expect(hasCond([principalAckWorking[0]], 'stepUpdatedBy', 'assigned')).toBe(true);
    expect(hasCond([principalAckWorking[0]], 'currStepAgreed', false)).toBe(true);
  });

  it('mine：任何 principalBy 分支都限定关系状态——declined 不进「待我处理」（ORS-1022）', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));

    const principalBranches = branches.filter((b) => hasCond([b], 'principalBy'));

    expect(principalBranches.length).toBeGreaterThan(0);
    // 不存在「我是被代理人」但不看关系状态的宽松分支
    expect(
      principalBranches.filter((b) => !hasCond([b], 'proxyRelationStatus')),
    ).toHaveLength(0);
  });

  it('mine：回合协商分支保留——接单人刚改过 step 且未协商一致', () => {
    const branches = branchesOf(buildRelevanceFilters('mine', 'u1', []));

    // 提单人侧
    expect(
      branches.some(
        (b) =>
          hasCond([b], 'createdBy', 'u1') &&
          hasCond([b], 'stepUpdatedBy', 'assigned') &&
          hasCond([b], 'currStepAgreed', false),
      ),
    ).toBe(true);

    // 被代理人侧：必须已确认跟进才参与协商
    expect(
      branches.some(
        (b) =>
          hasCond([b], 'principalBy') &&
          hasCond([b], 'proxyRelationStatus', 'acknowledged') &&
          hasCond([b], 'stepUpdatedBy', 'assigned') &&
          hasCond([b], 'currStepAgreed', false),
      ),
    ).toBe(true);
  });

  it('followup：仍为「我是被代理人且关系待确认」', () => {
    expect(buildRelevanceFilters('followup', 'u1', [])).toEqual([
      { field: 'principalBy', op: 'eq', value: true },
      { field: 'proxyRelationStatus', op: 'eq', value: 'pending' },
    ]);
  });

  it('related：被代理人（含 pending / declined）建立关系即「与我相关」', () => {
    const conds = buildRelevanceFilters('related', 'u1', []);
    expect(hasCond(conds, 'principalBy', true)).toBe(true);
  });

  it('related：排除当前用户已标记已读/移除的工单', () => {
    const conds = buildRelevanceFilters('related', 'u1', []);
    expect(conds).toContainEqual({ field: 'relatedDismissed', op: 'eq', value: false });
    // 其他分类不带此条件
    expect(hasCond(buildRelevanceFilters('all', 'u1', ['p1']), 'relatedDismissed')).toBe(false);
    expect(hasCond(buildRelevanceFilters('mine', 'u1', []), 'relatedDismissed')).toBe(false);
  });

  it('followed：以 followedBy 占位，真实用户由后端按 token 解析', () => {
    expect(buildRelevanceFilters('followed', 'u1', [])).toEqual([
      { field: 'followedBy', op: 'eq', value: true },
    ]);
  });

  it('participated：默认细分「我项目的」（projectId 命中名下项目），空项目回退不限制', () => {
    expect(buildRelevanceFilters('participated', 'u1', ['p1', 'p2'])).toEqual([
      {
        or: [
          { field: 'projectId', op: 'eq', value: 'p1' },
          { field: 'projectId', op: 'eq', value: 'p2' },
        ],
      },
    ]);
    expect(buildRelevanceFilters('participated', 'u1', [])).toEqual([]);
  });

  it('participated 细分：created = 我创建的 / assigned = 我处理过的 / commented = 我评论的 / followed = 我关注的', () => {
    expect(buildRelevanceFilters('participated', 'u1', ['p1'], 'created')).toEqual([
      { field: 'createdBy', op: 'eq', value: 'u1' },
    ]);
    expect(buildRelevanceFilters('participated', 'u1', ['p1'], 'assigned')).toEqual([
      { field: 'handledBy', op: 'eq', value: true },
    ]);
    // commented/followed 的 value 仅为占位，真实用户由后端按 token 解析
    expect(buildRelevanceFilters('participated', 'u1', [], 'commented')).toEqual([
      { field: 'commentedBy', op: 'eq', value: true },
    ]);
    expect(buildRelevanceFilters('participated', 'u1', [], 'participant')).toEqual([
      { field: 'addedParticipantBy', op: 'eq', value: true },
    ]);
    expect(buildRelevanceFilters('participated', 'u1', [], 'followed')).toEqual([
      { field: 'followedBy', op: 'eq', value: true },
    ]);
  });

  it('participated 细分缺 username：created/assigned 回退项目维度，不退化为全量', () => {
    expect(buildRelevanceFilters('participated', '', ['p1'], 'created')).toEqual([
      {
        or: [{ field: 'projectId', op: 'eq', value: 'p1' }],
      },
    ]);
    expect(buildRelevanceFilters('participated', '', ['p1'], 'assigned')).toEqual([
      {
        or: [{ field: 'projectId', op: 'eq', value: 'p1' }],
      },
    ]);
  });

  it('related：始终排除已收藏（转移到「我关注的」），其他分类不受影响', () => {
    const conds = buildRelevanceFilters('related', 'u1', []);
    // 原有「与我相关」OR 分支保留
    expect(conds.some((c) => Array.isArray(c.or))).toBe(true);
    expect(conds.some((c) => c.field === 'followedBy' && c.op === 'ne' && c.value === true)).toBe(true);
    // 其他分类不带「排除已收藏」条件
    expect(hasCond(buildRelevanceFilters('mine', 'u1', []), 'followedBy')).toBe(false);
    expect(hasCond(buildRelevanceFilters('followed', 'u1', []), 'followedBy', false)).toBe(false);
  });
});

const ALL_STATUSES = [...DEFAULT_TASK_STATUS_VALUES, 'closed', 'canceled', 'cancelled', 'archiving', 'archived'];

describe('buildStatusFilterConditions', () => {
  it('related + 默认状态集：额外保留已关闭的知识补充单', () => {
    const conds = buildStatusFilterConditions([...DEFAULT_TASK_STATUS_VALUES], 'related', ALL_STATUSES);
    expect(conds).toHaveLength(1);
    const branches = conds[0].or ?? [];
    expect(branches.some((b) => b.field === 'status' && b.op === 'in')).toBe(true);
    expect(
      branches.some(
        (b) => hasCond([b], 'status', 'closed') && hasCond([b], 'ticketKind', 'kb_supplement'),
      ),
    ).toBe(true);
  });

  it('mine + 默认状态集：不放宽已关闭工单', () => {
    expect(buildStatusFilterConditions([...DEFAULT_TASK_STATUS_VALUES], 'mine', ALL_STATUSES)).toEqual([
      { field: 'status', op: 'in', value: DEFAULT_TASK_STATUS_VALUES },
    ]);
  });

  it('related 但用户主动选了状态：严格按用户选择', () => {
    expect(buildStatusFilterConditions(['closed'], 'related', ALL_STATUSES)).toEqual([
      { field: 'status', op: 'in', value: ['closed'] },
    ]);
  });

  it('状态全选：不施加状态条件', () => {
    expect(buildStatusFilterConditions([...ALL_STATUSES], 'related', ALL_STATUSES)).toEqual([]);
  });

  it.each(['archive_mine', 'archive_review'])('%s 保留显式指定的普通状态和单项归档状态', (group) => {
    for (const selected of [[...DEFAULT_TASK_STATUS_VALUES], ['archiving'], ['archived']]) {
      expect(buildStatusFilterConditions(selected, group, ALL_STATUSES)).toEqual([
        { field: 'status', op: 'in', value: selected },
      ]);
    }
  });
});
