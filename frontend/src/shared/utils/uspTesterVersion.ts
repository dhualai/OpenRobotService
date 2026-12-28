import type { UspManagedVersions, UspMemberBinding } from '@/api/usp';

const DEVELOPMENT_WEEK_MS = 7 * 24 * 60 * 60 * 1000;

export function previousDevelopmentVersion(selection: UspManagedVersions) {
  const currentId = selection.current_version_id;
  if (!currentId) return undefined;
  const nextRefresh = Date.parse(selection.next_refresh_at ?? '');
  const currentStart = Date.parse(selection.items.find((version) => version.version_id === currentId)?.development_start ?? '');
  const previousStart = Number.isFinite(nextRefresh) ? nextRefresh - 2 * DEVELOPMENT_WEEK_MS : currentStart - DEVELOPMENT_WEEK_MS;
  return selection.items.find((version) => version.version_id !== currentId && version.status !== '计划中'
    && Date.parse(version.development_start ?? '') === previousStart)?.version_id;
}

export function isUspTestMember(items: UspMemberBinding[], userId: string) {
  return items.some((member) => member.user_id === userId && member.role === '测试');
}
