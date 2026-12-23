export function canManageTaskStage(taskType: string, isAssignee: boolean, canOperate: boolean): boolean {
  // requirement / fix / release 三种专属阶段型工单，当前处理人无需全局任务操作权限即可推进阶段；
  // 其他类型（feature / bug 等）仍需 backend:tasks:operate 权限
  const assigneeExemptTypes = new Set(['requirement', 'fix', 'release']);
  return canOperate || (assigneeExemptTypes.has(taskType) && isAssignee);
}
