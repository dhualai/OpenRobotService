// 「提补充工单」弹层：只需选接单人（知识点自带），确认后生成补充工单。
// 权限由后端把关（仅知识库管理员），前端按 list/detail 返回的 me.can_ticket 显隐入口。
import { useEffect, useMemo, useState } from 'react';
import { Popup, Toast } from 'tdesign-mobile-react';

import { createSupplementTicket, fetchAssignableUsers, type SimpleUser } from '@/api/kbSupplement';

const CSS = `
.stp-box { padding: 14px 16px 20px; background: #fff; border-radius: 14px 14px 0 0; }
.stp-title { font-size: 16px; font-weight: 700; color: #111827; margin-bottom: 4px; }
.stp-sub { font-size: 12.5px; color: #6b7280; margin-bottom: 10px; }
.stp-search { width: 100%; box-sizing: border-box; border: 1px solid #e5e7eb; border-radius: 10px; padding: 9px 12px; font-size: 14px; outline: none; }
.stp-list { max-height: 46vh; overflow-y: auto; margin: 10px 0 12px; }
.stp-item { display: flex; align-items: center; justify-content: space-between; padding: 10px 8px; border-radius: 10px; cursor: pointer; }
.stp-item:active { background: #f8fafc; }
.stp-item.on { background: #eff6ff; }
.stp-item .n { font-size: 14.5px; color: #111827; }
.stp-item .d { font-size: 12px; color: #9ca3af; }
.stp-ok { width: 100%; border: none; border-radius: 12px; padding: 12px; font-size: 15px; font-weight: 600; color: #fff; background: #2563eb; }
.stp-ok:disabled { background: #cbd5e1; }
`;

export default function SupplementTicketPopup(props: {
  visible: boolean;
  questionId: string;
  questionTitle?: string;
  onClose: () => void;
  onDone: (info: { ticket_no: number; assignee_name: string }) => void;
}) {
  const { visible, questionId, questionTitle, onClose, onDone } = props;
  const [users, setUsers] = useState<SimpleUser[]>([]);
  const [kw, setKw] = useState('');
  const [picked, setPicked] = useState<SimpleUser | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!visible) return;
    setKw('');
    setPicked(null);
    void fetchAssignableUsers().then(setUsers);
  }, [visible]);

  const list = useMemo(() => {
    const k = kw.trim().toLowerCase();
    return users
      .filter((u) => (u.name || u.username || '').trim())
      .filter((u) => !k || `${u.name || ''}${u.username || ''}${u.department || ''}`.toLowerCase().includes(k))
      .slice(0, 200);
  }, [users, kw]);

  const submit = async () => {
    if (!picked || busy) return;
    setBusy(true);
    try {
      const r = await createSupplementTicket(questionId, picked.id);
      Toast({
        message: r.created
          ? `已生成知识补充 #${r.ticket_no}，指派给 ${r.assignee_name}`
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
        <div className="stp-title">提补充工单</div>
        <div className="stp-sub">{questionTitle ? `知识点：${questionTitle}` : '选择接单人，截止时间自动设为 7 天后'}</div>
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
        <button className="stp-ok" disabled={!picked || busy} onClick={() => void submit()}>
          {busy ? '提交中…' : picked ? `确认指派给 ${picked.name || picked.username}` : '请选择接单人'}
        </button>
      </div>
    </Popup>
  );
}
