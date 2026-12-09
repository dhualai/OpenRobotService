import { useEffect, useMemo, useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';
import SpecDocField, { type SpecDocDraft } from '@/shared/components/SpecDocField';
import UserSelect from '@/shared/components/UserSelect';
import MultiUserSelect from '@/shared/components/MultiUserSelect';
import type { UserItem } from '@/api/users';
import type { TicketDraft } from '@/api/ai';

const PRIORITY_OPTIONS = ['紧急', '高', '中', '低'];
const SEVERITY_OPTIONS = ['阻塞', '主要', '次要', '轻微'];
const FREQUENCY_OPTIONS = ['必现', '偶现', '不确定', '其他'];

type Props = {
  visible: boolean;
  draft: TicketDraft | null;
  /** 父组件负责调 confirm 接口、落库提示气泡；返回 true 表示成功，弹窗关闭 */
  onSubmit: (overrides: Partial<TicketDraft>) => Promise<boolean>;
  onClose: () => void;
};

function str(v: unknown): string {
  return typeof v === 'string' ? v : '';
}

function buildBugDoc(input: {
  version: string;
  steps: string;
  expected: string;
  actual: string;
  severity: string;
  frequency: string;
}): string {
  return [
    '## Bug 信息',
    '',
    `- 当前版本：${input.version || '待定'}`,
    `- 严重程度：${input.severity}`,
    `- 出现频率：${input.frequency}`,
    '',
    '## 复现步骤',
    input.steps,
    '',
    '## 预期结果',
    input.expected,
    '',
    '## 实际结果',
    input.actual,
  ].join('\n');
}

/** USP产品快速提单的简化确认弹窗：Bug 填文档字段，需求选指派/参与人 + 可选文档。 */
export default function QuickTicketConfirmModal({ visible, draft, onSubmit, onClose }: Props) {
  const type = draft?.type === 'feature' ? 'feature' : 'bug';
  const version = useMemo(() => {
    const v = draft?.usp_version;
    if (v?.semver) return v.semver;
    if (draft?.usp_version_pending) return '待定';
    return str(draft?.version) || '未关联';
  }, [draft]);

  const [priority, setPriority] = useState('中');
  const [steps, setSteps] = useState('');
  const [expected, setExpected] = useState('');
  const [actual, setActual] = useState('');
  const [severity, setSeverity] = useState('主要');
  const [frequency, setFrequency] = useState('必现');
  const [assignee, setAssignee] = useState<UserItem | null>(null);
  const [participants, setParticipants] = useState<UserItem[]>([]);
  const [specDoc, setSpecDoc] = useState<SpecDocDraft | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // 每次打开按当前草稿重置；弹窗关闭不清（重新打开仍可继续）
  useEffect(() => {
    if (!visible || !draft) return;
    setPriority(str(draft.priority) || '中');
    setSteps(str(draft.steps_to_reproduce));
    setExpected(str(draft.expected_result));
    setActual(str(draft.actual_result));
    setSeverity(str(draft.severity) || '主要');
    setFrequency(str(draft.frequency) || '必现');
    setAssignee(null);
    setParticipants([]);
    setSpecDoc(null);
    setSubmitting(false);
  }, [visible, draft]);

  const validate = (): string => {
    if (type === 'bug') {
      if (!steps.trim()) return '请填写复现步骤';
      if (!expected.trim()) return '请填写预期结果';
      if (!actual.trim()) return '请填写实际结果';
      if (!severity) return '请选择严重程度';
      if (!frequency) return '请选择出现频率';
    } else {
      if (!assignee) return '请选择需求指派给谁';
    }
    if (!priority) return '请选择优先级';
    return '';
  };

  const handleSubmit = async () => {
    const err = validate();
    if (err) {
      Toast({ message: err, theme: 'warning' });
      return;
    }
    const overrides: Partial<TicketDraft> = {
      type,
      priority,
    };
    if (type === 'bug') {
      Object.assign(overrides, {
        steps_to_reproduce: steps.trim(),
        expected_result: expected.trim(),
        actual_result: actual.trim(),
        severity,
        frequency,
        version: version === '待定' ? '待定' : version,
        spec_doc: {
          content: buildBugDoc({
            version: version === '未关联' ? '' : version,
            steps: steps.trim(),
            expected: expected.trim(),
            actual: actual.trim(),
            severity,
            frequency,
          }),
          source: 'inline' as const,
          source_files: [],
        },
      });
    } else {
      Object.assign(overrides, {
        assigned_to: assignee?.id,
        participants: participants.map((u) => u.username),
        ...(specDoc ? { spec_doc: specDoc } : {}),
      });
    }
    setSubmitting(true);
    try {
      const ok = await onSubmit(overrides);
      if (ok) onClose();
    } finally {
      setSubmitting(false);
    }
  };

  if (!draft) return null;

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
            <h4 className="quick-ticket-confirm__title">确认{type === 'bug' ? ' Bug ' : '需求'}工单</h4>
            <p className="quick-ticket-confirm__hint">
              {str(draft.title) || str(draft.description) || '按你刚才的描述生成'}
            </p>
          </div>
          <button type="button" className="quick-ticket-confirm__close" aria-label="关闭" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="quick-ticket-confirm__meta">
          <span>项目：{str(draft.project) || 'USP产品'}</span>
          <span>版本：{version}</span>
        </div>

        <div className="quick-ticket-confirm__field">
          <label className="quick-ticket-confirm__label">工单类型</label>
          <div className="quick-ticket-confirm__readonly">{type === 'bug' ? 'Bug（缺陷）' : '需求'}</div>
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
            <p className="quick-ticket-confirm__note">
              解决版本由处理人在关闭工单时填写。
            </p>
          </>
        ) : (
          <>
            <div className="quick-ticket-confirm__field">
              <label className="quick-ticket-confirm__label">需求指派给谁</label>
              <UserSelect
                value={assignee?.id || ''}
                onChange={setAssignee}
                placeholder="请选择需求处理人"
                title="选择需求处理人"
              />
            </div>
            <div className="quick-ticket-confirm__field">
              <label className="quick-ticket-confirm__label">相关参与人</label>
              <MultiUserSelect value={participants} onChange={setParticipants} />
            </div>
            <div className="quick-ticket-confirm__field">
              <label className="quick-ticket-confirm__label">需求文档（选填）</label>
              <SpecDocField value={specDoc} onChange={setSpecDoc} disabled={submitting} />
            </div>
          </>
        )}

        <div className="quick-ticket-confirm__actions">
          <button
            type="button"
            className="quick-ticket-confirm__btn quick-ticket-confirm__btn--ghost"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="button"
            className="quick-ticket-confirm__btn quick-ticket-confirm__btn--primary"
            onClick={() => void handleSubmit()}
            disabled={submitting}
          >
            {submitting ? '提交中…' : '提交工单'}
          </button>
        </div>
      </div>
    </Popup>
  );
}
