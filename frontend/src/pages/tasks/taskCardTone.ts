export function getProductTicketTone(ticket: {
  ticket_type: string;
  project_name?: string | null;
  metadata_info?: Record<string, unknown> | null;
}): 'release' | 'requirement' | 'bug' | undefined {
  const project = ticket.project_name?.replace(/\s+/g, '').toLowerCase();
  const isOrs = project === 'ors服务号' || project === '摇人吧服务号';

  if (ticket.ticket_type === 'release') {
    const trigger = ticket.metadata_info?.trigger;
    if (trigger === 'ors_manual') return 'release';
    if (trigger !== 'usp_weekly' && isOrs) return 'release';
  } else if (isOrs) {
    if (ticket.ticket_type === 'requirement') return 'requirement';
    if (ticket.ticket_type === 'bug' || ticket.ticket_type === 'fix') return 'bug';
  }

  return undefined;
}
