// USP产品快速提单（Bug/需求）· 专属精简详情（ORS-1332）
//
// 入口：TaskDetailPage 发现 metadata_info.quick_intake && (usp_version || usp_version_pending)
// 时早退到这里。这类单没有协商机制，只展示提单时填写的字段 + 沟通记录。
import { useMemo, useState, type ReactNode } from 'react';
import { Navbar, Button, Textarea, Toast, Popup } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { formatDateTime } from '@/shared/utils/url';
import QuickTicketConfirmModal from '@/shared/components/QuickTicketConfirmModal';
import { submitTicketDraft, updateTicketDraft } from '@/api/ticket';
import type { TicketDraft } from '@/api/ai';
import { useAuthStore } from '@/stores/auth';
import {
  PRIORITY_DISPLAY_MAP,
  STATUS_DISPLAY_MAP,
  TICKET_TYPE_DISPLAY_MAP,
} from '@/shared/constants/ticket';

const CSS = `
.uspq-page { padding: 56px 14px 60px; background: #f7f8fa; min-height: 100vh; }
.uspq-card { background: #fff; border-radius: 12px; padding: 14px; margin-bottom: 10px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.uspq-head { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px; }
.uspq-chip { font-size: 11.5px; border-radius: 6px; padding: 2px 8px; color: #475569; background: #f1f5f9; }
.uspq-chip--type { background: #e0f2fe; color: #0e7490; }
.uspq-chip--type.fix { background: #fff7ed; color: #c2410c; }  /* 基线缺陷主题 */
.uspq-id { font-size: 12px; color: #94a3b8; margin-left: auto; }
.uspq-title { font-size: 18px; font-weight: 700; line-height: 1.55; color: #111827; }
.uspq-sub { font-size: 12px; color: #94a3b8; margin-top: 6px; }
.uspq-meta { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 12px; margin-top: 12px; }
.uspq-meta-item { font-size: 12px; color: #64748b; }
.uspq-meta-item b { display: block; color: #111827; font-weight: 600; font-size: 13px; margin-top: 2px; }
.uspq-h { margin: 0 0 8px; font-size: 14px; font-weight: 700; color: #111827; }
.uspq-body { font-size: 14px; line-height: 1.75; color: #1f2937; white-space: pre-wrap; overflow-wrap: break-word; }
.uspq-empty { font-size: 13px; color: #9ca3af; }
.uspq-tags { display: flex; flex-wrap: wrap; gap: 8px; }
.uspq-tag { font-size: 12px; border-radius: 999px; padding: 3px 10px; background: #f1f5f9; color: #475569; }
.uspq-tag--warn { background: #fffbeb; color: #b45309; }
.uspq-resolve { padding: 18px 16px 28px; display: flex; flex-direction: column; gap: 10px; }
.uspq-resolve h4 { margin: 0; font-size: 15px; }
.uspq-resolve__btns { display: flex; gap: 10px; }
.uspq-resolve__btns > * { flex: 1; }
`;

type Participant = { username: string; name?: string | null };

export interface UspQuickTicketLike {
  id: string;
  title: string;
  description: string;
  status: string;
  priority: string;
  ticket_type: string;
  project_name?: string;
  project_id?: string;
  created_by?: string;
  created_by_name?: string;
  assigned_to?: string | null;
  assigned_to_name?: string;
  created_at: string;
  expected_delivery_date?: string | null;
  metadata_info?: Record<string, unknown>;
  participants?: Participant[];
  comments?: unknown[];
  // FIX/需求/版本 阶段推进字段（从 tasks 表来）
  curr_step_id?: number | null;
  curr_step_name?: string | null;
  curr_step_endtime?: string | null;
  task_steps?: Array<{ id: number; step_name: string; sequence: number }>;
}

interface Props {
  ticket: UspQuickTicketLike;
  onBack: () => void;
  onRefresh: () => void;
  /** 复用普通工单详情的 DiscussionPanel（TaskDetailPage 注入） */
  discussion?: ReactNode;
}

function str(v: unknown): string {
  return typeof v === 'string' ? v.trim() : '';
}

function versionLabel(meta: Record<string, unknown>): string {
  const v = meta.usp_version as { semver?: string } | undefined;
  if (v?.semver) return /^v/i.test(v.semver) ? v.semver : `v${v.semver}`;
  if (meta.usp_version_pending) return '待定';
  return '—';
}

export default function UspQuickTicketView({ ticket, onBack, onRefresh, discussion }: Props) {
  const meta = useMemo(
    () => (ticket.metadata_info || {}) as Record<string, unknown>,
    [ticket.metadata_info],
  );
  const request = useMemo(() => createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务'), []);
  const { userId, username } = useAuthStore();
  const [resolveOpen, setResolveOpen] = useState(false);
  const [resolution, setResolution] = useState('');
  const [resolving, setResolving] = useState(false);
  const [draftOpen, setDraftOpen] = useState(false);

  const isDraft = String(ticket.status || '').toLowerCase() === 'draft';
  const canEditDraft = isDraft && !!ticket.created_by
    && (ticket.created_by === userId || ticket.created_by === username);

  const isFeature = ticket.ticket_type === 'feature' || ticket.ticket_type === 'requirement';
  const isFix = ticket.ticket_type === 'fix';
  const bugFields = {
    steps: str(meta.steps_to_reproduce),
    expected: str(meta.expected_result),
    actual: str(meta.actual_result),
    severity: str(meta.severity),
    frequency: str(meta.frequency),
    special: str(meta.special_notes),
  };
  const version = versionLabel(meta);
  const participants = (ticket.participants || []).filter((p) => p && p.username);

  /** FIX 基线缺陷 — 3 阶段进度（聚合后端 6 步 task_steps） */
  // 新建：curr_step_id 为 null
  // 确认中：后端 sequence 1-3（问题确认/根因分析/修复方案）
  // 修复中：后端 sequence 4-6（开发修复/测试验证/合入基线）
  const fixStages = useMemo(() => {
    if (!isFix) return null;
    const normalSteps = (ticket.task_steps || []).filter((s) => s.sequence >= 0).sort((a, b) => a.sequence - b.sequence);
    const currStep = normalSteps.find((s) => s.id === ticket.curr_step_id);
    let stageIdx = 0; // 0=新建 1=确认中 2=修复中
    if (ticket.curr_step_id == null) {
      stageIdx = 0; // 未启动
    } else if (currStep) {
      stageIdx = currStep.sequence <= 3 ? 1 : 2; // 有模板 → 用 sequence 精确判断
    } else {
      // 无模板兜底：用 curr_step_name 关键字判断
      const name = (ticket.curr_step_name || '').toString();
      if (/确认|根因|方案/.test(name)) stageIdx = 1;
      else if (/开发|测试|合入|修复/.test(name)) stageIdx = 2;
      else stageIdx = 0;
    }
    return {
      labels: ['新建', '确认中', '修复中'],
      stageIdx,
      currStepName: currStep?.step_name || ticket.curr_step_name || null,
    };
  }, [isFix, ticket.task_steps, ticket.curr_step_id, ticket.curr_step_name]);

  /** FIX 草稿 → bug 表单编辑（共享 bug 字段，baselineFix 在 useEffect 里按 task_type 预勾选） */
  const draftModel = useMemo<TicketDraft | null>(() => {
    if (!isDraft) return null;
    const rawPriority = String(ticket.priority || '');
    const priority = PRIORITY_DISPLAY_MAP[rawPriority.toLowerCase()]
      || (['紧急', '高', '中', '低'].includes(rawPriority) ? rawPriority : '中');
    return {
      type: isFeature ? 'feature' : 'bug',
      title: ticket.title,
      description: ticket.description,
      priority,
      project: ticket.project_name || 'USP产品',
      project_id: ticket.project_id || '000',
      usp_version: (meta.usp_version as { id: string; semver: string } | undefined) || null,
      usp_version_pending: Boolean(meta.usp_version_pending),
      steps_to_reproduce: bugFields.steps,
      expected_result: bugFields.expected,
      actual_result: bugFields.actual,
      severity: bugFields.severity,
      frequency: bugFields.frequency,
      special_notes: bugFields.special,
      version: str(meta.version),
      expected_delivery_date: str(ticket.expected_delivery_date).slice(0, 10),
      assigned_to: str(meta.draft_assigned_to) || ticket.assigned_to || '',
      participants: (ticket.participants || []).map((p) => p.username),
      // task_type 透传给 QuickTicketConfirmModal，用于编辑已有 FIX/REQUIREMENT 草稿时
      // 预勾选基线开关（baselineFix / baseline）
      task_type: ticket.ticket_type,
    };
  }, [
    isDraft, isFeature, ticket.title, ticket.description, ticket.priority, ticket.project_name,
    ticket.project_id, ticket.assigned_to, ticket.participants, ticket.expected_delivery_date, meta,
    bugFields.steps, bugFields.expected, bugFields.actual, bugFields.severity,
    bugFields.frequency, bugFields.special,
  ]);

  const draftBody = (o: Partial<TicketDraft>) => ({
    type: o.type,
    priority: o.priority,
    description: o.description,
    assigned_to: o.assigned_to,
    participants: o.participants,
    usp_version: o.usp_version,
    usp_version_pending: o.usp_version_pending,
    steps_to_reproduce: o.steps_to_reproduce,
    expected_result: o.expected_result,
    actual_result: o.actual_result,
    severity: o.severity,
    frequency: o.frequency,
    special_notes: o.special_notes,
    version: o.version,
    expected_delivery_date: o.expected_delivery_date,
  });

  const handleDraftSave = async (o: Partial<TicketDraft>): Promise<boolean> => {
    try {
      await updateTicketDraft(ticket.id, draftBody(o));
      Toast({ message: '草稿已保存', theme: 'success' });
      onRefresh();
      return true;
    } catch (e) {
      Toast({ message: `保存草稿失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
      return false;
    }
  };

  const handleDraftSubmit = async (o: Partial<TicketDraft>): Promise<boolean> => {
    try {
      await updateTicketDraft(ticket.id, draftBody(o));
      const res = await submitTicketDraft(ticket.id) as { code?: number; message?: string };
      if (res?.code !== 0) {
        Toast({ message: res?.message || '提交工单失败', theme: 'error' });
        return false;
      }
      Toast({ message: '工单已提交', theme: 'success' });
      onRefresh();
      return true;
    } catch (e) {
      Toast({ message: `提交工单失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
      return false;
    }
  };

  const handleResolve = async () => {
    const text = resolution.trim();
    if (!text) {
      Toast({ message: '请填写解决方式', theme: 'warning' });
      return;
    }
    setResolving(true);
    try {
      await request(`/${ticket.id}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status: 'resolved', resolution_summary: text }),
      });
      setResolveOpen(false);
      setResolution('');
      Toast({ message: '工单已标记为已解决', theme: 'success' });
      onRefresh();
    } catch (e) {
      Toast({ message: `操作失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setResolving(false);
    }
  };

  const canResolve = !isDraft && !['resolved', 'closed', 'canceled'].includes(
    String(ticket.status || '').toLowerCase(),
  );

  return (
    <div className="uspq-page">
      <style>{CSS}</style>
      <Navbar title="工单详情" fixed leftArrow onLeftClick={onBack} />

      <div className="uspq-card">
        <div className="uspq-head">
          <span className="uspq-chip">{STATUS_DISPLAY_MAP[ticket.status?.toLowerCase()] || ticket.status}</span>
          <span className={`uspq-chip uspq-chip--type${isFix ? ' fix' : ''}`}>
            {TICKET_TYPE_DISPLAY_MAP[ticket.ticket_type] || ticket.ticket_type}
          </span>
          <span className="uspq-id" onClick={() => { void navigator.clipboard?.writeText(ticket.id); }}>#{ticket.id}</span>
        </div>
        <div className="uspq-title">{ticket.title}</div>
        <div className="uspq-sub">提交于 {formatDateTime(ticket.created_at)}</div>
        <div className="uspq-meta">
          <div className="uspq-meta-item">项目<b>{ticket.project_name || 'USP产品'}</b></div>
          <div className="uspq-meta-item">版本<b>{version}</b></div>
          <div className="uspq-meta-item">优先级<b>{PRIORITY_DISPLAY_MAP[ticket.priority] || ticket.priority || '中'}</b></div>
          <div className="uspq-meta-item">创建人<b>{ticket.created_by_name || '—'}</b></div>
          <div className="uspq-meta-item">处理人<b>{ticket.assigned_to_name || '未指派'}</b></div>
          <div className="uspq-meta-item">相关参与人<b>{participants.length ? participants.map((p) => p.name || p.username).join('、') : '—'}</b></div>
        </div>
      </div>

      {isFix && fixStages ? (
        <>
          {/* FIX 基线缺陷 3 阶段进度条（橙色主题） */}
          <div className="uspq-card" style={{ borderLeft: '3px solid #f97316' }}>
            <h4 className="uspq-h" style={{ color: '#c2410c' }}>修复进度</h4>
            <div style={{ display: 'flex', alignItems: 'center', gap: 0, padding: '8px 2px 4px' }}>
              {fixStages.labels.map((label, idx) => {
                const isCompleted = idx < fixStages.stageIdx;
                const isCurrent = idx === fixStages.stageIdx;
                return (
                  <div key={label} style={{ display: 'flex', alignItems: 'center', flexShrink: 0 }}>
                    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 68 }}>
                      <div
                        style={{
                          width: 26, height: 26, borderRadius: '50%',
                          display: 'flex', alignItems: 'center', justifyContent: 'center',
                          fontSize: 12, fontWeight: 700, transition: 'all 0.2s',
                          background: isCompleted ? '#f97316' : isCurrent ? '#fff7ed' : '#f1f5f9',
                          color: isCompleted ? '#fff' : isCurrent ? '#c2410c' : '#94a3b8',
                          border: isCurrent ? '2px solid #f97316' : 'none',
                          boxShadow: isCurrent ? '0 0 0 3px rgba(249, 115, 22, 0.18)' : 'none',
                        }}
                      >
                        {isCompleted ? '✓' : idx + 1}
                      </div>
                      <div
                        style={{
                          fontSize: 11, marginTop: 4, lineHeight: 1.2, textAlign: 'center',
                          color: isCompleted ? '#f97316' : isCurrent ? '#c2410c' : '#94a3b8',
                          fontWeight: isCurrent ? 600 : 400,
                        }}
                      >{label}</div>
                    </div>
                    {idx < fixStages.labels.length - 1 && (
                      <div
                        style={{
                          width: 32, height: 2, margin: '0 2px',
                          background: isCompleted ? '#f97316' : '#e2e8f0', flexShrink: 0,
                        }}
                      />
                    )}
                  </div>
                );
              })}
            </div>
            {fixStages.currStepName && (
              <div style={{ fontSize: 12, color: '#64748b', marginTop: 4, textAlign: 'right' }}>
                当前步骤：<span style={{ color: '#c2410c', fontWeight: 600 }}>「{fixStages.currStepName}」</span>
              </div>
            )}
          </div>

          <div className="uspq-card">
            <h4 className="uspq-h">问题描述</h4>
            <div className="uspq-body">{ticket.description || '—'}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">复现步骤</h4>
            <div className="uspq-body">{bugFields.steps || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">预期结果</h4>
            <div className="uspq-body">{bugFields.expected || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">实际结果</h4>
            <div className="uspq-body">{bugFields.actual || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">缺陷信息</h4>
            <div className="uspq-tags">
              <span className="uspq-tag">严重程度：{bugFields.severity || '—'}</span>
              <span className="uspq-tag">出现频率：{bugFields.frequency || '—'}</span>
              <span className="uspq-tag uspq-tag--warn">基线缺陷（影响发布）</span>
            </div>
          </div>
        </>
      ) : isFeature ? (
        <div className="uspq-card">
          <h4 className="uspq-h">需求具体描述</h4>
          <div className="uspq-body">{ticket.description || '—'}</div>
        </div>
      ) : (
        <>
          <div className="uspq-card">
            <h4 className="uspq-h">问题描述</h4>
            <div className="uspq-body">{ticket.description || '—'}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">复现步骤</h4>
            <div className="uspq-body">{bugFields.steps || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">预期结果</h4>
            <div className="uspq-body">{bugFields.expected || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">实际结果</h4>
            <div className="uspq-body">{bugFields.actual || <span className="uspq-empty">未填写</span>}</div>
          </div>
          <div className="uspq-card">
            <h4 className="uspq-h">缺陷信息</h4>
            <div className="uspq-tags">
              <span className="uspq-tag">严重程度：{bugFields.severity || '—'}</span>
              <span className="uspq-tag">出现频率：{bugFields.frequency || '—'}</span>
              <span className="uspq-tag">优先级：{PRIORITY_DISPLAY_MAP[ticket.priority] || ticket.priority || '中'}</span>
            </div>
          </div>
        </>
      )}

      <div className="uspq-card">
        <h4 className="uspq-h">其他待补充信息</h4>
        <div className="uspq-body">{bugFields.special || <span className="uspq-empty">无</span>}</div>
      </div>

      {!isDraft && discussion}

      {isDraft && (
        <div className="uspq-card">
          {canEditDraft ? (
            <Button theme="primary" style={{ width: '100%' }} onClick={() => setDraftOpen(true)}>
              继续填写并提交
            </Button>
          ) : (
            <div className="uspq-empty">草稿仅创建人可编辑提交</div>
          )}
        </div>
      )}

      {canResolve && (
        <div className="uspq-card">
          <Button
            theme="primary"
            style={{ width: '100%' }}
            onClick={() => setResolveOpen(true)}
          >
            处理完成
          </Button>
        </div>
      )}

      <Popup visible={resolveOpen} onClose={() => setResolveOpen(false)} placement="bottom" showOverlay>
        <div className="uspq-resolve">
          <h4>结束工单</h4>
          <Textarea
            value={resolution}
            onChange={(v) => setResolution(String(v))}
            placeholder="请填写解决方式（必填）"
            maxlength={1000}
            autosize={{ minRows: 3, maxRows: 6 }}
          />
          <div className="uspq-resolve__btns">
            <Button theme="default" onClick={() => setResolveOpen(false)}>取消</Button>
            <Button theme="primary" loading={resolving} onClick={() => void handleResolve()}>
              确认解决
            </Button>
          </div>
        </div>
      </Popup>

      {draftModel && (
        <QuickTicketConfirmModal
          visible={draftOpen}
          draft={draftModel}
          onSubmit={handleDraftSubmit}
          onSaveDraft={handleDraftSave}
          onClose={() => setDraftOpen(false)}
        />
      )}
    </div>
  );
}
