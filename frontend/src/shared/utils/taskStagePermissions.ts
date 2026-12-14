export function canManageTaskStage(taskType: string, isAssignee: boolean, canOperate: boolean): boolean {
  return canOperate || (taskType === 'release' && isAssignee);
}
