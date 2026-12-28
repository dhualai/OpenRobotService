// 「提补充工单」弹层（ORS-1237）：两种接单方式——指定接单人 / 走自动派单。
// 知识点自带，不用填别的；权限由后端把关（仅知识库管理员），前端按 list/detail 的 me.can_ticket 显隐入口。
import { useEffect, useMemo, useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';

import { createSupplementTicket, fetchAssignableUsers, type SimpleUser } from '@/api/kbSupplement';

const CSS = `
.stp-box { background: #fff; border-radius: 14px 14px 0 0; max-height: 88vh; display: flex; flex-direction: column; }
/* 内容区独立滚动：指定接单人的列表再长也不会把底部按钮挤出屏幕 */
.stp-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 14px 16px 4px; -webkit-overflow-scrolling: touch; }
/* 底部按钮固定（不随内容滚动），含 iPhone 安全区 */
.stp-footer { flex-shrink: 0; padding: 10px 16px calc(16px + env(safe-area-inset-bottom)); border-top: 1px solid #f1f5f9; background: #fff; }
.stp-title { font-size: 16px; font-weight: 700; color: #111827; margin-bottom: 4px; }
.stp-sub { font-size: 12.5px; color: #6b7280; margin-bottom: 10px; }
.stp-modes { display: flex; gap: 8px; margin-bottom: 10px; }
.stp-mode { flex: 1; text-align: center; border: 1px solid #e5e7eb; border-radius: 10px; padding: 9px 8px; font-size: 13.5px; color: #374151; background: #fff; cursor: pointer; }
.stp-mode.on { border-color: #2563eb; background: #eff6ff; color: #1d4ed8; font-weight: 600; }
.stp-reward-label { font-size: 13px; color: #374151; font-weight: 600; margin: 2px 0 8px; }
.stp-rewards { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.stp-reward { border: 1px solid #e5e7eb; border-radius: 999px; padding: 7px 12px; font-size: 13px; color: #374151; background: #fff; cursor: pointer; }
.stp-reward.on { border-color: #f59e0b; background: #fffbeb; color: #b45309; font-weight: 600; }
.stp-reward-input { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 8px 12px; font-size: 14px; outline: none; margin-bottom: 10px; }
.stp-hint { font-size: 12.5px; color: #6b7280; line-height: 1.7; background: #f8fafc; border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; }
.stp-search { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 9px 12px; font-size: 14px; outline: none; }
.stp-list { margin: 10px 0 12px; }
.stp-item { display: flex; align-items: center; justify-content: space-between; padding: 10px 8px; border-radius: 10px; cursor: pointer; }
.stp-item:active { background: #f8fafc; }
.stp-item.on { background: #eff6ff; }
.stp-item .n { font-size: 14.5px; color: #111827; }
.stp-item .d { font-size: 12px; color: #9ca3af; }
.stp-ok { width: 100%; border: none; border-radius: 12px; padding: 12px; font-size: 15px; font-weight: 600; color: #fff; background: #2563eb; }
.stp-ok:disabled { background: #cbd5e1; }
`;

type Mode = 'manual' | 'auto';

const DEADLINE_DAYS = 30;

/** Date → datetime-local 输入框值（本地时区，精确到分钟） */
function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 默认截止时间：30 天后 18:00（本地时间），可按接单人时间调整 */
function defaultDeadline(): string {
  const d = new Date();
  d.setDate(d.getDate() + DEADLINE_DAYS);
  d.setHours(18, 0, 0, 0);
  return toLocalInput(d);
}

export default function SupplementTicketPopup(props: {
  visible: boolean;
  questionId: string;
  questionTitle?: string;
  onClose: () => void;
  onDone: (info: { ticket_no: number; assignee_name: string }) => void;
}) {
  const { visible, questionId, questionTitle, onClose, onDone } = props;
  const [mode, setMode] = useState<Mode>('manual');
  const [users, setUsers] = useState<SimpleUser[]>([]);
  const [kw, setKw] = useState('');
  const [picked, setPicked] = useState<SimpleUser | null>(null);
  const [busy, setBusy] = useState(false);
  // 奖励（分）：审核通过后发给接单人；默认中等（5 元）
  const [rewardCents, setRewardCents] = useState(500);
  const [customReward, setCustomReward] = useState(false);
  const [customYuan, setCustomYuan] = useState('');
  // 截止时间（本地 datetime-local）：默认 30 天后，提单人可按接单人时间调整
  const [deadlineLocal, setDeadlineLocal] = useState('');

  useEffect(() => {
    if (!visible) return;
    setMode('manual');
    setKw('');
    setPicked(null);
    setRewardCents(500);
    setCustomReward(false);
    setCustomYuan('');
    setDeadlineLocal(defaultDeadline());
    void fetchAssignableUsers().then(setUsers);
  }, [visible]);

  const list = useMemo(() => {
    const k = kw.trim().toLowerCase();
    return users
      .filter((u) => (u.name || u.username || '').trim())
      .filter((u) => !k || `${u.name || ''}${u.username || ''}${u.department || ''}`.toLowerCase().includes(k))
      .slice(0, 200);
  }, [users, kw]);

  // 自定义时按「元」换算成分；上限 500 元
  const effectiveReward = customReward
    ? Math.round((Number(customYuan) || 0) * 100)
    : rewardCents;
  const rewardValid = effectiveReward >= 0 && effectiveReward <= 50000;
  const deadlineValid = !deadlineLocal || new Date(deadlineLocal).getTime() > Date.now();
  const canSubmit = !busy && rewardValid && deadlineValid && (mode === 'auto' || !!picked);

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    try {
      // datetime-local 是本地时间：转 UTC ISO 再交给后端（系统入库口径为 UTC）
      const deadlineAt = deadlineLocal ? new Date(deadlineLocal).toISOString() : undefined;
      const r = await createSupplementTicket(
        questionId, mode === 'manual' ? (picked?.id || '') : '', effectiveReward, deadlineAt,
      );
      const who = r.assign_mode === 'auto' || (!r.assignee_name && mode === 'auto')
        ? '等待系统自动派单'
        : `指派给 ${r.assignee_name}`;
      const money = effectiveReward > 0 ? `，奖励 ¥${(effectiveReward / 100).toFixed(2)}` : '';
      Toast({
        message: r.created
          ? `已生成知识补充 #${r.ticket_no}，${who}${money}`
          : `这条已有在途工单（知识补充 #${r.ticket_no}），未重复创建`,
        theme: 'success',
      });
      onDone({ ticket_no: r.ticket_no, assignee_name: r.assignee_name });
    } catch (e) {
      Toast({ message: e instanceof Error ? e.message : '提工单失败', theme: 'error' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Popup visible={visible} placement="bottom" onVisibleChange={(v) => { if (!v) onClose(); }}>
      <div className="stp-box">
        <style>{CSS}</style>
        <div className="stp-scroll">
        <div className="stp-title">提补充工单</div>
        <div className="stp-sub">
          {questionTitle ? `知识点：${questionTitle}` : '选择接单方式、截止时间与奖励'}
        </div>

        <div className="stp-modes">
          <button type="button" className={`stp-mode${mode === 'manual' ? ' on' : ''}`} onClick={() => setMode('manual')}>
            指定接单人
          </button>
          <button type="button" className={`stp-mode${mode === 'auto' ? ' on' : ''}`} onClick={() => setMode('auto')}>
            自动派单
          </button>
        </div>

        <div className="stp-reward-label">完成后奖励接单人</div>
        <div className="stp-rewards">
          {[
            { c: 200, t: '小知识点 ¥2' },
            { c: 500, t: '中等知识点 ¥5' },
            { c: 1000, t: '大知识点 ¥10' },
          ].map((o) => (
            <button
              key={o.c}
              type="button"
              className={`stp-reward${!customReward && rewardCents === o.c ? ' on' : ''}`}
              onClick={() => { setCustomReward(false); setRewardCents(o.c); }}
            >
              {o.t}
            </button>
          ))}
          <button
            type="button"
            className={`stp-reward${customReward ? ' on' : ''}`}
            onClick={() => setCustomReward(true)}
          >
            自定义
          </button>
        </div>
        {customReward && (
          <input
            className="stp-reward-input"
            type="number"
            inputMode="decimal"
            min={0}
            max={500}
            placeholder="输入奖励金额（元），如 8"
            value={customYuan}
            onChange={(e) => setCustomYuan(e.target.value)}
          />
        )}
        {!rewardValid && (
          <div style={{ color: '#dc2626', fontSize: 12, marginBottom: 8 }}>奖励金额需在 0~500 元之间</div>
        )}

        <div className="stp-reward-label" style={{ marginTop: 12 }}>截止时间</div>
        <input
          className="stp-reward-input"
          type="datetime-local"
          value={deadlineLocal}
          min={toLocalInput(new Date())}
          onChange={(e) => setDeadlineLocal(e.target.value)}
        />
        {!deadlineValid && (
          <div style={{ color: '#dc2626', fontSize: 12, marginBottom: 8 }}>截止时间必须晚于当前时间</div>
        )}

        {mode === 'auto' ? (
          <div className="stp-hint">
            交给系统按派单规则自动选人：建单为「待处理」，派到后接单人在「系统任务」里补充答案。
            截止时间按上方设置。
          </div>
        ) : (
          <>
            <input className="stp-search" placeholder="搜索姓名 / 用户名 / 部门" value={kw} onChange={(e) => setKw(e.target.value)} />
            <div className="stp-list">
              {!users.length && <div style={{ textAlign: 'center', color: '#9ca3af', fontSize: 13, padding: '20px 0' }}>加载中或无可用人员</div>}
              {list.map((u) => (
                <div key={u.id} className={`stp-item${picked?.id === u.id ? ' on' : ''}`} onClick={() => setPicked(u)}>
                  <span className="n">{u.name || u.username}</span>
                  <span className="d">{u.department || ''}</span>
                </div>
              ))}
            </div>
          </>
        )}

        </div>
        <div className="stp-footer">
        <button className="stp-ok" disabled={!canSubmit} onClick={() => void submit()}>
          {busy
            ? '提交中…'
            : mode === 'auto'
              ? '确认自动派单'
              : picked
                ? `确认指派给 ${picked.name || picked.username}`
                : '请选择接单人'}
        </button>
        </div>
      </div>
    </Popup>
  );
}
