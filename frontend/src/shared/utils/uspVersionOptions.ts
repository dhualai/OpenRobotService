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
  return (data?.items || []).map(({ version_id, status, development_start, release }) => ({
    id: version_id,
    semver: version_id,
    status,
    developmentStart: development_start || null,
    releaseDate: release?.date || null,
    published: status
      ? status !== '计划中'
      : uspVersionStatus(version_id, new Date()) !== '计划中',
  }));
}

export type UspVersionOption = {
  id: string;
  semver: string;
  /** 下拉/列表里显示的主文案（版本号由 UI 统一加 v） */
  label: string;
  group: 'recommended' | 'older';
  kind: 'current' | 'future' | 'history' | 'other';
  status?: '历史' | '当前' | '计划中';
  /** 计划开发开始日期或发布日期（YYYY-MM-DD），仅展示用 */
  dateLabel?: string;
};

type UspVersionStatus = '历史' | '当前' | '计划中';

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

function asc(a: UspVersion, b: UspVersion): number {
  return -desc(a, b);
}

function statusOf(version: UspVersion): UspVersionStatus {
  return version.status || uspVersionStatus(version.semver, new Date());
}

function formatDate(raw?: string | null): string {
  if (!raw) return '';
  const match = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})/);
  return match ? `${match[1]}-${match[2]}-${match[3]}` : '';
}

function sortFuture(a: UspVersion, b: UspVersion): number {
  const da = a.developmentStart || '';
  const db = b.developmentStart || '';
  if (da && db && da !== db) return da < db ? -1 : 1;
  return asc(a, b);
}

/**
 * 版本选择项：当前版本 + 全部未来计划版本 + 紧邻两个历史 + 其余历史版本。
 *
 * 展示逻辑：
 *  - 当前版本：后台 `current_version_id` 对应版本，置顶；
 *  - 未来版本（计划中）：后台 status=计划中 的版本全部展示，按计划开发开始时间从近到远排序，
 *    并带日期标签，方便需求单提前排期；
 *  - 最近历史：当前版本之前紧邻的两个历史版本；
 *  - 其余历史版本：完整历史列表（group='older'）。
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
  const currentSemver = strip(current.semver);
  const future = sorted
    .filter((v) => strip(v.semver) !== currentSemver && statusOf(v) === '计划中')
    .sort(sortFuture);
  const futureSet = new Set(future.map((v) => strip(v.semver)));
  const remaining = sorted.filter(
    (v) => strip(v.semver) !== currentSemver && !futureSet.has(strip(v.semver)),
  );
  const history = remaining
    .filter((v) => less(v.semver, current.semver))
    .slice(0, 2);
  const historySet = new Set(history.map((v) => strip(v.semver)));
  const older = remaining.filter((v) => !historySet.has(strip(v.semver)));

  return [
    {
      id: current.id,
      semver: current.semver,
      label: '当前版本（在测）',
      group: 'recommended',
      kind: 'current',
      status: '当前',
    },
    ...future.map((v) => {
      const dateLabel = formatDate(v.developmentStart || v.releaseDate);
      return {
        id: v.id,
        semver: v.semver,
        label: dateLabel ? `计划中 · ${dateLabel}` : '计划中',
        group: 'recommended' as const,
        kind: 'future' as const,
        status: '计划中' as const,
        ...(dateLabel ? { dateLabel } : {}),
      };
    }),
    ...history.map((v) => {
      const dateLabel = formatDate(v.releaseDate);
      return {
        id: v.id,
        semver: v.semver,
        label: '历史版本',
        group: 'recommended' as const,
        kind: 'history' as const,
        status: '历史' as const,
        ...(dateLabel ? { dateLabel } : {}),
      };
    }),
    ...older.map((v) => {
      const status = statusOf(v);
      const dateLabel = formatDate(status === '计划中' ? v.developmentStart : v.releaseDate);
      return {
        id: v.id,
        semver: v.semver,
        label: status === '计划中' ? (dateLabel ? `计划中 · ${dateLabel}` : '计划中') : '历史版本',
        group: 'older' as const,
        kind: status === '计划中' ? 'future' as const : 'other' as const,
        status,
        ...(dateLabel ? { dateLabel } : {}),
      };
    }),
  ];
}
