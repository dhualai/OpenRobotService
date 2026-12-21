import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { UspReleaseSubtask, UspReleaseSubtaskRelation } from '@/api/usp';
import { getStatusColor, normalizeStatus } from '@/shared/constants/ticket';

const relationLabels: Record<UspReleaseSubtaskRelation['kind'], string> = {
  parent: '父工单', child: '子工单', predecessor: '前置', successor: '后置', duplicate: '重复',
};
const legend = [
  ['parent', '父子'], ['predecessor', '前置'], ['successor', '后置'], ['duplicate', '重复'],
];

function orderedTickets(items: UspReleaseSubtask[]) {
  const ids = new Set(items.map((item) => item.id));
  const children = new Map<string, UspReleaseSubtask[]>();
  const roots: UspReleaseSubtask[] = [];
  for (const item of items) {
    const parent = item.relations?.find((edge) => edge.kind === 'parent' && ids.has(edge.task_id));
    if (!parent) {
      roots.push(item);
    } else {
      const siblings = children.get(parent.task_id) ?? [];
      siblings.push(item);
      children.set(parent.task_id, siblings);
    }
  }

  const seen = new Set<string>();
  const rows: { item: UspReleaseSubtask; depth: number }[] = [];
  function visit(item: UspReleaseSubtask, depth: number) {
    if (seen.has(item.id)) return;
    seen.add(item.id);
    rows.push({ item, depth });
    children.get(item.id)?.forEach((child) => visit(child, depth + 1));
  }
  roots.forEach((item) => visit(item, 0));
  items.forEach((item) => visit(item, 0));
  return rows;
}

export function ReleaseTicketStatus({ status }: { status: string }) {
  return <span className="usp-subtasks__status">
    <span aria-hidden="true" style={{ backgroundColor: getStatusColor(status) }} />
    {normalizeStatus(status)}
  </span>;
}

function TicketProgress({ item }: { item: UspReleaseSubtask }) {
  const percent = item.progress_percent;
  return <div className="usp-ticket-progress">
    {percent == null ? <>
      <span className="usp-ticket-progress__track" aria-hidden="true" />
      <span title="暂无可计算的进度">—</span>
    </> : <>
      <div className="usp-ticket-progress__track" role="progressbar" aria-label={`${item.title}进度`}
        aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${percent}%` }} />
      </div>
      <span aria-hidden="true">{percent}%</span>
    </>}
  </div>;
}

export function ReleaseSubtasks({ items }: { items: UspReleaseSubtask[] }) {
  const requirements = items.filter((item) => item.ticket_type === 'requirement');
  const bugs = items.filter((item) => item.ticket_type === 'bug' || item.ticket_type === 'fix');
  const [selection, setSelection] = useState<'requirement' | 'bug' | null>(null);
  const showBugs = selection == null ? !requirements.length && bugs.length > 0 : selection === 'bug';
  const visible = showBugs ? bugs : requirements;

  return <>
    <div className="usp-ticket-tabs" role="group" aria-label="版本子工单">
      <button type="button" aria-pressed={!showBugs} onClick={() => setSelection('requirement')}>需求单 {requirements.length}</button>
      <button type="button" aria-pressed={showBugs} onClick={() => setSelection('bug')}>Bug 单 {bugs.length}</button>
    </div>
    {visible.some((item) => item.relations?.length) && <ul className="usp-ticket-legend" aria-label="工单关系图例">
      {legend.map(([kind, label]) => <li key={kind} data-kind={kind}>{label}</li>)}
    </ul>}
    {visible.length ? <ul className="usp-subtasks" aria-label={showBugs ? 'Bug 单' : '需求单'}>
      {orderedTickets(visible).map(({ item, depth }) => <li key={item.id} className={depth ? 'usp-subtasks__nested' : undefined}
        style={depth ? { marginInlineStart: `calc(var(--usp-ticket-indent) * ${Math.min(depth, 5)})` } : undefined}>
        <div className="usp-subtasks__header">
          <Link className="usp-ticket-title" to={`/tasks/${item.id}`}><span>#{item.id}</span> {item.title}</Link>
          <div className="usp-subtasks__metadata">
            {item.step_name && <span>{item.step_name}</span>}
            {item.assignee_name && <span>{item.assignee_name}</span>}
            <ReleaseTicketStatus status={item.status} />
          </div>
        </div>
        {Boolean(item.relations?.length) && <div className="usp-ticket-relations">
          {item.relations?.map(({ kind, task_id }) => <Link key={`${kind}:${task_id}`} data-kind={kind} to={`/tasks/${task_id}`}>
            {relationLabels[kind]} #{task_id}
          </Link>)}
        </div>}
        <TicketProgress item={item} />
      </li>)}
    </ul> : <p className="usp-empty">{showBugs ? '暂无 Bug 单' : '暂无需求单'}</p>}
  </>;
}
