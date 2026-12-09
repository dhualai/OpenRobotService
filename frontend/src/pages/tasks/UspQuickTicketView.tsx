// USP产品快速提单（Bug/需求）· 专属精简详情（ORS-1332）
//
// 入口：TaskDetailPage 发现 metadata_info.quick_intake && (usp_version || usp_version_pending)
// 时早退到这里。这类单没有协商机制，只展示提单时填写的字段 + 沟通记录。
import { useMemo, useState } from 'react';
import { Navbar, Button, Textarea, Toast, Popup } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { formatDateTime } from '@/shared/utils/url';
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
.uspq-comment { border-top: 1px solid #f1f5f9; padding: 10px 0; }
.uspq-comment:first-of-type { border-top: 0; }
.uspq-comment__meta { font-size: 12px; color: #94a3b8; margin-bottom: 4px; }
.uspq-comment__body { font-size: 14px; line-height: 1.7; color: #1f2937; white-space: pre-wrap; overflow-wrap: break-word; }
.uspq-comment-box { margin-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.uspq-resolve { padding: 18px 16px 28px; display: flex; flex-direction: column; gap: 10px; }
.uspq-resolve h4 { margin: 0; font-size: 15px; }
.uspq-resolve__btns { display: flex; gap: 10px; }
.uspq-resolve__btns > * { flex: 1; }
`;

type Participant = { username: string; name?: string | null };
type CommentItem = { id: string | number; content: string; created_by_name?: string; created_at: string };

export interface UspQuickTicketLike {
  id: string;
  title: string;
  description: string;
  status: string;
  priority: string;
  ticket_type: string;
  project_name?: string;
  project_id?: string;
  created_by_name?: string;
  assigned_to_name?: string;
  created_at: string;
  metadata_info?: Record<string, unknown>;
  participants?: Participant[];
  comments?: CommentItem[];
}

interface Props {
  ticket: UspQuickTicketLike;
  onBack: () => void;
  onRefresh: () => void;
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

export default function UspQuickTicketView({ ticket, onBack, onRefresh }: Props) {
  const meta = ticket.metadata_info || {};
  const request = useMemo(() => createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务'), []);
  const [comment, setComment] = useState('');
  const [posting, setPosting] = useState(false);
  const [resolveOpen, setResolveOpen] = useState(false);
  const [resolution, setResolution] = useState('');
  const [resolving, setResolving] = useState(false);

  const isFeature = ticket.ticket_type === 'feature';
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
  const comments = ticket.comments || [];

  const handleComment = async () => {
    const content = comment.trim();
    if (!content) return;
    setPosting(true);
    try {
      await request(`/${ticket.id}/comments`, {
        method: 'POST',
        body: JSON.stringify({ content, is_public: true }),
      });
      setComment('');
      Toast({ message: '已发送', theme: 'success' });
      onRefresh();
    } catch (e) {
      Toast({ message: `发送失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setPosting(false);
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

  const canResolve = !['resolved', 'closed', 'canceled'].includes(
    String(ticket.status || '').toLowerCase(),
  );

  return (
    <div className="uspq-page">
      <style>{CSS}</style>
      <Navbar title="工单详情" fixed leftArrow onLeftClick={onBack} />

      <div className="uspq-card">
        <div className="uspq-head">
          <span className="uspq-chip">{STATUS_DISPLAY_MAP[ticket.status?.toLowerCase()] || ticket.status}</span>
          <span className="uspq-chip uspq-chip--type">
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

      {isFeature ? (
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

      <div className="uspq-card">
        <h4 className="uspq-h">沟通记录</h4>
        {comments.length ? comments.map((c) => (
          <div className="uspq-comment" key={c.id}>
            <div className="uspq-comment__meta">{c.created_by_name || '—'} · {formatDateTime(c.created_at)}</div>
            <div className="uspq-comment__body">{c.content}</div>
          </div>
        )) : <div className="uspq-empty">暂无沟通记录</div>}
        <div className="uspq-comment-box">
          <Textarea
            value={comment}
            onChange={(v) => setComment(String(v))}
            placeholder="补充说明或回复处理人…"
            maxlength={1000}
            autosize={{ minRows: 2, maxRows: 5 }}
          />
          <Button theme="primary" size="small" loading={posting} onClick={() => void handleComment()}>
            发送
          </Button>
        </div>
      </div>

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
    </div>
  );
}
