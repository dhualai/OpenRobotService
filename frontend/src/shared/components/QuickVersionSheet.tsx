import { useCallback, useEffect, useMemo, useState } from 'react';
import { Popup } from 'tdesign-mobile-react';
import { fetchUspVersions, type UspVersion } from '@/api/usp';
import { uspVersionForDate } from '@/shared/utils/uspVersion';

export type QuickVersionPick =
  | { kind: 'version'; id: string; semver: string }
  | { kind: 'pending' };

type Props = {
  visible: boolean;
  /** 版本面板选定后回调：父组件调 /qa/ticket/quick 生成草稿并打开确认弹窗 */
  onConfirm: (version: QuickVersionPick) => Promise<void> | void;
  onClose: () => void;
};

function semverParts(value: string): number[] {
  return String(value || '').replace(/^v/i, '').split('.').map((n) => Number.parseInt(n, 10) || 0);
}

/** a 是否严格小于 b（按数字段比较，2.10.2 > 2.9.0） */
function semverLess(a: string, b: string): boolean {
  const pa = semverParts(a);
  const pb = semverParts(b);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pa[i] || 0) - (pb[i] || 0);
    if (d !== 0) return d < 0;
  }
  return false;
}

function compareSemverDesc(a: UspVersion, b: UspVersion): number {
  const pa = semverParts(a.semver);
  const pb = semverParts(b.semver);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pb[i] || 0) - (pa[i] || 0);
    if (d !== 0) return d;
  }
  return 0;
}

function versionText(value: string): string {
  return /^v/i.test(value) ? value : `v${value}`;
}

function tagLabel(version: UspVersion): string {
  const tags = version.tags || (version.tag ? [version.tag] : []);
  if (tags.includes('latest')) return '当前版本（在测）';
  if (tags.includes('stable')) return '稳定版';
  if (tags.includes('dev')) return '开发中';
  return version.published ? '已发布' : '未发布';
}

export default function QuickVersionSheet({ visible, onConfirm, onClose }: Props) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [versions, setVersions] = useState<UspVersion[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [picking, setPicking] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await fetchUspVersions();
      setVersions(Array.isArray(data?.versions) ? data.versions : []);
    } catch {
      setError('版本列表加载失败，请重试');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!visible) return;
    setShowAll(false);
    setPicking('');
    void load();
  }, [visible, load]);

  const sorted = useMemo(
    () => [...versions].sort(compareSemverDesc),
    [versions],
  );
  // 当前版本 = 本周日历版本（与 USP 产品页「当前查看版本」同一口径）。
  // 后台 release 表可能还没建本周版本（例如本周 2.11.1 尚未发布/建构建），
  // 此时**不能**退到 tags.latest（会显示成 2.10.x）；用日历版本合成一个
  // 选项，id 暂用 semver，后续后台建了 release 可按版本号对上。
  const current = useMemo<UspVersion>(() => {
    const calendarCurrent = uspVersionForDate(new Date());
    return sorted.find(
      (v) => v.semver.replace(/^v/i, '') === calendarCurrent,
    ) || {
      id: calendarCurrent,
      semver: calendarCurrent,
      tags: ['latest'],
      published: false,
    };
  }, [sorted]);
  const quickPicks = useMemo(() => {
    if (!current) return [] as UspVersion[];
    // 历史两个 = 按版本号紧邻当前版本的前两个（不按 published/dev 过滤）：
    // 2.10.3 的历史必须是 2.10.2、2.10.1，哪怕其中某个在 portal 里还没发布
    // 或被标成 dev；按 published 过滤会跳到 2.9.x，用户实测已踩过。
    const history = sorted
      .filter((v) => v.id !== current.id && semverLess(v.semver, current.semver))
      .slice(0, 2);
    return [current, ...history];
  }, [sorted, current]);

  const choose = async (version: UspVersion) => {
    if (picking) return;
    setPicking(version.id);
    try {
      await onConfirm({ kind: 'version', id: version.id, semver: version.semver });
    } finally {
      setPicking('');
    }
  };

  /** 版本待定：提单人暂不知道版本，先落单，后续在工单里关联 */
  const choosePending = async () => {
    if (picking) return;
    setPicking('__pending__');
    try {
      await onConfirm({ kind: 'pending' });
    } finally {
      setPicking('');
    }
  };

  return (
    <Popup
      visible={visible}
      onClose={onClose}
      placement="bottom"
      showOverlay
      closeOnOverlayClick={false}
    >
      <div className="quick-version-sheet" data-testid="quick-version-sheet">
        <div className="quick-version-sheet__head">
          <div>
            <h4 className="quick-version-sheet__title">选择 USP 版本</h4>
            <p className="quick-version-sheet__hint">
              这张 USP 产品工单要关联哪个版本？选择后直接打开工单确认弹窗。
            </p>
          </div>
          <button
            type="button"
            className="quick-version-sheet__close"
            aria-label="关闭"
            onClick={onClose}
          >
            ✕
          </button>
        </div>

        {loading && <div className="quick-version-sheet__status">版本加载中…</div>}
        {!loading && error && (
          <div className="quick-version-sheet__status">
            {error}
            <button type="button" className="quick-version-sheet__retry" onClick={() => void load()}>
              重试
            </button>
          </div>
        )}
        {!loading && !error && !sorted.length && (
          <div className="quick-version-sheet__status">暂无可选版本，请稍后再试</div>
        )}

        {!loading && !error && !showAll && !!quickPicks.length && (
          <div className="quick-version-sheet__list">
            {quickPicks.map((version, index) => (
              <button
                key={version.id}
                type="button"
                className="quick-version-sheet__item"
                disabled={!!picking}
                onClick={() => void choose(version)}
              >
                <span className="quick-version-sheet__semver">{versionText(version.semver)}</span>
                <span className="quick-version-sheet__tag">
                  {index === 0 ? '当前版本（在测）' : '历史版本'}
                </span>
              </button>
            ))}
            <button
              type="button"
              className="quick-version-sheet__item quick-version-sheet__item--pending"
              disabled={!!picking}
              onClick={() => void choosePending()}
            >
              <span className="quick-version-sheet__semver">版本待定</span>
              <span className="quick-version-sheet__tag">后续确认后再关联</span>
            </button>
            <button
              type="button"
              className="quick-version-sheet__item quick-version-sheet__item--other"
              onClick={() => setShowAll(true)}
            >
              <span className="quick-version-sheet__semver">以往版本…</span>
              <span className="quick-version-sheet__tag">查看完整版本列表</span>
            </button>
          </div>
        )}

        {!loading && !error && showAll && (
          <div className="quick-version-sheet__all">
            <button
              type="button"
              className="quick-version-sheet__back"
              onClick={() => setShowAll(false)}
            >
              ← 返回常用版本
            </button>
            <div className="quick-version-sheet__list quick-version-sheet__list--scroll">
              {sorted.map((version) => (
                <button
                  key={version.id}
                  type="button"
                  className="quick-version-sheet__item"
                  disabled={!!picking}
                  onClick={() => void choose(version)}
                >
                  <span className="quick-version-sheet__semver">{versionText(version.semver)}</span>
                  <span className="quick-version-sheet__tag">{tagLabel(version)}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </Popup>
  );
}
