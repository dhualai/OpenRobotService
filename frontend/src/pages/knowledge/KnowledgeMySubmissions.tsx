// 我的知识投稿（ORS-1332）：查看审核状态、奖励到账、驳回原因，并可修改重提。
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Navbar } from 'tdesign-mobile-react';
import {
  fetchMyKnowledgeList,
  SUPPLEMENT_STATUS_LABEL,
  SUPPLEMENT_STATUS_TONE,
  type MyKnowledgeItem,
  type SupplementStatus,
} from '@/api/kbSupplement';

const CSS = `
.km-page { min-height: 100vh; background: #f6f7f9; padding-bottom: 96px; }
.km-wrap { padding: 12px 14px 0; }
.km-tabs { display: flex; gap: 8px; overflow-x: auto; padding-bottom: 10px; }
.km-tabs button { flex: none; border: 1px solid #e5e7eb; background: #fff; color: #475569; border-radius: 999px; padding: 6px 12px; font-size: 13px; }
.km-tabs button.on { background: #2563eb; border-color: #2563eb; color: #fff; }
.km-card { background: #fff; border-radius: 14px; padding: 14px; margin-bottom: 10px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
.km-card .t { font-size: 15px; font-weight: 600; color: #111827; line-height: 1.5; }
.km-meta { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; font-size: 11.5px; color: #475569; }
.km-meta span { background: #f1f5f9; border-radius: 5px; padding: 2px 7px; }
.km-meta .st { color: #fff; }
.km-comment { margin-top: 10px; border-radius: 8px; background: #fef2f2; color: #b91c1c; font-size: 12.5px; line-height: 1.6; padding: 8px 10px; }
.km-reward { margin-top: 10px; font-size: 13px; color: #c2410c; background: #fff7ed; border-radius: 8px; padding: 8px 10px; }
.km-actions { margin-top: 10px; display: flex; gap: 8px; }
.km-actions button { border: 1px solid #2563eb; background: #fff; color: #2563eb; border-radius: 8px; padding: 6px 12px; font-size: 13px; }
.km-empty { text-align: center; color: #9ca3af; font-size: 14px; padding: 48px 0; }
.km-more { width: 100%; border: 1px solid #e5e7eb; background: #fff; color: #475569; border-radius: 10px; padding: 10px; font-size: 13px; margin-top: 4px; }
`;

const TABS: Array<{ key: string; label: string }> = [
  { key: '', label: '全部' },
  { key: 'submitted', label: '待审核' },
  { key: 'reviewing', label: '审核中' },
  { key: 'approved', label: '已通过' },
  { key: 'rejected', label: '已驳回' },
];

function rewardText(item: MyKnowledgeItem): string {
  if (item.reward?.amount) {
    const map: Record<string, string> = {
      pending_audit: '奖励审核中',
      pending: '奖励待发放',
      withdrawing: '发放中',
      success: '奖励已到账',
      rejected: '奖励未通过',
      expired: '奖励已过期',
    };
    return `${map[item.reward.status] || '奖励处理中'} · ¥${(item.reward.amount / 100).toFixed(2)}`;
  }
  if (item.status === 'approved' && item.reward_cents) {
    return `奖励 ¥${(item.reward_cents / 100).toFixed(2)} 待发放`;
  }
  return '';
}

export default function KnowledgeMySubmissions() {
  const nav = useNavigate();
  const [status, setStatus] = useState('');
  const [items, setItems] = useState<MyKnowledgeItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async (nextPage: number) => {
    setLoading(true);
    try {
      const data = await fetchMyKnowledgeList({ status: status || undefined, page: nextPage, page_size: 20 });
      setItems((prev) => (nextPage === 1 ? data.items : [...prev, ...data.items]));
      setTotal(data.total);
      setPage(nextPage);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => { void load(1); }, [load]);

  return (
    <div className="km-page">
      <style>{CSS}</style>
      <Navbar title="我的知识投稿" leftArrow onLeftClick={() => nav('/call')} fixed />
      <div style={{ height: 56 }} />
      <div className="km-wrap">
        <div className="km-tabs">
          {TABS.map((tab) => (
            <button key={tab.key} type="button" className={status === tab.key ? 'on' : ''} onClick={() => setStatus(tab.key)}>
              {tab.label}
            </button>
          ))}
        </div>
        {!loading && !items.length && (
          <div className="km-empty">
            还没有投稿
            <div style={{ marginTop: 12 }}>
              <button type="button" className="km-actions" style={{ border: 0, background: 'transparent', color: '#2563eb', fontSize: 14 }} onClick={() => nav('/knowledge/contribute')}>
                去补充一条 →
              </button>
            </div>
          </div>
        )}
        {items.map((item) => {
          const editable = item.status === 'submitted' || item.status === 'rejected';
          const reward = rewardText(item);
          return (
            <div key={item.id} className="km-card">
              <div className="t">{item.title}</div>
              <div className="km-meta">
                <span className="st" style={{ background: SUPPLEMENT_STATUS_TONE[item.status as SupplementStatus] }}>
                  {SUPPLEMENT_STATUS_LABEL[item.status as SupplementStatus] || item.status}
                </span>
                {item.usp_version && <span>USP v{item.usp_version}</span>}
                {item.created_at && <span>{item.created_at.slice(0, 10)}</span>}
              </div>
              {item.review_comment && <div className="km-comment">驳回原因：{item.review_comment}</div>}
              {reward && <div className="km-reward">{reward}</div>}
              {editable && (
                <div className="km-actions">
                  <button type="button" onClick={() => nav(`/knowledge/contribute?edit=${encodeURIComponent(item.id)}`)}>
                    {item.status === 'rejected' ? '修改重提' : '修改内容'}
                  </button>
                </div>
              )}
            </div>
          );
        })}
        {items.length < total && (
          <button type="button" className="km-more" disabled={loading} onClick={() => void load(page + 1)}>
            {loading ? '加载中…' : '加载更多'}
          </button>
        )}
      </div>
    </div>
  );
}
