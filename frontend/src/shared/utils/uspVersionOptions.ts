import type { UspManagedVersions, UspVersion } from '@/api/usp';
import { uspVersionForDate, uspVersionStatus } from './uspVersion';

/**
 * 后台管理「USP 产品 → 新增版本」维护的版本（`usp_versions`）→ 版本面板通用结构。
 * 版本面板只认版本号（semver），id 直接用后台的 version_id。
 *
 * 注意：状态以后台返回的 `status` 为准。不能再用日历公式判断——实际版本号
 * （2.11.1/2.11.2…）并不等于日历算出来的周版本（本周会被算成 2.11.0），
 * 用日历口径会把 2.11.1/2.11.2 标成「计划中」、把旧版本 2.11.0 标成「当前」。
 */
export function managedVersionsToUspVersions(
  data: UspManagedVersions | null | undefined,
): UspVersion[] {
  return (data?.items || []).map(({ version_id, status }) => ({
    id: version_id,
    semver: version_id,
    status,
    published: status
      ? status !== '计划中'
      : uspVersionStatus(version_id, new Date()) !== '计划中',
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
 * 版本选择项：后台当前版本 + 紧邻两个历史 + 以往版本（完整列表）。
 * currentVersionId 传后台 `/usp/versions` 返回的 current_version_id：
 * 实际版本号按发布日期递增（2.11.2），日历公式只能算到 2.11.0，不能用来猜当前版本。
 * 后台没返回当前版本（例如本周 release 还没同步）时才用日历版本兜底。
 */
export function buildUspVersionOptions(
  versions: UspVersion[],
  currentVersionId?: string | null,
): UspVersionOption[] {
  const sorted = [...(versions || [])].sort(desc);
  const strip = (value: string) => String(value || '').replace(/^v/i, '');
  const backendCurrent = currentVersionId
    ? sorted.find((v) => v.id === currentVersionId || strip(v.semver) === strip(currentVersionId))
    : undefined;
  const calendarCurrent = uspVersionForDate(new Date());
  const current = backendCurrent || {
    id: calendarCurrent,
    semver: calendarCurrent,
  };
  const history = sorted
    .filter((v) => strip(v.semver) !== strip(current.semver) && less(v.semver, current.semver))
    .slice(0, 2);
  const usedSemver = new Set<string>([strip(current.semver), ...history.map((v) => strip(v.semver))]);
  const older = sorted.filter(
    (v) => !usedSemver.has(strip(v.semver)),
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
      // 状态优先用后台返回值；老接口没有 status 时才退回日历口径
      label: (v.status ? v.status === '计划中' : uspVersionStatus(v.semver, new Date()) === '计划中')
        ? '以往版本（计划中）'
        : '以往版本',
      group: 'older' as const,
      kind: 'other' as const,
    })),
  ];
}
