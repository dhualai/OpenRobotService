import { useMemo, useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import type { TicketDraft } from '@/api/ai';
import { submitTicketDraft, updateTicketDraft } from '@/api/ticket';
import AppButton from '@/shared/components/AppButton';
import QuickTicketConfirmModal from '@/shared/components/QuickTicketConfirmModal';
import { PRIORITY_DISPLAY_MAP } from '@/shared/constants/ticket';
import { isQuickUspDraft } from '@/shared/utils/quickTicket';
import { useAuthStore } from '@/stores/auth';

interface Props {
  ticket: {
    id: string;
    title: string;
    description: string;
    status: string;
    priority?: string;
    ticket_type?: string;
    project_name?: string;
    project_id?: string;
    created_by?: string;
    assigned_to?: string;
    expected_delivery_date?: string | null;
    participants?: Array<{ username: string }>;
    metadata_info?: Record<string, unknown>;
  };
  onRefresh: () => void | Promise<void>;
}

function str(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

export default function QuickTicketDraftAction({ ticket, onRefresh }: Props) {
  const { userId, username } = useAuthStore();
  const [open, setOpen] = useState(false);
  const draft = useMemo<TicketDraft>(() => {
    const meta = ticket.metadata_info || {};
    const rawPriority = str(ticket.priority);
    return {
      type: ticket.ticket_type === 'feature' || ticket.ticket_type === 'requirement'
        || ticket.ticket_type === 'bug' || ticket.ticket_type === 'fix'
        ? ticket.ticket_type
        : 'bug',
      task_type: ticket.ticket_type,
      title: ticket.title,
      description: ticket.description,
      priority: PRIORITY_DISPLAY_MAP[rawPriority.toLowerCase()]
        || (['紧急', '高', '中', '低'].includes(rawPriority) ? rawPriority : '中'),
      project: ticket.project_name || 'USP产品',
      project_id: ticket.project_id || '000',
      quick_intake: Boolean(meta.quick_intake),
      usp_version: (meta.usp_version as TicketDraft['usp_version']) || null,
      usp_version_pending: Boolean(meta.usp_version_pending),
      steps_to_reproduce: str(meta.steps_to_reproduce),
      expected_result: str(meta.expected_result),
      actual_result: str(meta.actual_result),
      severity: str(meta.severity),
      frequency: str(meta.frequency),
      special_notes: str(meta.special_notes),
      version: str(meta.version),
      expected_delivery_date: str(ticket.expected_delivery_date).slice(0, 10),
      assigned_to: str(meta.draft_assigned_to) || ticket.assigned_to || '',
      participants: (ticket.participants || []).map((participant) => participant.username),
    };
  }, [ticket]);

  if (ticket.status.toLowerCase() !== 'draft' || !isQuickUspDraft(draft)
    || !ticket.created_by || (ticket.created_by !== userId && ticket.created_by !== username)) {
    return null;
  }

  const persistDraft = async (overrides: Partial<TicketDraft>, submit: boolean): Promise<boolean> => {
    try {
      await updateTicketDraft(ticket.id, {
        type: overrides.type,
        priority: overrides.priority,
        description: overrides.description,
        assigned_to: overrides.assigned_to,
        participants: overrides.participants,
        usp_version: overrides.usp_version,
        usp_version_pending: overrides.usp_version_pending,
        steps_to_reproduce: overrides.steps_to_reproduce,
        expected_result: overrides.expected_result,
        actual_result: overrides.actual_result,
        severity: overrides.severity,
        frequency: overrides.frequency,
        special_notes: overrides.special_notes,
        version: overrides.version,
        expected_delivery_date: overrides.expected_delivery_date,
      });
      if (submit) {
        const response = await submitTicketDraft(ticket.id) as { code?: number; message?: string };
        if (response?.code !== 0) {
          Toast({ message: response?.message || '提交工单失败', theme: 'error' });
          return false;
        }
      }
      Toast({ message: submit ? '工单已提交' : '草稿已保存', theme: 'success' });
      await onRefresh();
      return true;
    } catch (error) {
      Toast({ message: `${submit ? '提交工单失败' : '保存草稿失败'}: ${error instanceof Error ? error.message : ''}`, theme: 'error' });
      return false;
    }
  };

  return (
    <>
      <AppButton size="small" theme="primary" className="detail-card__action-btn" onClick={() => setOpen(true)}>
        继续填写并提交
      </AppButton>
      <QuickTicketConfirmModal
        visible={open}
        draft={draft}
        onSubmit={(overrides) => persistDraft(overrides, true)}
        onSaveDraft={(overrides) => persistDraft(overrides, false)}
        onClose={() => setOpen(false)}
      />
    </>
  );
}
