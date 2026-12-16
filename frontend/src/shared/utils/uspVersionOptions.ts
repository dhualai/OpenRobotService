import type { UspManagedVersions, UspVersion } from '@/api/usp';
import { uspVersionForDate, uspVersionStatus } from './uspVersion';

/**
 * 后台管理「USP 产品 → 新增版本」维护的版本（`usp_versions`）→ 版本面板通用结构。
 * 版本面板只认版本号（semver），id 直接用后台的 version_id。
 */
export function managedVersionsToUspVersions(
  data: UspManagedVersions | null | undefined,
): UspVersion[] {
  return (data?.items || []).map(({ version_id }) => ({
    id: version_id,
    semver: version_id,
    published: uspVersionStatus(version_id, new Date()) !== '计划中',
  }));
}

export type UspVersionOption = {
  id: string;
  semver: string;
  /** 下拉里显示的主文案（版本号由 UI 统一加 v） */
  label: string;
  group: 'recommended' | 'older';
  kind: 'current' | 'history' | 'other';
};

function semverParts(value: string): number[] {
  return String(value || '').replace(/^v/i, '').split('.').map((n) => Number.parseInt(n, 10) || 0);
}

function less(a: string, b: string): boolean {
  const pa = semverParts(a);
  const pb = semverParts(b);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pa[i] || 0) - (pb[i] || 0);
    if (d !== 0) return d < 0;
  }
  return false;
}

function desc(a: UspVersion, b: UspVersion): number {
  const pa = semverParts(a.semver);
  const pb = semverParts(b.semver);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pb[i] || 0) - (pa[i] || 0);
    if (d !== 0) return d;
  }
  return 0;
}

/**
 * 版本选择项：本周日历版本（含后台还没建 release 时合成）+ 紧邻两个历史 +
 * 以往版本（完整列表）。与 QuickVersionSheet 口径一致，供确认弹窗内改版本用。
 */
export function buildUspVersionOptions(versions: UspVersion[]): UspVersionOption[] {
  const sorted = [...(versions || [])].sort(desc);
  const calendarCurrent = uspVersionForDate(new Date());
  const currentRelease = sorted.find(
    (v) => v.semver.replace(/^v/i, '') === calendarCurrent,
  );
  const current = currentRelease || {
    id: calendarCurrent,
    semver: calendarCurrent,
  };
  const history = sorted
    .filter((v) => v.id !== current.id && less(v.semver, current.semver))
    .slice(0, 2);
  const used = new Set<string>([current.id, ...history.map((v) => v.id)]);
  const usedSemver = new Set<string>([current.semver, ...history.map((v) => v.semver)]);
  const older = sorted.filter(
    (v) => !used.has(v.id) && !usedSemver.has(v.semver),
  );
  return [
    {
      id: current.id,
      semver: current.semver,
      label: '当前版本（在测）',
      group: 'recommended',
      kind: 'current',
    },
    ...history.map((v) => ({
      id: v.id,
      semver: v.semver,
      label: '历史版本',
      group: 'recommended' as const,
      kind: 'history' as const,
    })),
    ...older.map((v) => ({
      id: v.id,
      semver: v.semver,
      // 后台管理的版本没有 release 发布状态，用日历口径标「历史/计划中」
      label: uspVersionStatus(v.semver, new Date()) === '计划中'
        ? '以往版本（计划中）'
        : '以往版本',
      group: 'older' as const,
      kind: 'other' as const,
    })),
  ];
}
