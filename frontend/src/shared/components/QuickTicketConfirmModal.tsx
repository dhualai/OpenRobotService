import { useEffect, useMemo, useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';
import UserSelect from '@/shared/components/UserSelect';
import MultiUserSelect from '@/shared/components/MultiUserSelect';
import { fetchUspManagedVersions, fetchUspMemberOptions, type UspVersion } from '@/api/usp';
import { buildUspVersionOptions, managedVersionsToUspVersions } from '@/shared/utils/uspVersionOptions';
import { getUsers, type UserItem } from '@/api/users';
import type { TicketDraft } from '@/api/ai';
import { useAuthStore } from '@/stores/auth';
import { canSubmitUspBaseline } from '@/shared/utils/quickTicket';

const TYPE_OPTIONS = [
  { value: 'bug', label: 'Bug（缺陷）' },
  { value: 'feature', label: '需求' },
] as const;
const PRIORITY_OPTIONS = ['紧急', '高', '中', '低'];
// 与禅道 bug 严重程度口径一致（zt_bug.severity 1-4）
const SEVERITY_OPTIONS = ['致命', '严重', '一般', '轻微'];
const FREQUENCY_OPTIONS = ['必现', '偶现', '不确定', '其他'];
// 兼容旧草稿里的非禅道口径（阻塞/主要/次要）→ 禅道四档
const LEGACY_SEVERITY: Record<string, string> = {
  阻塞: '致命', 主要: '严重', 次要: '一般',
};

type VersionPick =
  | { pending: true }
  | { pending: false; id: string; semver: string };

type Props = {
  visible: boolean;
  draft: TicketDraft | null;
  /** 父组件负责调 confirm 接口、落库提示气泡；返回 true 表示成功，弹窗关闭 */
  onSubmit: (overrides: Partial<TicketDraft>) => Promise<boolean>;
  /** 保存草稿（不跑完整必填校验）；不传则不显示「保存草稿」按钮 */
  onSaveDraft?: (overrides: Partial<TicketDraft>) => Promise<boolean>;
  onClose: () => void;
};

function str(v: unknown): string {
  return typeof v === 'string' ? v : '';
}

function versionText(semver: string): string {
  return /^v/i.test(semver) ? semver : `v${semver}`;
}

/** USP产品快速提单的简化确认弹窗：Bug/需求共用一套表单，类型可切换，版本可改。 */
export default function QuickTicketConfirmModal({ visible, draft, onSubmit, onSaveDraft, onClose }: Props) {
  const departmentId = useAuthStore((s) => s.departmentId);
  // USP 能进基线的需求/基线缺陷仅智能规划研究院可提：非本部门只能选「版本待定」走普通 bug/feature
  const canBaseline = canSubmitUspBaseline(departmentId);
  const [type, setType] = useState<'bug' | 'feature'>('bug');
  // 草稿原始类型：已入库的 requirement/fix 在版本待定时应保持原类型，不被表单二选一压平
  const [originalType, setOriginalType] = useState<TicketDraft['type']>('bug');
  const [priority, setPriority] = useState('中');
  const [versionPick, setVersionPick] = useState<VersionPick>({ pending: true });
  const [versions, setVersions] = useState<UspVersion[]>([]);
  const [currentVersionId, setCurrentVersionId] = useState<string | null>(null);
  const [versionsLoading, setVersionsLoading] = useState(false);
  // 指派人只允许选「我们部门」的人（后台 /usp/member-options，智能规划研究院）
  const [departmentUsers, setDepartmentUsers] = useState<UserItem[]>([]);
  const [departmentLoading, setDepartmentLoading] = useState(false);
  const [steps, setSteps] = useState('');
  const [expected, setExpected] = useState('');
  const [actual, setActual] = useState('');
  const [severity, setSeverity] = useState('一般');
  const [frequency, setFrequency] = useState('必现');
  const [requirementDetail, setRequirementDetail] = useState('');
  const [extraInfo, setExtraInfo] = useState('');
  const [assignee, setAssignee] = useState<UserItem | null>(null);
  const [participants, setParticipants] = useState<UserItem[]>([]);
  const [expectedDate, setExpectedDate] = useState(''); // 需求单：期望交付日期（YYYY-MM-DD）
  const [submitting, setSubmitting] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);

  // 每次打开按当前草稿重置；版本在弹窗内仍可改
  useEffect(() => {
    if (!visible || !draft) return;
    // fix 类型在弹窗里用 bug 表单（共享 bug 字段）；类型升级逻辑已移到 buildOverrides：
    // 有具体 USP 版本自动 bug→fix / feature→requirement，版本待定保持原样。
    setOriginalType(draft.type);
    setType((draft.type === 'feature' || draft.type === 'requirement') ? 'feature' : 'bug');
    setPriority(str(draft.priority) || '中');
    if (!canBaseline) {
      // 非本部门不能选具体版本（有具体版本会自动升级为 requirement/fix 入基线）
      setVersionPick({ pending: true });
    } else if (draft.usp_version?.semver) {
      setVersionPick({
        pending: false,
        id: draft.usp_version.id || draft.usp_version.semver,
        semver: draft.usp_version.semver,
      });
    } else if (draft.usp_version_pending) {
      setVersionPick({ pending: true });
    } else if (str(draft.version)) {
      setVersionPick({ pending: false, id: str(draft.version), semver: str(draft.version) });
    } else {
      setVersionPick({ pending: true });
    }
    setSteps(str(draft.steps_to_reproduce));
    setExpected(str(draft.expected_result));
    setActual(str(draft.actual_result));
    const _rawSeverity = str(draft.severity);
    setSeverity(
      LEGACY_SEVERITY[_rawSeverity]
      || (SEVERITY_OPTIONS.includes(_rawSeverity) ? _rawSeverity : '一般'),
    );
    setFrequency(str(draft.frequency) || '必现');
    setRequirementDetail(str(draft.description));
    setExpectedDate(str((draft as Record<string, unknown>).expected_delivery_date) || '');
    setExtraInfo(str(draft.special_notes));
    setAssignee(null);
    setParticipants([]);
    setSubmitting(false);
    setSavingDraft(false);
  }, [visible, draft, canBaseline]);

  // 编辑草稿：把 assigned_to / participants（username 列表）解析成 UserItem 预填。
  // 指派人只在部门名单里找；参与人仍按全量用户解析。新建草稿没有这两个字段，不会发请求。
  useEffect(() => {
    if (!visible || !draft) return;
    const assigneeKey = str(draft.assigned_to);
    const partNames = Array.isArray(draft.participants)
      ? draft.participants.map((v) => String(v)).filter(Boolean)
      : [];
    if (!assigneeKey && !partNames.length) return;
    let cancelled = false;
    if (assigneeKey) {
      const hit = departmentUsers.find((u) => u.id === assigneeKey || u.username === assigneeKey);
      if (hit) setAssignee(hit);
    }
    if (partNames.length) {
      getUsers()
        .then((list) => {
          if (cancelled) return;
          const hits = partNames
            .map((name) => list.find((u) => u.username === name || u.id === name))
            .filter((u): u is UserItem => Boolean(u));
          setParticipants(hits);
        })
        .catch(() => {});
    }
    return () => { cancelled = true; };
  }, [visible, draft, departmentUsers]);

  // 版本列表：弹窗里允许重新选（当前/历史/以往/待定）
  useEffect(() => {
    if (!visible) return;
    setVersionsLoading(true);
    fetchUspManagedVersions()
      .then((data) => {
        setVersions(managedVersionsToUspVersions(data));
        setCurrentVersionId(data?.current_version_id || null);
      })
      .catch(() => setVersions([]))
      .finally(() => setVersionsLoading(false));
  }, [visible]);

  // USP 快速单的指派人限定在智能规划研究院（/usp/member-options）。
  // 失败只提示，不回落全量用户，避免把非本部门的人加进来。
  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setDepartmentLoading(true);
    fetchUspMemberOptions()
      .then((data) => {
        if (cancelled) return;
        setDepartmentUsers((data?.items || []).map((u) => ({
          id: u.id,
          username: u.username,
          name: u.name,
          status: 'active',
        })));
      })
      .catch(() => {
        if (cancelled) return;
        setDepartmentUsers([]);
        Toast({ message: '部门人员加载失败，请重试', theme: 'error' });
      })
      .finally(() => {
        if (!cancelled) setDepartmentLoading(false);
      });
    return () => { cancelled = true; };
  }, [visible]);

  const versionOptions = useMemo(() => {
    const opts = buildUspVersionOptions(versions, currentVersionId);
    if (!versionPick.pending && versionPick.semver) {
      const exists = opts.some(
        (o) => o.id === versionPick.id || o.semver === versionPick.semver,
      );
      if (!exists) {
        opts.unshift({
          id: versionPick.id,
          semver: versionPick.semver,
          label: '当前选择',
          group: 'recommended',
          kind: 'current',
        });
      }
    }
    return opts;
  }, [versions, versionPick, currentVersionId]);

  const currentVersionOptions = versionOptions.filter((o) => o.kind === 'current' && o.label !== '当前选择');
  const selectedOnlyOptions = versionOptions.filter((o) => o.kind === 'current' && o.label === '当前选择');
  const futureVersionOptions = versionOptions.filter((o) => o.kind === 'future');
  const historyVersionOptions = versionOptions.filter(
    (o) => o.kind === 'history' || o.kind === 'other',
  );
  const optionText = (o: (typeof versionOptions)[number]) => {
    if (o.label === '当前选择') return `${versionText(o.semver)}（当前选择）`;
    if (o.kind === 'current') return `${versionText(o.semver)}（当前/在测）`;
    if (o.kind === 'future') return `${versionText(o.semver)}（${o.label}）`;
    return `${versionText(o.semver)}（历史版本）`;
  };

  const currentVersionValue = versionPick.pending
    ? '__pending__'
    : versionPick.id || versionPick.semver;

  const handleVersionChange = (value: string) => {
    if (!canBaseline || value === '__pending__') {
      setVersionPick({ pending: true });
      return;
    }
    const hit = versionOptions.find((o) => o.id === value)
      || versionOptions.find((o) => o.semver === value);
    if (hit) setVersionPick({ pending: false, id: hit.id, semver: hit.semver });
  };

  const validate = (): string => {
    if (!priority) return '请选择优先级';
    if (type === 'bug') {
      if (!steps.trim()) return '请填写复现步骤';
      if (!expected.trim()) return '请填写预期结果';
      if (!actual.trim()) return '请填写实际结果';
      if (!severity) return '请选择严重程度';
      if (!frequency) return '请选择出现频率';
    } else {
      if (!requirementDetail.trim()) return '请填写需求具体描述';
      if (!assignee) return '请选择需求指派给谁';
    }
    return '';
  };

  /** 弹窗当前表单 → confirm/草稿接口的 overrides。
   *  类型决策：选了具体 USP 版本 → 自动升级为基线类型（feature→requirement, bug→fix）；
   *  版本待定 / 无版本 → 保持原样（feature / bug 普通单）。
   *  不再需要单独的「入基线 / 是否基线缺陷」勾选——是否基线由有没有版本唯一决定。 */
  const buildOverrides = (): Partial<TicketDraft> => {
    const hasVersion = canBaseline && !versionPick.pending;
    let pendingType: TicketDraft['type'] = type;
    if (originalType === 'requirement' && type === 'feature') pendingType = 'requirement';
    else if (originalType === 'fix' && type === 'bug') pendingType = 'fix';
    const finalType: TicketDraft['type'] = hasVersion
      ? (type === 'feature' ? 'requirement' : 'fix')
      : pendingType;
    const _bugLike = finalType === 'bug' || finalType === 'fix';
    const overrides: Partial<TicketDraft> = {
      type: finalType,
      priority,
      special_notes: extraInfo.trim(),
    };
    if (!hasVersion) {
      Object.assign(overrides, { usp_version: null, usp_version_pending: true });
      if (_bugLike) Object.assign(overrides, { version: '待定' });
    } else {
      Object.assign(overrides, {
        usp_version: { id: versionPick.id, semver: versionPick.semver },
        usp_version_pending: false,
      });
      if (_bugLike) Object.assign(overrides, { version: versionPick.semver });
    }
    if (type === 'bug') {
      Object.assign(overrides, {
        steps_to_reproduce: steps.trim(),
        expected_result: expected.trim(),
        actual_result: actual.trim(),
        severity,
        frequency,
        // Bug 指派人可选；空串表示不指定（自动派单）。草稿编辑时也用它清空。
        assigned_to: assignee?.id || '',
      });
    } else {
      Object.assign(overrides, {
        description: requirementDetail.trim(),
        assigned_to: assignee?.id || '',
        participants: participants.map((u) => u.username),
        // 需求单（含入基线 requirement）的期望交付日期 —— 选填；传空串表示清空
        expected_delivery_date: expectedDate.trim(),
      });
    }
    return overrides;
  };

  const handleSubmit = async () => {
    const err = validate();
    if (err) {
      Toast({ message: err, theme: 'warning' });
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onSubmit(buildOverrides());
      if (ok) onClose();
    } finally {
      setSubmitting(false);
    }
  };

  /** 保存草稿：不跑完整必填校验（允许写一半），只把当前表单落库 */
  const handleSaveDraft = async () => {
    if (!onSaveDraft || savingDraft) return;
    setSavingDraft(true);
    try {
      const ok = await onSaveDraft(buildOverrides());
      if (ok) onClose();
    } finally {
      setSavingDraft(false);
    }
  };

  if (!draft) return null;

  const versionLabel = versionPick.pending ? '待定' : versionText(versionPick.semver);

  return (
    <Popup
      visible={visible}
      onClose={onClose}
      placement="bottom"
      showOverlay
      closeOnOverlayClick={false}
    >
      <div className="quick-ticket-confirm" data-testid="quick-ticket-confirm-modal">
        <div className="quick-ticket-confirm__head">
          <div>
            <h4 className="quick-ticket-confirm__title">
              确认{type === 'bug' ? ' Bug ' : '需求'}工单
            </h4>
            <p className="quick-ticket-confirm__hint">
              {str(draft.title) || '按你刚才的描述生成'}
            </p>
          </div>
          <button type="button" className="quick-ticket-confirm__close" aria-label="关闭" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="quick-ticket-confirm__scroll">
          <div className="quick-ticket-confirm__meta">
            <span>项目：{str(draft.project) || 'USP产品'}</span>
            <span>版本：{versionLabel}</span>
          </div>

          <div className="quick-ticket-confirm__field">
            <label className="quick-ticket-confirm__label">工单类型</label>
            <select
              className="quick-ticket-confirm__select"
              value={type}
              onChange={(e) => {
                const next = e.target.value === 'feature' ? 'feature' as const : 'bug' as const;
                setType(next);
              }}
            >
              {TYPE_OPTIONS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </select>
          </div>

          <div className="quick-ticket-confirm__field">
            <label className="quick-ticket-confirm__label">当前版本</label>
            <select
              className="quick-ticket-confirm__select"
              value={currentVersionValue}
              onChange={(e) => handleVersionChange(e.target.value)}
            >
              {canBaseline && selectedOnlyOptions.map((o) => (
                <option key={`selected-${o.id}`} value={o.id}>{optionText(o)}</option>
              ))}
              {canBaseline && currentVersionOptions.length > 0 && (
                <optgroup label="当前版本">
                  {currentVersionOptions.map((o) => (
                    <option key={`current-${o.id}`} value={o.id}>{optionText(o)}</option>
                  ))}
                </optgroup>
              )}
              {canBaseline && futureVersionOptions.length > 0 && (
                <optgroup label="未来版本（计划中）">
                  {futureVersionOptions.map((o) => (
                    <option key={`future-${o.id}`} value={o.id}>{optionText(o)}</option>
                  ))}
                </optgroup>
              )}
              <option value="__pending__">
                {canBaseline ? '版本待定（后续确认后再关联）' : '版本待定（非本部门仅支持待定）'}
              </option>
              {canBaseline && historyVersionOptions.length > 0 && (
                <optgroup label="历史版本">
                  {historyVersionOptions.map((o) => (
                    <option key={`history-${o.id}`} value={o.id}>{optionText(o)}</option>
                  ))}
                </optgroup>
              )}
            </select>
            {!canBaseline && (
              <span className="quick-ticket-confirm__note">
                仅智能规划研究院成员可选择具体版本提交入基线需求或基线缺陷；非本部门只能提交版本待定的普通工单。
              </span>
            )}
            {versionsLoading && <span className="quick-ticket-confirm__note">版本加载中…</span>}
          </div>

          <div className="quick-ticket-confirm__field">
            <label className="quick-ticket-confirm__label">优先级</label>
            <select
              className="quick-ticket-confirm__select"
              value={priority}
              onChange={(e) => setPriority(e.target.value)}
            >
              {PRIORITY_OPTIONS.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </div>

          {type === 'bug' ? (
            <>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">复现步骤</label>
                <textarea
                  className="quick-ticket-confirm__textarea"
                  value={steps}
                  onChange={(e) => setSteps(e.target.value)}
                  placeholder="在什么设备/场景下，按什么步骤操作会触发"
                />
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">预期结果</label>
                <textarea
                  className="quick-ticket-confirm__textarea"
                  value={expected}
                  onChange={(e) => setExpected(e.target.value)}
                  placeholder="期望看到的结果"
                />
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">实际结果</label>
                <textarea
                  className="quick-ticket-confirm__textarea"
                  value={actual}
                  onChange={(e) => setActual(e.target.value)}
                  placeholder="实际看到的结果"
                />
              </div>
              <div className="quick-ticket-confirm__row">
                <div className="quick-ticket-confirm__field">
                  <label className="quick-ticket-confirm__label">严重程度</label>
                  <select
                    className="quick-ticket-confirm__select"
                    value={severity}
                    onChange={(e) => setSeverity(e.target.value)}
                  >
                    {SEVERITY_OPTIONS.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                </div>
                <div className="quick-ticket-confirm__field">
                  <label className="quick-ticket-confirm__label">出现频率</label>
                  <select
                    className="quick-ticket-confirm__select"
                    value={frequency}
                    onChange={(e) => setFrequency(e.target.value)}
                  >
                    {FREQUENCY_OPTIONS.map((f) => <option key={f} value={f}>{f}</option>)}
                  </select>
                </div>
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">指派给谁</label>
                <UserSelect
                  value={assignee?.id || ''}
                  onChange={setAssignee}
                  options={departmentUsers}
                  optionsLoading={departmentLoading}
                  placeholder="不选则自动派单"
                  title="选择指派人"
                />
              </div>
              <p className="quick-ticket-confirm__note">
                解决版本由处理人在关闭工单时填写。
              </p>
            </>
          ) : (
            <>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">需求具体描述</label>
                <textarea
                  className="quick-ticket-confirm__textarea"
                  value={requirementDetail}
                  onChange={(e) => setRequirementDetail(e.target.value)}
                  placeholder="请描述这个需求的使用场景、希望达到的效果"
                />
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">需求指派给谁</label>
                <UserSelect
                  value={assignee?.id || ''}
                  onChange={setAssignee}
                  options={departmentUsers}
                  optionsLoading={departmentLoading}
                  placeholder="请选择需求处理人"
                  title="选择需求处理人"
                />
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">期望交付日期 <span className="quick-ticket-confirm__hint">（选填）</span></label>
                <input
                  type="date"
                  className="quick-ticket-confirm__select"
                  value={expectedDate}
                  onChange={(e) => setExpectedDate(e.target.value)}
                  placeholder="期望的交付日期"
                />
              </div>
              <div className="quick-ticket-confirm__field">
                <label className="quick-ticket-confirm__label">相关参与人</label>
                <MultiUserSelect value={participants} onChange={setParticipants} />
              </div>
            </>
          )}

          <div className="quick-ticket-confirm__field">
            <label className="quick-ticket-confirm__label">其他待补充信息</label>
            <textarea
              className="quick-ticket-confirm__textarea"
              value={extraInfo}
              onChange={(e) => setExtraInfo(e.target.value)}
              placeholder="选填；补充说明、现场信息、期望处理方式等"
            />
          </div>
        </div>

        <div className="quick-ticket-confirm__actions">
          <button
            type="button"
            className="quick-ticket-confirm__btn quick-ticket-confirm__btn--ghost"
            onClick={onClose}
            disabled={submitting || savingDraft}
          >
            取消
          </button>
          {onSaveDraft && (
            <button
              type="button"
              className="quick-ticket-confirm__btn quick-ticket-confirm__btn--ghost"
              onClick={() => void handleSaveDraft()}
              disabled={submitting || savingDraft}
            >
              {savingDraft ? '保存中…' : '保存草稿'}
            </button>
          )}
          <button
            type="button"
            className="quick-ticket-confirm__btn quick-ticket-confirm__btn--primary"
            onClick={() => void handleSubmit()}
            disabled={submitting || savingDraft}
          >
            {submitting ? '提交中…' : '提交工单'}
          </button>
        </div>
      </div>
    </Popup>
  );
}
