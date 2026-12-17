import { useEffect, useMemo, useState } from 'react';
import { Toast } from 'tdesign-mobile-react';
import { getUsers, type UserItem } from '@/api/users';

interface Props {
  value: UserItem[];
  onChange: (users: UserItem[]) => void;
  placeholder?: string;
  title?: string;
  disabled?: boolean;
}

/** 多选人员（需求单「相关参与人」）。浮层用原生 fixed，避免与工单 Popup 嵌套冲突。 */
export default function MultiUserSelect({
  value,
  onChange,
  placeholder = '请选择相关参与人（可多选）',
  title = '选择相关参与人',
  disabled = false,
}: Props) {
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<UserItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [keyword, setKeyword] = useState('');

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    getUsers()
      .then((list) => setUsers(Array.isArray(list) ? list : []))
      .catch((e) => Toast({ message: `获取用户列表失败: ${e instanceof Error ? e.message : ''}`, theme: 'error' }))
      .finally(() => setLoading(false));
  }, [open]);

  const selectedIds = useMemo(() => new Set(value.map((u) => u.id)), [value]);
  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    if (!kw) return users;
    return users.filter((u) =>
      (u.name || '').toLowerCase().includes(kw)
      || (u.username || '').toLowerCase().includes(kw));
  }, [users, keyword]);

  const toggle = (user: UserItem) => {
    if (selectedIds.has(user.id)) {
      onChange(value.filter((u) => u.id !== user.id));
    } else {
      onChange([...value, user]);
    }
  };

  const display = value.length
    ? value.map((u) => u.name || u.username).join('、')
    : placeholder;

  return (
    <>
      <button
        type="button"
        className={`multi-user-select__trigger${value.length ? ' is-filled' : ''}`}
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        <span className="multi-user-select__value">{display}</span>
        <span className="multi-user-select__arrow">›</span>
      </button>

      {open && (
        <div className="multi-user-select__overlay" role="dialog" aria-modal="true">
          <div className="multi-user-select__backdrop" onClick={() => setOpen(false)} />
          <div className="multi-user-select__sheet">
            <div className="multi-user-select__head">
              <span className="multi-user-select__title">{title}</span>
              <button type="button" className="multi-user-select__done" onClick={() => setOpen(false)}>
                完成
              </button>
            </div>
            <input
              className="multi-user-select__search"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索姓名 / 账号"
            />
            <div className="multi-user-select__list">
              {loading && <div className="multi-user-select__empty">加载中…</div>}
              {!loading && !filtered.length && <div className="multi-user-select__empty">没有匹配的人员</div>}
              {!loading && filtered.map((u) => {
                const checked = selectedIds.has(u.id);
                return (
                  <button
                    key={u.id}
                    type="button"
                    className={`multi-user-select__item${checked ? ' is-checked' : ''}`}
                    onClick={() => toggle(u)}
                  >
                    <span className="multi-user-select__name">{u.name || u.username}</span>
                    <span className="multi-user-select__username">{u.username}</span>
                    <span className="multi-user-select__check">{checked ? '✓' : ''}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
