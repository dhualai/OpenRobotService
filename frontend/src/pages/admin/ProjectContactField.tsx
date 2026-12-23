import { useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import { fetchUspMemberOptions, type UspMemberOption } from '@/api/usp';
import { MacPencil } from '@/shared/components/macaronIcons';

export default function ProjectContactField({ name, onSelect, showLabel = true }: {
  name?: string | null;
  onSelect: (member: UspMemberOption) => Promise<void>;
  showLabel?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [members, setMembers] = useState<UspMemberOption[]>([]);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error' | 'saving'>('loading');

  const startEditing = async () => {
    setEditing(true);
    setStatus('loading');
    try {
      const { items } = await fetchUspMemberOptions();
      setMembers(items);
      setStatus('ready');
    } catch {
      setStatus('error');
    }
  };

  const selectContact = async (id: string) => {
    const member = members.find((option) => option.id === id);
    if (!member) return;
    setStatus('saving');
    try {
      await onSelect(member);
      setEditing(false);
    } catch (error) {
      Toast({ message: `保存失败: ${error instanceof Error ? error.message : ''}`, theme: 'error' });
    } finally {
      setStatus('ready');
    }
  };

  const placeholder = {
    loading: '正在加载人员…',
    ready: members.length ? (name ? `当前：${name}` : '请选择项目对接人') : '暂无可选人员',
    error: '人员加载失败',
    saving: '正在保存…',
  }[status];

  return (
    <div className="mac-ov-cell">
      {showLabel && <div className="mac-ov-cell__label">项目对接人</div>}
      {editing ? (
        <div className="mac-ov-contact-picker">
          <select aria-label="项目对接人" value="" disabled={status !== 'ready' || !members.length}
            onChange={(event) => selectContact(event.target.value)}>
            <option value="" disabled>{placeholder}</option>
            {members.map((member) => (
              <option key={member.id} value={member.id}>{member.name === member.username ? member.name : `${member.name}（${member.username}）`}</option>
            ))}
          </select>
          <button type="button" className="mac-ov-cell__value" disabled={status === 'saving' || status === 'loading'} onClick={() => setEditing(false)}>取消</button>
        </div>
      ) : (
        <button type="button" aria-label="编辑项目对接人" className={`mac-ov-cell__value${name ? '' : ' is-empty'}`} onClick={startEditing}>
          <span>{name || '未指定'}</span>
          <span className="mac-ov-pencil"><MacPencil size={13} /></span>
        </button>
      )}
    </div>
  );
}
