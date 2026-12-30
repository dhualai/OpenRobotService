// 系统任务「相关性分类」过滤条件的共享定义：
// 工单列表查询、分类角标计数（TasksView）与底部导航「待我处理」角标（MainLayout）共用，
// 保证各处口径一致。与后端 TicketFilter 复合过滤结构对应（支持 or/and 嵌套）。
export interface TicketFilterCondition {
  field?: string;
  op?: string;
  value?: string | number | boolean | (string | number | boolean)[];
  or?: TicketFilterCondition[];
  and?: TicketFilterCondition[];
}

// 相关性分类（全部/项目相关/待我处理/与我相关/我关注的）的基础过滤条件，不含搜索/状态/优先级。
// 待我处理/与我相关在缺少用户名时回退为项目维度，与列表行为一致。
export const DEFAULT_TASK_STATUS_VALUES: string[] = [
  'draft', 'new', 'in_progress', 'pending_requested', 'pending', 'resolved',
];

const sameStatusSet = (a: string[], b: string[]): boolean =>
  a.length === b.length && a.every((value) => b.includes(value));

/**
 * 列表「状态」过滤条件（列表与分类角标共用，保证角标数 = 切过去能看到的总数）。
 *
 * - archive_mine / archive_review：自动补 archiving / archived，避免默认状态集挡掉归档单；
 * - related + 默认状态集：额外保留「已关闭的知识补充单」。补充单审核通过即自动关单，
 *   但提单人（审核人）和接单人都需要能回看审核结果，不能从「与我相关」里彻底消失；
 * - 用户主动调整过状态筛选时，严格按用户选择，不做任何放宽。
 */
export function buildStatusFilterConditions(
  statusFilter: string[],
  relevance: string,
  allStatusValues: string[],
): TicketFilterCondition[] {
  if (statusFilter.length === 0 || sameStatusSet(statusFilter, allStatusValues)) {
    return [];
  }
  const archiveRelated = relevance === 'archive_mine' || relevance === 'archive_review';
  const effective = archiveRelated
    ? Array.from(new Set([...statusFilter, 'archiving', 'archived']))
    : [...statusFilter];
  const statusCondition: TicketFilterCondition = {
    field: 'status', op: 'in', value: effective,
  };
  if (relevance === 'related' && sameStatusSet(statusFilter, DEFAULT_TASK_STATUS_VALUES)) {
    return [{
      or: [
        statusCondition,
        {
          and: [
            { field: 'status', op: 'eq', value: 'closed' },
            { field: 'ticketKind', op: 'eq', value: 'kb_supplement' },
          ],
        },
      ],
    }];
  }
  return [statusCondition];
}

export const buildRelevanceFilters = (
  relevance: string,
  username: string,
  projectIds: string[],
  subFilter?: string,
): TicketFilterCondition[] => {
  if (relevance === 'global') {
    // 「全部」：不过滤项目、人员相关性，直接拉全量
    return [];
  }
  if (relevance === 'mine' && username) {
    const workingStatusFilters = [
      { field: 'status', op: 'eq', value: 'new' },
      { field: 'status', op: 'eq', value: 'in_progress' },
      { field: 'status', op: 'eq', value: 'pending' },
    ];
    return [{
      or: [
        {
          and: [
            { or: workingStatusFilters },
            { field: 'assignedTo', op: 'eq', value: username },  // username 或 users.id，后端双键解析
          ],
        },
        {
          and: [
            { field: 'status', op: 'eq', value: 'resolved' },
            { field: 'createdBy', op: 'eq', value: username },
          ],
        },
        // 草稿：快速提单「保存草稿」后只出现在创建人的「待我处理」，
        // 不按 assignedTo 归属（草稿的 assigned_to 恒为空）。
        {
          and: [
            { field: 'status', op: 'eq', value: 'draft' },
            { field: 'createdBy', op: 'eq', value: username },
          ],
        },
        // 代他人提单（ORS-1022）：被代理人不再因「关系存在 + 在办」常驻，与提单人同口径——
        // 只在他的真实回合出现：
        //  · pending：需我确认跟进（等价于「轮到我」），保留；
        //  · acknowledged：在办轮次交给下方「回合协商（被代理人）」分支判定，
        //    不再无条件挂在待办里（否则没轮到他也会占位，点开无可操作按钮）。
        // value 仅为占位，后端统一用 token 解析的当前用户，杜绝越权看他人代提关系。
        {
          and: [
            { field: 'principalBy', op: 'eq', value: true },
            { field: 'proxyRelationStatus', op: 'eq', value: 'pending' },
            { or: workingStatusFilters },
          ],
        },
        // resolved 需我确认关闭，但仅限「已确认跟进」者：
        // 未确认（pending/declined）的被代理人不再看到该单，消除「看得见、无按钮可点」。
        {
          and: [
            { field: 'principalBy', op: 'eq', value: true },
            { field: 'proxyRelationStatus', op: 'eq', value: 'acknowledged' },
            { field: 'status', op: 'eq', value: 'resolved' },
          ],
        },
        // 回合协商：接单人刚改过 step 且尚未协商一致，轮到提单人确认/答复
        // 需求单/版本单不走协商流程，不再因此挂到待办里（它们的 step 推进是单向的，
        // 由处理人从主卡片直接点击"当前阶段完成"，创建人不参与回合确认）。
        {
          and: [
            { or: workingStatusFilters },
            { field: 'createdBy', op: 'eq', value: username },
            { field: 'ticketType', op: 'ne', value: 'requirement' },
            { field: 'ticketType', op: 'ne', value: 'release' },
            { field: 'stepUpdatedBy', op: 'eq', value: 'assigned' },
            { field: 'currStepAgreed', op: 'eq', value: false },
          ],
        },
        // 回合协商（被代理人，仅已确认跟进者参与）：接单人刚改过 step，轮到我答复
        // 同样排除需求单/版本单
        {
          and: [
            { or: workingStatusFilters },
            { field: 'principalBy', op: 'eq', value: true },
            { field: 'proxyRelationStatus', op: 'eq', value: 'acknowledged' },
            { field: 'ticketType', op: 'ne', value: 'requirement' },
            { field: 'ticketType', op: 'ne', value: 'release' },
            { field: 'stepUpdatedBy', op: 'eq', value: 'assigned' },
            { field: 'currStepAgreed', op: 'eq', value: false },
          ],
        },
        // 需求评审待办：我是该需求单的评审参与人，且工单正处于「评审」阶段，
        // 需要我打分。后端按 token 解析当前用户，前端 value 仅为占位。
        {
          and: [
            { or: workingStatusFilters },
            { field: 'reviewParticipantBy', op: 'eq', value: true },
          ],
        },
      ],
    }];
  }
  if (relevance === 'followed' && username) {
    // 「我关注的」：命中当前用户在 task_followers 表中的工单。
    // value 仅为占位，后端忽略前端 value、统一用 token 解析的当前用户，杜绝越权。
    // 无用户名时返回空条件（后端同样以 current_username 兜底，未登录请求 401，不会泄漏全量）。
    return [{ field: 'followedBy', op: 'eq', value: true }];
  }
  if (relevance === 'participated') {
    // 「我参与过」细分（默认「我项目的」）：
    // created = 我创建的（created_by）；assigned = 我处理过的（assigned_to）；
    // commented = 我评论的（task_participants，评论/附件等行为写入）；
    // followed = 我关注的（task_followers）；project = 我项目的（projectId 命中名下项目，空回退不限制）。
    // followed/commented 的 value 仅为占位，后端统一用 token 解析的当前用户，杜绝越权。
    const sub = subFilter || 'project';
    if (sub === 'created' && username) {
      return [{ field: 'createdBy', op: 'eq', value: username }];
    }
    if (sub === 'assigned' && username) {
      return [{ field: 'assignedTo', op: 'eq', value: username }];
    }
    if (sub === 'commented') {
      return [{ field: 'participatedBy', op: 'eq', value: true }];
    }
    if (sub === 'followed') {
      return [{ field: 'followedBy', op: 'eq', value: true }];
    }
    // project（默认）：与「项目相关」同口径
    return projectIds.length > 0
      ? [{ or: projectIds.map((pid) => ({ field: 'projectId', op: 'eq', value: pid })) }]
      : [];
  }
  if (relevance === 'related' && username) {
    const userRelatedFilters = [
      { field: 'createdBy', op: 'eq', value: username },
      { field: 'createdByName', op: 'contains', value: username },
      { field: 'assignedTo', op: 'eq', value: username },
      { field: 'assignedToName', op: 'contains', value: username },
      { field: 'customer', op: 'eq', value: username },
      { field: 'customerName', op: 'contains', value: username },
      // 我参与的工单：当前用户在 task_participants 表中（评论/附件等行为触发写入）
      { field: 'participatedBy', op: 'eq', value: true },
      // 我是被代理人（含 pending / acknowledged / declined）：代提关系建立即与我相关
      { field: 'principalBy', op: 'eq', value: true },
    ];
    // 「与我相关」只保留待处理项：
    // - 已手动标记「已读」的无用工单不再展示（relatedDismissed=false）；
    // - 已收藏的工单转移到「我关注的」，不再占用「与我相关」（followedBy != 当前用户关注）。
    return [
      { or: userRelatedFilters },
      { field: 'relatedDismissed', op: 'eq', value: false },
      { field: 'followedBy', op: 'ne', value: true },
    ];
  }

  // 代他人提单：「待我跟进」= 我是被代理人 且 关系仍为 pending（尚未确认/拒绝）
  if (relevance === 'followup') {
    return [
      { field: 'principalBy', op: 'eq', value: true },
      { field: 'proxyRelationStatus', op: 'eq', value: 'pending' },
    ];
  }

  // 「我归档的」：ArchiveReport.created_by = 当前用户
  if (relevance === 'archive_mine') {
    return [{ field: 'archiveCreatedBy', op: 'eq', value: true }];
  }

  // 「待我审核」：ArchiveReport.reviewer = 当前用户 且 submit_status='submitted'
  if (relevance === 'archive_review') {
    return [{ field: 'archiveReviewerPending', op: 'eq', value: true }];
  }

  // 「项目相关」：仅展示与当前用户关联的项目（projectIds）下的工单，
  // 项目列表为空时（未加载/无项目）回退为不限制。
  return projectIds.length > 0
    ? [{ or: projectIds.map((pid) => ({ field: 'projectId', op: 'eq', value: pid })) }]
    : [];
};
