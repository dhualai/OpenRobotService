import { useCallback, useEffect, useMemo, useState } from 'react';
import { Popup } from 'tdesign-mobile-react';
import { fetchUspManagedVersions } from '@/api/usp';
import {
  buildUspVersionOptions,
  managedVersionsToUspVersions,
  type UspVersionOption,
} from '@/shared/utils/uspVersionOptions';
import type { UspVersion } from '@/api/usp';
import { useAuthStore } from '@/stores/auth';
import { canSubmitUspBaseline } from '@/shared/utils/quickTicket';

export type QuickVersionPick =
  | { kind: 'version'; id: string; semver: string }
  | { kind: 'pending' };

type Props = {
  visible: boolean;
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

export default function QuickVersionSheet({ visible, onConfirm, onClose }: Props) {
  const departmentId = useAuthStore((s) => s.departmentId);
  // 非智能规划研究院成员只能提交「版本待定」普通工单，不能选具体版本/入基线
  const canBaseline = canSubmitUspBaseline(departmentId);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [versions, setVersions] = useState<UspVersion[]>([]);
  const [currentVersionId, setCurrentVersionId] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [picking, setPicking] = useState('');

  const load = useCallback(async () => {
    if (!canBaseline) {
      setLoading(false);
      setError('');
      setVersions([]);
      setCurrentVersionId(null);
      return;
    }
    setLoading(true);
    setError('');
    try {
      // 版本号统一从后台管理（USP 产品 → 新增版本，usp_versions）拉，
      // 不再直连智库 release 接口；后台返回的全部版本（含未来计划中）都要展示。
      const data = await fetchUspManagedVersions();
      setVersions(managedVersionsToUspVersions(data));
      setCurrentVersionId(data?.current_version_id || null);
    } catch {
      setError('版本列表加载失败，请重试');
    } finally {
      setLoading(false);
    }
  }, [canBaseline]);

  useEffect(() => {
    if (!visible) return;
    setShowAll(false);
    setPicking('');
    void load();
  }, [visible, load]);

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
              {canBaseline
                ? '这张 USP 产品工单要关联哪个版本？可选择当前版本、未来计划版本或历史版本。'
                : '仅智能规划研究院成员可选择具体 USP 版本；非本部门成员只能提交版本待定的普通工单。'}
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
        {canBaseline && !loading && !error && !hasAnyOption && (
          <div className="quick-version-sheet__status">暂无可选版本，请稍后再试</div>
        )}

        {!canBaseline && (
          <div className="quick-version-sheet__list quick-version-sheet__list--quick">
            <div className="quick-version-sheet__section-title">非智能规划研究院成员</div>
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
