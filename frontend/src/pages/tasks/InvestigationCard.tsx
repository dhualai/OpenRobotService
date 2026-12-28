import { useState } from 'react';
import { ChevronDown, ListChecks, RefreshCw, PencilLine } from 'lucide-react';
import dayjs from 'dayjs';
import { ApiError, createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import './InvestigationCard.css';

const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
type Snapshot = {
  summary: Record<string, string[]>;
  pending: string[];
  reported: string[];
  actions: string[];
  applied: boolean;
  correction: { note: string | null; author: string | null; updated_at: string | null; revision: number };
};

function Sections({ data }: { data: Snapshot }) {
  const s = data.summary;
  const groups: [string, string[] | undefined][] = [
    ['当前判断', s.current_judgment], ['排查目标', s.goal],
    ['排除判断与反证', s.exclusions],
    ['待核前提', data.pending], ['已收到反馈', data.reported],
    ['近期建议', data.actions], ['讨论中记录的事实', s.confirmed_facts],
    ['关键标识', s.key_identifiers], ['历史排除判断 · 需复核', s.ruled_out],
    ['尝试未果', s.failed_attempts], ['待办', s.open_next_steps],
    ['未决问题', s.open_questions], ['已纠正的判断', s.corrected],
  ];
  if (!groups.some(([, items]) => items?.length)) {
    return <p className="investigation__hint">暂无排查记录。可以先补充现场情况，供 U 老师下次排查参考。</p>;
  }
  return <dl>{groups.map(([name, items]) => items?.length ? (
    <div key={name}><dt>{name}</dt><dd>{items.map((line, i) => <p key={i}>{line}</p>)}</dd></div>
  ) : null)}</dl>;
}

export default function InvestigationCard({ taskId }: { taskId: string | number }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Snapshot>();
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const path = `/${taskId}/investigation`;
  const note = data?.correction.note || '';

  async function load() {
    setBusy(true);
    setError('');
    try {
      setData(await request<Snapshot>(path, { skipCache: true }));
      setConflict(false);
      setWithdrawing(false);
    } catch (e) {
      if (e instanceof ApiError && e.statusCode === 403) setData(undefined);
      setError(e instanceof Error ? e.message : '排查状态加载失败');
    } finally {
      setBusy(false);
    }
  }

  async function save(value: string) {
    if (!data || busy || conflict) return;
    setBusy(true);
    setError('');
    try {
      const result = await request<Snapshot>(path, {
        method: 'PUT', body: JSON.stringify({ revision: data.correction.revision, note: value.trim() }),
      });
      setData(result);
      setDraft(null);
      setWithdrawing(false);
    } catch (e) {
      if (e instanceof ApiError && e.statusCode === 409) {
        setConflict(true);
        setWithdrawing(false);
        setError('其他工程师已更新纠正。请刷新并核对最新内容，当前草稿会保留。');
      } else {
        if (e instanceof ApiError && e.statusCode === 403) setData(undefined);
        setError(e instanceof Error ? e.message : '纠正保存失败');
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="detail-card investigation">
      <button type="button" className="investigation__toggle" aria-expanded={open} onClick={() => {
        if (!open && !busy && draft === null) void load();
        setOpen(!open);
      }}>
        <ListChecks size={17} />U 老师排查状态
        {note && <small>{data?.applied ? '已带入排查' : '下次排查生效'}</small>}
        <ChevronDown size={16} style={{ transform: open ? 'rotate(180deg)' : undefined }} />
      </button>
      {open && <>
        <div className="investigation__bar">
          <span>{busy ? '正在更新…' : '仅本工单 · 最近一次排查与讨论摘要'}</span>
          <button type="button" disabled={busy} onClick={load}><RefreshCw size={13} />刷新</button>
        </div>
        {error && <p role="alert">{error}</p>}
        {data && <>
          {note && <div className="investigation__note">
            <strong>工程师纠正</strong>
            <p>{note}</p>
            <small>{data.correction.author} · {dayjs(data.correction.updated_at).format('YYYY-MM-DD HH:mm')}</small>
          </div>}
          {draft !== null ? (
            <form onSubmit={e => { e.preventDefault(); if (draft.trim()) void save(draft); }}>
              <label htmlFor="investigation-note">纠正说明</label>
              <textarea id="investigation-note" maxLength={600} rows={4} value={draft}
                placeholder="哪项判断有误？实际观察到了什么？还有哪些前提需要核实？"
                onChange={e => setDraft(e.target.value)} disabled={busy} />
              <p className="investigation__hint">保存后替换本工单的纠正说明。内容会提供给 U 老师，可能影响公开回复。请勿填写敏感信息。</p>
              <div className="investigation__actions">
                <small>{draft.length}/600</small>
                <button type="button" disabled={busy} onClick={() => setDraft(null)}>取消</button>
                <button className="primary" disabled={busy || conflict || !draft.trim() || draft.trim() === note}>保存纠正</button>
              </div>
            </form>
          ) : withdrawing ? (
            <div className="investigation__actions">
              <span>撤回后下次排查不再引用这条纠正。</span>
              <button type="button" disabled={busy} onClick={() => setWithdrawing(false)}>取消</button>
              <button type="button" disabled={busy || conflict} onClick={() => save('')}>确认撤回</button>
            </div>
          ) : (
            <div className="investigation__actions">
              {note && <button type="button" disabled={busy || conflict} onClick={() => setWithdrawing(true)}>撤回</button>}
              <button type="button" disabled={busy || conflict} onClick={() => setDraft(note)}>
                <PencilLine size={14} />{note ? '编辑纠正' : '纠正排查状态'}
              </button>
            </div>
          )}
          <Sections data={data} />
        </>}
      </>}
    </section>
  );
}
