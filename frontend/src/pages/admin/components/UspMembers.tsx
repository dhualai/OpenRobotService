import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { Pencil, X } from 'lucide-react';
import {
  USP_MEMBER_ROLES, USP_DEVELOPMENT_ROLES, DEFAULT_FOR_TASK_TYPES,
  type DefaultForTaskType, type UspMember, type UspMemberBinding, type UspMemberRole, type UspMembersResponse,
} from '@/api/usp';
import { useProductApi } from './productApi';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

const DEFAULT_FOR_LABELS: Record<DefaultForTaskType, string> = {
  requirement: '需求单',
  fix: '基线缺陷单',
};

function MemberRoleGroups({ hasLegacyDevelopment, renderPeople }: {
  hasLegacyDevelopment: boolean; renderPeople: (role: UspMemberRole) => ReactNode;
}) {
  const renderRow = (role: UspMemberRole, label: string = role) => (
    <div className="usp-member-row" key={role} role="group" aria-label={label}>
      <span className="usp-member-row__role">{label}</span>
      <div className="usp-member-row__people">{renderPeople(role)}</div>
    </div>
  );

  return USP_MEMBER_ROLES.map((role) => role === '研发' ? (
    <div className="usp-member-row" key={role} role="group" aria-label="研发">
      <span className="usp-member-row__role">研发</span>
      <div className="usp-member-group">
        {USP_DEVELOPMENT_ROLES.map((specialty) => renderRow(specialty))}
        {hasLegacyDevelopment && renderRow('研发', '未细分（历史）')}
      </div>
    </div>
  ) : renderRow(role));
}

function MemberEditor({ versionId, members, legacyUnverified, onClose, onSaved }: {
  versionId: string; members: UspMember[]; legacyUnverified: boolean; onClose: () => void; onSaved: (response: UspMembersResponse) => void;
}) {
  const { api: { fetchUspMemberOptions, saveUspMembers } } = useProductApi();
  const options = useUspResource(fetchUspMemberOptions);
  const [draft, setDraft] = useState<UspMemberBinding[]>(() => members.map(({ role, user_id, default_for }) => ({ role, user_id, default_for: default_for || [] })));
  const [roleGroup, setRoleGroup] = useState<typeof USP_MEMBER_ROLES[number]>('负责人');
  const [developmentRole, setDevelopmentRole] = useState<typeof USP_DEVELOPMENT_ROLES[number]>('前端');
  const role = roleGroup === '研发' ? developmentRole : roleGroup;
  const [search, setSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [overwriteConfirmed, setOverwriteConfirmed] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const available = options.data?.items || [];
  const needle = search.trim().toLocaleLowerCase();
  const filtered = available.filter((person) => `${person.name} ${person.username}`.toLocaleLowerCase().includes(needle));
  const unavailable = options.data ? draft.filter((member) => !available.some((person) => person.id === member.user_id)) : [];

  useEffect(() => {
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.focus();
    return () => {
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, []);

  const handleKeys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      if (!saving) onClose();
    }
    if (event.key !== 'Tab') return;
    const focusable = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled])');
    if (!focusable?.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  };

  const toggle = (userId: string, checked: boolean) => {
    setError('');
    if (checked) {
      setDraft((current) => [...current, { role, user_id: userId, default_for: [] }]);
    } else {
      setDraft((current) => current.filter((member) => !(member.role === role && member.user_id === userId)));
    }
  };

  /** 切换某个已选成员的 default_for 类型勾选 */
  const toggleDefaultFor = (roleValue: UspMemberRole, userId: string, taskType: DefaultForTaskType, checked: boolean) => {
    setError('');
    setDraft((current) => current.map((m) => {
      if (m.role !== roleValue || m.user_id !== userId) return m;
      const list = m.default_for ? [...m.default_for] : [];
      const idx = list.indexOf(taskType);
      if (checked && idx < 0) list.push(taskType);
      else if (!checked && idx >= 0) list.splice(idx, 1);
      return { ...m, default_for: list };
    }));
  };

  const save = async () => {
    setSaving(true); setError('');
    try {
      onSaved(await saveUspMembers(versionId, draft));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存失败，请重试');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="usp-editor-backdrop">
      <div className="usp-editor" ref={dialogRef} role="dialog" aria-modal="true" aria-label="配置版本参与人员" tabIndex={-1} onKeyDown={handleKeys}>
        <div className="usp-card__header"><h2>配置版本参与人员</h2><button className="usp-icon-button" type="button" aria-label="关闭人员配置" disabled={saving} onClick={onClose}><X size={18} /></button></div>
        <p className="usp-hint">仅可选择智能规划研究院在职人员</p>
        {legacyUnverified && <div className="usp-legacy-warning" role="alert"><p>旧版参与人员可能未完整加载。建议先重试发布版本；继续保存将以当前选择覆盖此版本的人员配置。</p><label><input type="checkbox" disabled={saving} checked={overwriteConfirmed} onChange={(event) => setOverwriteConfirmed(event.target.checked)} />我已了解，按当前选择覆盖人员配置</label></div>}
        <div className={`usp-editor__filters${roleGroup === '研发' ? ' usp-editor__filters--development' : ''}`}>
          <label>配置角色<select aria-label="配置角色" value={roleGroup} disabled={saving} onChange={(event) => setRoleGroup(event.target.value as typeof roleGroup)}>{USP_MEMBER_ROLES.map((item) => <option key={item}>{item}</option>)}</select></label>
          {roleGroup === '研发' && <label>研发分类<select aria-label="研发分类" value={developmentRole} disabled={saving} onChange={(event) => setDevelopmentRole(event.target.value as typeof developmentRole)}>{USP_DEVELOPMENT_ROLES.map((item) => <option key={item}>{item}</option>)}</select></label>}
          <label>搜索人员<input aria-label="搜索人员" value={search} disabled={saving} onChange={(event) => setSearch(event.target.value)} placeholder="搜索姓名或账号" /></label>
        </div>
        <UspResourceState {...options} label="人员列表" />
        {options.data && <div className="usp-editor__people">
          {filtered.map((person) => <label className="usp-person-option" key={person.id}>
            <input type="checkbox" disabled={saving} checked={draft.some((member) => member.role === role && member.user_id === person.id)} onChange={(event) => toggle(person.id, event.target.checked)} />
            <span>{person.name}<small>{person.username}</small></span>
          </label>)}
          {!filtered.length && <p className="usp-empty">{needle ? '没有匹配的部门人员' : '该部门暂无可选在职人员'}</p>}
        </div>}
        <div className="usp-editor__selected">
          <p className="usp-hint" style={{ margin: '0 0 8px' }}>勾选下方标记后，此人员将在创建对应类型工单时自动加入「业务角色参与人」。</p>
          <MemberRoleGroups hasLegacyDevelopment={draft.some((member) => member.role === '研发')} renderPeople={(item) => <>
              {draft.filter((member) => member.role === item).map((member) => {
                const person = available.find((candidate) => candidate.id === member.user_id) || members.find((candidate) => candidate.user_id === member.user_id);
                const activeDefaults = member.default_for || [];
                return (
                  <span className="usp-member-chip" key={member.user_id}>
                    {person?.name || member.user_id}
                    <span className="usp-member-chip__defaults">
                      {DEFAULT_FOR_TASK_TYPES.map((tt) => (
                        <label key={tt} className="usp-default-tag">
                          <input
                            type="checkbox"
                            disabled={saving}
                            checked={activeDefaults.includes(tt)}
                            onChange={(e) => toggleDefaultFor(item, member.user_id, tt, e.target.checked)}
                          />
                          {DEFAULT_FOR_LABELS[tt]}
                        </label>
                      ))}
                    </span>
                    <button type="button" disabled={saving} aria-label={`移除${item}${person?.name || member.user_id}`} onClick={() => setDraft((current) => current.filter((candidate) => !(candidate.role === item && candidate.user_id === member.user_id)))}><X size={12} /></button>
                  </span>
                );
              })}
              {!draft.some((member) => member.role === item) && <span className="usp-muted">未配置</span>}
          </>} />
        </div>
        {unavailable.length > 0 && <p className="usp-error" role="alert">部分已配置人员不在当前可选名单中，请先移除后保存。</p>}
        {error && <p className="usp-error" role="alert">{error}</p>}
        <div className="usp-editor__actions"><button className="usp-button" type="button" disabled={saving} onClick={onClose}>取消</button><button className="usp-button usp-button--primary" type="button" disabled={saving || !options.data || Boolean(options.error) || unavailable.length > 0 || (legacyUnverified && !overwriteConfirmed)} onClick={save}>{saving ? '正在保存…' : '保存配置'}</button></div>
      </div>
    </div>
  );
}

export default function UspMembers({ versionId, fallbackVersionId, legacyUnverified = false, onRetryVersions, onEdit }: {
  versionId: string; fallbackVersionId?: string; legacyUnverified?: boolean; onRetryVersions?: () => void; onEdit?: () => void;
}) {
  const { product, api: { fetchUspMembers } } = useProductApi();
  const [editing, setEditing] = useState(false);
  const load = useCallback(() => versionId ? fetchUspMembers(versionId, fallbackVersionId) : Promise.resolve<UspMembersResponse>({ items: [], can_edit: false }), [versionId, fallbackVersionId, fetchUspMembers]);
  const resource = useUspResource(load);

  return (
    <UspCard title="版本参与人员" action={versionId && resource.data?.can_edit ? <button className="usp-button" type="button" aria-label="编辑参与人员" onClick={() => { onEdit?.(); setEditing(true); }}><Pencil size={14} />编辑</button> : undefined}>
      {versionId ? <>
        {product === 'usp' && <p className="usp-hint">产品经理、负责人（领导）、研发等人员配置一次后，后续未单独配置的版本默认沿用此人员配置；调整某个版本后，其后续未单独配置的版本沿用新配置。已生成版本单的处理人请在系统任务中转派。</p>}
        {legacyUnverified && <div className="usp-legacy-warning"><p>发布版本列表加载失败，旧版人员配置可能未完整读取，暂不能确认未配置的角色。</p><button className="usp-button" type="button" onClick={onRetryVersions}>重试人员版本映射</button></div>}
        <UspResourceState {...resource} label="参与人员" />
        {resource.data && <div className="usp-members"><MemberRoleGroups hasLegacyDevelopment={resource.data.items.some((person) => person.role === '研发')} renderPeople={(role) => {
          const people = resource.data!.items.filter((person) => person.role === role);
          return people.length ? people.map((person) => <span className="usp-member-chip" key={person.user_id}>{person.name}</span>) : <span className="usp-muted">{legacyUnverified ? '配置待确认' : '未配置'}</span>;
        }} /></div>}
      </> : <p className="usp-empty">请先选择发布版本，再配置参与人员</p>}
      {editing && resource.data && <MemberEditor versionId={versionId} members={resource.data.items} legacyUnverified={legacyUnverified} onClose={() => setEditing(false)} onSaved={(response) => { resource.setState({ data: response, loading: false, error: '' }); setEditing(false); }} />}
    </UspCard>
  );
}
