import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { Link } from 'react-router-dom';
import { fetchUspReleaseTask, triggerUspReleaseTask, type UspReleaseSubtask, type UspReleaseTask as ReleaseTaskState } from '@/api/usp';
import { getStatusColor, normalizeStatus } from '@/shared/constants/ticket';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

function ReleaseTaskEditor({ versionId, state, onClose, onSaved }: {
  versionId: string; state: ReleaseTaskState; onClose: () => void; onSaved: (state: ReleaseTaskState) => void;
}) {
  const [stepId, setStepId] = useState(state.steps[0]?.id || '');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const sendingRef = useRef(false);
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.focus();
    return () => {
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, []);

  const handleKeys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      if (!sendingRef.current) onClose();
    }
    if (event.key !== 'Tab') return;
    const focusable = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), select:not([disabled])');
    if (!focusable?.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  };

  const send = async () => {
    if (sendingRef.current || !stepId || !state.can_generate) return;
    sendingRef.current = true;
    setSending(true);
    setError('');
    try {
      const result = await triggerUspReleaseTask(versionId, stepId);
      if (!result.task) throw new Error(result.message || '版本单未创建，请刷新配置后重试');
      onSaved(result);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '发送版本单失败，请重试');
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  return <div className="usp-editor-backdrop">
    <div className="usp-editor" role="dialog" aria-modal="true" aria-label="发送版本单" tabIndex={-1} ref={dialogRef} onKeyDown={handleKeys}>
      <h2>发送版本单</h2>
      <p>版本：v{versionId}</p>
      <p>产品经理：{state.product_manager?.name || '未配置'}</p>
      <div className="usp-editor__filters"><label>起始阶段<select aria-label="起始阶段" value={stepId} disabled={sending} onChange={(event) => setStepId(event.target.value)}>
        {state.steps.map((step) => <option key={step.id} value={step.id}>{step.step_name}</option>)}
      </select></label></div>
      {state.using_default_steps && <p className="usp-hint">尚无正常版本单阶段，确认发送时初始化「规划 → 构建 → 测试 → 发布」，不修改已有流程。</p>}
      <p className="usp-hint">从所选阶段创建版本单，处理人为该版本配置的产品经理，通知进入现有推送队列。若版本单已由系统创建，将直接关联，不会重复发送或重置阶段。</p>
      {error && <p className="usp-error" role="alert">{error}</p>}
      <div className="usp-editor__actions">
        <button className="usp-button" type="button" disabled={sending} onClick={onClose}>取消</button>
        <button className="usp-button usp-button--primary" type="button" disabled={sending || !stepId || !state.product_manager || !state.can_generate} onClick={send}>{sending ? '正在发送…' : '确认发送'}</button>
      </div>
    </div>
  </div>;
}

function ReleaseSubtasks({ items }: { items: UspReleaseSubtask[] }) {
  const requirements = items.filter((item) => item.ticket_type === 'requirement');
  const bugs = items.filter((item) => item.ticket_type === 'bug' || item.ticket_type === 'fix');
  const [showBugs, setShowBugs] = useState(!requirements.length && bugs.length > 0);
  const visible = showBugs ? bugs : requirements;

  return <>
    <div className="usp-ticket-tabs" role="group" aria-label="版本子工单">
      <button type="button" aria-pressed={!showBugs} onClick={() => setShowBugs(false)}>需求单 {requirements.length}</button>
      <button type="button" aria-pressed={showBugs} onClick={() => setShowBugs(true)}>Bug 单 {bugs.length}</button>
    </div>
    {visible.length ? <ul className="usp-subtasks" aria-label={showBugs ? 'Bug 单' : '需求单'}>
      {visible.map((item) => <li key={item.id}>
        <Link to={`/tasks/${item.id}`}><span>#{item.id}</span> {item.title}</Link>
        <span className="usp-subtasks__status">
          <span aria-hidden="true" style={{ backgroundColor: getStatusColor(item.status) }} />
          {normalizeStatus(item.status)}
        </span>
      </li>)}
    </ul> : <p className="usp-empty">{showBugs ? '暂无 Bug 单' : '暂无需求单'}</p>}
  </>;
}

export default function UspReleaseTask({ versionId, onEdit }: { versionId: string; onEdit?: () => void }) {
  const loader = useCallback(() => fetchUspReleaseTask(versionId), [versionId]);
  const resource = useUspResource(loader, true);
  const [editing, setEditing] = useState<ReleaseTaskState | null>(null);
  const { reload } = resource;

  useEffect(() => {
    if (editing) return;
    const interval = window.setInterval(reload, 60000);
    return () => window.clearInterval(interval);
  }, [reload, editing]);

  const state = resource.data;
  const subtasks = state?.task?.subtasks ?? state?.subtasks;
  const action = <div className="usp-release-task__actions">
    <span className="usp-badge">每周自动建单</span>
    {state?.task ? <Link className="usp-button" to={`/tasks/${state.task.id}`}>查看版本单</Link> : state?.can_edit && <button className="usp-button usp-button--primary" type="button" disabled={!state.can_generate || resource.loading || Boolean(resource.error)} title={state.message} onClick={() => { onEdit?.(); setEditing(state); }}>发送版本单</button>}
  </div>;

  return <UspCard title="开发进度与工单" action={action}>
    <section aria-label="版本单">
      <UspResourceState {...resource} label="版本单" />
      {state && <>
        <p className="usp-hint">{state.message}</p>
        {state.task && <>
          <Link className="usp-link" to={`/tasks/${state.task.id}`}>{state.task.title}</Link>
          <p className="usp-hint">当前阶段：{state.task.step_name || '未设置'} · 处理人：{state.task.assignee_name || '待指派'}</p>
        </>}
      </>}
    </section>
    {subtasks && (state?.task || subtasks.length > 0) && <ReleaseSubtasks items={subtasks} />}
    {editing && <ReleaseTaskEditor versionId={versionId} state={editing} onClose={() => setEditing(null)} onSaved={(response) => {
      resource.setState({ data: response, loading: false, error: '' });
      setEditing(null);
    }} />}
  </UspCard>;
}
