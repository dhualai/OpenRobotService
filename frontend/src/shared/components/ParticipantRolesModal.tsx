// 业务角色参与人设置弹窗
// - 默认角色：产品经理 / 开发 / 测试 / 关注（不可删除）
// - 支持自定义角色（可添加 / 删除）
// - 每行一个角色，多选用户；同一用户可同时拥有多个角色
import { useEffect, useMemo, useRef, useState } from 'react';
import { Popup, Toast, Loading } from 'tdesign-mobile-react';
import { putParticipantRoles, DEFAULT_PARTICIPANT_ROLES } from '@/api/ticket';
import { TASK_ROLE_FROM_USP_ROLES } from '@/api/usp';
import { getUsers, type UserItem } from '@/api/users';

interface Props {
  visible: boolean;
  taskId: number | string;
  /** 初始角色映射（username 数组）。未传则后端 DEFAULT_PARTICIPANT_ROLES 全空。 */
  initialRoles?: Record<string, string[]>;
  /** 弹窗标题，默认「设置业务角色参与人」；评审场景传「设置参与评审人员」 */
  title?: string;
  /** 保存成功后的 toast 文案，默认「参与人已更新」 */
  saveToast?: string;
  /** 保存时额外附带的 body 字段（如评审场景 { notify_override: '有需求待你参与评审' }） */
  extraBodyProps?: Record<string, unknown>;
  onClose: () => void;
  onSaved?: (roles: Record<string, string[]>) => void;
}

/** 未设置角色行数据（内部态 → { role, usernames[] }） */
interface RoleRow {
  role: string;
  usernames: string[];
  /** 是否默认角色（默认角色不可删除） */
  isDefault: boolean;
}

// 模块级用户缓存，减少重复请求
let usersCache: UserItem[] | null = null;
let usersCacheTs = 0;

/** 从 username 反查 name；找不到则回退 username 本身 */
function displayName(u: UserItem[] | undefined, username: string): string {
  if (!u) return username;
  const hit = u.find((x) => (x.username || '') === username);
  return hit?.name || hit?.username || username;
}

export default function ParticipantRolesModal({
  visible,
  taskId,
  initialRoles,
  title = '设置业务角色参与人',
  saveToast = '参与人已更新',
  extraBodyProps,
  onClose,
  onSaved,
}: Props) {
  const [rows, setRows] = useState<RoleRow[]>([]);
  const [users, setUsers] = useState<UserItem[]>(usersCache || []);
  const [usersLoading, setUsersLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  // 搜索下拉状态
  const [pickerRowIdx, setPickerRowIdx] = useState<number | null>(null);
  const [keyword, setKeyword] = useState('');
  const keywordRef = useRef<HTMLInputElement | null>(null);

  // 新增自定义角色输入
  const [newRoleName, setNewRoleName] = useState('');

  /** 打开时：用 initialRoles 初始化 rows，保证默认角色占位 */
  useEffect(() => {
    if (!visible) return;
    const initial: Record<string, string[]> = initialRoles ? { ...initialRoles } : {};
    // 保证默认角色 key 存在
    DEFAULT_PARTICIPANT_ROLES.forEach((r) => {
      if (!(r in initial)) initial[r] = [];
    });
    const built: RoleRow[] = [];
    DEFAULT_PARTICIPANT_ROLES.forEach((r) => {
      built.push({ role: r, usernames: initial[r] ?? [], isDefault: true });
    });
    Object.keys(initial).forEach((r) => {
      if (!DEFAULT_PARTICIPANT_ROLES.includes(r)) {
        built.push({ role: r, usernames: initial[r] ?? [], isDefault: false });
      }
    });
    setRows(built);
  }, [visible, initialRoles]);

  /** 打开时拉用户列表（带缓存） */
  useEffect(() => {
    if (!visible || users.length > 0) return;
    const load = async () => {
      const now = Date.now();
      if (usersCache && now - usersCacheTs < 5 * 60 * 1000) {
        setUsers(usersCache);
        return;
      }
      setUsersLoading(true);
      try {
        const list = await getUsers();
        usersCache = list;
        usersCacheTs = Date.now();
        setUsers(list);
      } catch {
        Toast({ message: '获取用户列表失败', theme: 'error' });
      } finally {
        setUsersLoading(false);
      }
    };
    load();
  }, [visible, users.length]);

  /** 聚焦搜索框 */
  useEffect(() => {
    if (pickerRowIdx !== null && keywordRef.current) {
      // 下一帧聚焦（Popup 动画后）
      const id = requestAnimationFrame(() => keywordRef.current?.focus());
      return () => cancelAnimationFrame(id);
    }
  }, [pickerRowIdx]);

  /** 搜索过滤 */
  const filteredUsers = useMemo(() => {
    if (pickerRowIdx === null) return [];
    const row = rows[pickerRowIdx];
    if (!row) return [];
    const kw = keyword.trim().toLowerCase();
    const picked = new Set(row.usernames);
    const list = kw
      ? users.filter(
          (u) =>
            (u.name || '').toLowerCase().includes(kw) ||
            (u.username || '').toLowerCase().includes(kw),
        )
      : users;
    // 已在本角色里的排在后面或标记（这里简单过滤掉已选，保持体验清爽）
    return list.filter((u) => !picked.has(u.username));
  }, [pickerRowIdx, rows, users, keyword]);

  /** 从某行移除一个 username */
  const removeUser = (rowIdx: number, username: string) => {
    setRows((prev) =>
      prev.map((r, i) =>
        i === rowIdx ? { ...r, usernames: r.usernames.filter((u) => u !== username) } : r,
      ),
    );
  };

  /** 给某行加一个 username */
  const addUser = (rowIdx: number, username: string) => {
    setRows((prev) =>
      prev.map((r, i) => {
        if (i !== rowIdx) return r;
        if (r.usernames.includes(username)) return r;
        return { ...r, usernames: [...r.usernames, username] };
      }),
    );
    setPickerRowIdx(null);
    setKeyword('');
  };

  /** 删除自定义角色行 */
  const removeRole = (rowIdx: number) => {
    setRows((prev) => prev.filter((_, i) => i !== rowIdx));
  };

  /** 新增自定义角色 */
  const addRole = () => {
    const name = newRoleName.trim();
    if (!name) return;
    if (rows.some((r) => r.role === name)) {
      Toast({ message: '该角色已存在', theme: 'warning' });
      return;
    }
    setRows((prev) => [...prev, { role: name, usernames: [], isDefault: false }]);
    setNewRoleName('');
  };

  /** 保存：全量 replace */
  const handleSave = async () => {
    setSaving(true);
    try {
      const rolesMap: Record<string, string[]> = {};
      rows.forEach((r) => {
        const clean = r.role.trim();
        if (!clean) return;
        // 去重 username
        rolesMap[clean] = Array.from(new Set(r.usernames));
      });
      const body: Record<string, unknown> = { roles: rolesMap, ...extraBodyProps };
      const result = await putParticipantRoles(taskId, rolesMap, body);
      Toast({ message: saveToast, theme: 'success' });
      onSaved?.(result);
      onClose();
    } catch (e) {
      Toast({
        message: `保存失败: ${e instanceof Error ? e.message : ''}`,
        theme: 'error',
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Popup
      visible={visible}
      placement="bottom"
      onVisibleChange={(v) => {
        if (!v) {
          setPickerRowIdx(null);
          setKeyword('');
          onClose();
        }
      }}
      style={{ borderRadius: '16px 16px 0 0', maxHeight: '85vh', overflow: 'hidden' }}
    >
      <div
        style={{
          padding: '16px 16px 24px',
          display: 'flex',
          flexDirection: 'column',
          gap: 12,
          height: '85vh',
          overflow: 'hidden',
          boxSizing: 'border-box',
        }}
      >
        {/* Header */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            marginBottom: 4,
          }}
        >
          <h3 style={{ margin: 0, fontSize: 17, fontWeight: 600 }}>{title}</h3>
          <button
            type="button"
            onClick={onClose}
            style={{
              border: 'none',
              background: 'transparent',
              fontSize: 20,
              cursor: 'pointer',
              color: 'var(--muted-foreground)',
            }}
          >
            ✕
          </button>
        </div>
        <p
          style={{
            margin: 0,
            fontSize: 12,
            color: 'var(--muted-foreground)',
            lineHeight: 1.5,
          }}
        >
          每个角色可多选用户，同一用户可同时拥有多个角色。默认角色不可删除。
        </p>

        {/* 角色行列表 */}
        <div
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
            paddingRight: 4,
            marginTop: 8,
            WebkitOverflowScrolling: 'touch',
          }}
        >
          {rows.map((row, idx) => (
            <div
              key={row.role}
              style={{
                border: '1px solid var(--border)',
                borderRadius: 10,
                padding: '10px 12px',
                background: 'var(--secondary)',
              }}
            >
              {/* 角色名 */}
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  marginBottom: 8,
                }}
              >
                <span
                  style={{
                    fontSize: 13,
                    fontWeight: 600,
                    color: 'var(--foreground)',
                  }}
                >
                  {row.role}
                  {row.isDefault && (
                    <>
                      <span
                        style={{
                          marginLeft: 6,
                          fontSize: 10,
                          fontWeight: 500,
                          color: 'var(--muted-foreground)',
                        }}
                      >
                        默认
                      </span>
                      {TASK_ROLE_FROM_USP_ROLES[row.role] && (
                        <span
                          style={{
                            marginLeft: 6,
                            fontSize: 10,
                            fontWeight: 500,
                            color: '#3d8fb6',
                          }}
                          title={`来自 USP 的 ${TASK_ROLE_FROM_USP_ROLES[row.role].join(' / ')} 角色`}
                        >
                          USP·{TASK_ROLE_FROM_USP_ROLES[row.role].join('/')}
                        </span>
                      )}
                    </>
                  )}
                </span>
                {!row.isDefault && (
                  <button
                    type="button"
                    onClick={() => removeRole(idx)}
                    style={{
                      border: 'none',
                      background: 'transparent',
                      color: 'var(--destructive, #ef4444)',
                      fontSize: 12,
                      cursor: 'pointer',
                      padding: 0,
                    }}
                  >
                    删除角色
                  </button>
                )}
              </div>

              {/* 已选用户 Tag */}
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
                {row.usernames.map((uname) => (
                  <span
                    key={uname}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 4,
                      background: 'var(--background)',
                      border: '1px solid var(--border)',
                      borderRadius: 999,
                      padding: '2px 8px',
                      fontSize: 12,
                      color: 'var(--foreground)',
                    }}
                  >
                    {displayName(users, uname)}
                    <button
                      type="button"
                      onClick={() => removeUser(idx, uname)}
                      style={{
                        border: 'none',
                        background: 'transparent',
                        color: 'var(--muted-foreground)',
                        cursor: 'pointer',
                        fontSize: 14,
                        lineHeight: 1,
                        padding: 0,
                      }}
                      aria-label={`移除 ${uname}`}
                    >
                      ×
                    </button>
                  </span>
                ))}
                {row.usernames.length === 0 && (
                  <span style={{ fontSize: 12, color: 'var(--muted-foreground)' }}>
                    暂未设置
                  </span>
                )}
              </div>

              {/* 添加用户按钮 */}
              <button
                type="button"
                onClick={() => {
                  setPickerRowIdx(idx);
                  setKeyword('');
                }}
                style={{
                  border: '1px dashed var(--border)',
                  background: 'transparent',
                  borderRadius: 999,
                  padding: '4px 12px',
                  fontSize: 12,
                  color: 'var(--blue-2)',
                  cursor: 'pointer',
                }}
              >
                + 添加用户
              </button>
            </div>
          ))}

          {/* 新增自定义角色行 */}
          <div
            style={{
              display: 'flex',
              gap: 8,
              alignItems: 'center',
              padding: '8px 0',
              borderTop: '1px solid var(--border)',
              marginTop: 4,
            }}
          >
            <input
              className="tasks-search"
              placeholder="自定义角色名（如「评审人」「协作方」）"
              value={newRoleName}
              onChange={(e) => setNewRoleName(e.target.value)}
              maxLength={16}
              onKeyDown={(e) => {
                if (e.key === 'Enter') addRole();
              }}
              style={{
                flex: 1,
                padding: '6px 10px',
                border: '1px solid var(--border)',
                borderRadius: 8,
                fontSize: 13,
                background: 'var(--background)',
              }}
            />
            <button
              type="button"
              onClick={addRole}
              disabled={!newRoleName.trim()}
              style={{
                padding: '6px 14px',
                border: 'none',
                borderRadius: 8,
                background: 'var(--blue-2)',
                color: '#fff',
                fontSize: 13,
                cursor: 'pointer',
                opacity: newRoleName.trim() ? 1 : 0.5,
              }}
            >
              添加角色
            </button>
          </div>
        </div>

        {/* Footer 保存按钮 */}
        <div
          style={{
            display: 'flex',
            gap: 10,
            marginTop: 8,
            paddingTop: 12,
            borderTop: '1px solid var(--border)',
          }}
        >
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            style={{
              flex: 1,
              padding: '10px 0',
              border: '1px solid var(--border)',
              borderRadius: 8,
              background: 'transparent',
              fontSize: 14,
              color: 'var(--foreground)',
              cursor: saving ? 'not-allowed' : 'pointer',
            }}
          >
            取消
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={saving}
            style={{
              flex: 1,
              padding: '10px 0',
              border: 'none',
              borderRadius: 8,
              background: 'var(--blue-2)',
              color: '#fff',
              fontSize: 14,
              fontWeight: 500,
              cursor: saving ? 'not-allowed' : 'pointer',
              opacity: saving ? 0.6 : 1,
            }}
          >
            {saving ? '保存中…' : '保存'}
          </button>
        </div>
      </div>

      {/* 用户搜索选择子弹层 —— 选在 pickerRowIdx 那行时显示；点击遮罩关闭 */}
      {pickerRowIdx !== null && (
        <>
          <div
            onClick={() => {
              setPickerRowIdx(null);
              setKeyword('');
            }}
            style={{
              position: 'fixed',
              inset: 0,
              background: 'rgba(0,0,0,0.35)',
              zIndex: 10001,
            }}
          />
          <div
            style={{
              position: 'fixed',
              left: '50%',
              top: '50%',
              transform: 'translate(-50%, -50%)',
              width: 'min(360px, 90vw)',
              maxHeight: '70vh',
              background: 'var(--background)',
              borderRadius: 12,
              zIndex: 10002,
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
              boxShadow: '0 8px 24px rgba(0,0,0,0.2)',
            }}
          >
            <div
              style={{
                padding: '12px 14px',
                borderBottom: '1px solid var(--border)',
                fontSize: 14,
                fontWeight: 600,
              }}
            >
              选择用户 → {rows[pickerRowIdx]?.role}
            </div>
            <div style={{ padding: '8px 10px' }}>
              <input
                ref={keywordRef}
                className="tasks-search"
                placeholder="搜索姓名 / 账号…"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                style={{
                  width: '100%',
                  padding: '8px 10px',
                  border: '1px solid var(--border)',
                  borderRadius: 8,
                  fontSize: 13,
                  background: 'var(--secondary)',
                  boxSizing: 'border-box',
                }}
              />
            </div>
            <div
              style={{
                flex: 1,
                minHeight: 0,
                overflowY: 'auto',
                paddingBottom: 8,
                WebkitOverflowScrolling: 'touch',
              }}
            >
              {usersLoading ? (
                <div style={{ padding: 24, textAlign: 'center' }}>
                  <Loading text="加载中…" />
                </div>
              ) : filteredUsers.length === 0 ? (
                <div
                  style={{
                    padding: 24,
                    textAlign: 'center',
                    color: 'var(--muted-foreground)',
                    fontSize: 13,
                  }}
                >
                  {keyword ? '未找到匹配用户' : '所有用户已在本角色中'}
                </div>
              ) : (
                filteredUsers.map((u) => (
                  <button
                    key={u.id}
                    type="button"
                    onClick={() => addUser(pickerRowIdx, u.username)}
                    style={{
                      width: '100%',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      padding: '10px 14px',
                      border: 'none',
                      background: 'transparent',
                      textAlign: 'left',
                      cursor: 'pointer',
                      fontSize: 14,
                    }}
                  >
                    <span>{u.name || u.username}</span>
                    <span style={{ fontSize: 12, color: 'var(--muted-foreground)' }}>
                      {u.username}
                    </span>
                  </button>
                ))
              )}
            </div>
          </div>
        </>
      )}
    </Popup>
  );
}
