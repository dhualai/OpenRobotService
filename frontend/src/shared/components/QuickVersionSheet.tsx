import { useEffect, useMemo, useState } from 'react';
import { Popup } from 'tdesign-mobile-react';
import { fetchUspManagedVersions, fetchUspMembers, fetchUspVersions } from '@/api/usp';
import { isUspTestMember, previousDevelopmentVersion } from '@/shared/utils/uspTesterVersion';
import {
  buildUspVersionOptions,
  managedVersionsToUspVersions,
  type UspVersionOption,
} from '@/shared/utils/uspVersionOptions';
import type { UspVersion } from '@/api/usp';
import { useAuthStore } from '@/stores/auth';

export type QuickVersionPick =
  | { kind: 'version'; id: string; semver: string }
  | { kind: 'pending' };

type Props = {
  visible: boolean;
  preferPreviousForBug?: boolean;
  /** 版本面板选定后回调：父组件调 /qa/ticket/quick 生成草稿并打开确认弹窗 */
  onConfirm: (version: QuickVersionPick) => Promise<void> | void;
  onClose: () => void;
};

function versionText(value: string): string {
  return /^v/i.test(value) ? value : `v${value}`;
}

/** 状态优先用后台 `/usp/versions` 返回的 status；老接口没带才退回日历口径 */
function optionTag(option: UspVersionOption): string {
  if (option.kind === 'current') return '当前版本（在测）';
  if (option.kind === 'future') return option.label || '计划中';
  return '历史版本';
}

export default function QuickVersionSheet({ visible, preferPreviousForBug = false, onConfirm, onClose }: Props) {
  const canBaseline = useAuthStore((s) => s.uspProductAccess);
  const userId = useAuthStore((s) => s.userId);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [versions, setVersions] = useState<UspVersion[]>([]);
  const [currentVersionId, setCurrentVersionId] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [picking, setPicking] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setShowAll(false);
    setPicking('');
    setError('');
    if (!canBaseline) {
      setLoading(false);
      setVersions([]);
      setCurrentVersionId(null);
      return;
    }
    setLoading(true);
    const resolveDefault = async (currentId: string, previousId: string) => {
      const releases = await fetchUspVersions().catch(() => null);
      if (cancelled) return;
      const fallbackId = releases?.versions?.find((version) => version.semver.replace(/^v/i, '') === currentId)?.id;
      const matches = await fetchUspMembers(currentId, fallbackId)
        .then(({ items }) => isUspTestMember(items, userId), () => false);
      if (cancelled || !matches) return;
      setPicking(previousId);
      try {
        await onConfirm({ kind: 'version', id: previousId, semver: previousId });
      } finally {
        if (!cancelled) setPicking('');
      }
    };
    const load = async () => {
      try {
        const data = await fetchUspManagedVersions();
        if (cancelled) return;
        setVersions(managedVersionsToUspVersions(data));
        setCurrentVersionId(data?.current_version_id || null);
        if (preferPreviousForBug && userId && data?.current_version_id) {
          const previousId = previousDevelopmentVersion(data);
          if (previousId) await resolveDefault(data.current_version_id, previousId);
        }
      } catch {
        if (!cancelled) setError('版本列表加载失败，请重试');
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void load();
    return () => { cancelled = true; };
  }, [visible, canBaseline, preferPreviousForBug, userId, attempt, onConfirm]);

  const options = useMemo(
    () => buildUspVersionOptions(versions, currentVersionId),
    [versions, currentVersionId],
  );
  const currentOption = options.find((option) => option.kind === 'current');
  const futureOptions = options.filter((option) => option.kind === 'future');
  const recentHistory = options.filter((option) => option.kind === 'history');
  const allHistory = options.filter(
    (option) => option.kind === 'history' || option.kind === 'other',
  );

  const chooseOption = async (option: UspVersionOption) => {
    if (picking) return;
    setPicking(option.id);
    try {
      await onConfirm({ kind: 'version', id: option.id, semver: option.semver });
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

  const renderVersionButton = (option: UspVersionOption) => (
    <button
      key={`${option.kind}-${option.id}`}
      type="button"
      className={`quick-version-sheet__item${option.kind === 'future' ? ' quick-version-sheet__item--future' : ''}`}
      disabled={!!picking}
      onClick={() => void chooseOption(option)}
    >
      <span className="quick-version-sheet__semver">{versionText(option.semver)}</span>
      <span className="quick-version-sheet__tag">{optionTag(option)}</span>
    </button>
  );

  const hasAnyOption = !!currentOption || futureOptions.length > 0 || allHistory.length > 0;
  const pendingButton = (
    <button
      type="button"
      className="quick-version-sheet__item quick-version-sheet__item--pending"
      disabled={!!picking}
      onClick={() => void choosePending()}
    >
      <span className="quick-version-sheet__semver">版本待定</span>
      <span className="quick-version-sheet__tag">后续确认后再关联</span>
    </button>
  );

  return (
    <Popup
      visible={visible}
      onClose={() => { if (!picking) onClose(); }}
      placement="bottom"
      showOverlay
      closeOnOverlayClick={false}
    >
      <div className="quick-version-sheet" data-testid="quick-version-sheet">
        <div className="quick-version-sheet__head">
          <div>
            <h4 className="quick-version-sheet__title">选择 USP 版本</h4>
            <p className="quick-version-sheet__hint">
              {canBaseline
                ? '这张 USP 产品工单要关联哪个版本？可选择当前版本、未来计划版本或历史版本。'
                : '选择具体 USP 版本需要 USP／ORS 产品访问权限；没有权限时可提交版本待定的普通工单。'}
            </p>
          </div>
          <button
            type="button"
            className="quick-version-sheet__close"
            aria-label="关闭"
            disabled={!!picking}
            onClick={onClose}
          >
            ✕
          </button>
        </div>

        {loading && <div className="quick-version-sheet__status">版本加载中…</div>}
        {!loading && error && (
          <div className="quick-version-sheet__status">
            {error}
            <button type="button" className="quick-version-sheet__retry" onClick={() => setAttempt((value) => value + 1)}>
              重试
            </button>
          </div>
        )}
        {canBaseline && !loading && !error && !hasAnyOption && (
          <div className="quick-version-sheet__status">暂无可选版本，请稍后再试</div>
        )}

        {!canBaseline && (
          <div className="quick-version-sheet__list quick-version-sheet__list--quick">
            <div className="quick-version-sheet__section-title">无 USP 基线资格</div>
            {pendingButton}
          </div>
        )}

        {canBaseline && !loading && !error && !showAll && hasAnyOption && (
          <div className="quick-version-sheet__list quick-version-sheet__list--quick">
            {currentOption && renderVersionButton(currentOption)}
            {futureOptions.length > 0 && (
              <>
                <div className="quick-version-sheet__section-title">未来版本（计划中）</div>
                {futureOptions.map(renderVersionButton)}
              </>
            )}
            {recentHistory.length > 0 && (
              <>
                <div className="quick-version-sheet__section-title">最近历史版本</div>
                {recentHistory.map(renderVersionButton)}
              </>
            )}
            {pendingButton}
            <button
              type="button"
              className="quick-version-sheet__item quick-version-sheet__item--other"
              onClick={() => setShowAll(true)}
            >
              <span className="quick-version-sheet__semver">全部版本…</span>
              <span className="quick-version-sheet__tag">
                {options.length} 个版本 · 查看完整列表
              </span>
            </button>
          </div>
        )}

        {canBaseline && !loading && !error && showAll && (
          <div className="quick-version-sheet__all">
            <button
              type="button"
              className="quick-version-sheet__back"
              onClick={() => setShowAll(false)}
            >
              ← 返回常用版本
            </button>
            <div className="quick-version-sheet__list quick-version-sheet__list--scroll">
              {currentOption && (
                <>
                  <div className="quick-version-sheet__section-title">当前版本</div>
                  {renderVersionButton(currentOption)}
                </>
              )}
              {futureOptions.length > 0 && (
                <>
                  <div className="quick-version-sheet__section-title">未来版本（计划中）</div>
                  {futureOptions.map(renderVersionButton)}
                </>
              )}
              {allHistory.length > 0 && (
                <>
                  <div className="quick-version-sheet__section-title">历史版本</div>
                  {allHistory.map(renderVersionButton)}
                </>
              )}
            </div>
          </div>
        )}
      </div>
    </Popup>
  );
}
