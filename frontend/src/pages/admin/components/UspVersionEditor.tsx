import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { UspVersionSaved } from '@/api/usp';
import { useProductApi } from './productApi';
import { uspVersionForDate } from '@/shared/utils/uspVersion';

export default function UspVersionEditor({ versionId, fallbackVersionId, onClose, onSaved }: {
  versionId?: string; fallbackVersionId?: string;
  onClose: () => void; onSaved: (response: UspVersionSaved) => void;
}) {
  const { product, api: { createUspVersion, renameUspVersion } } = useProductApi();
  const manual = product === 'ors';
  const [draft, setDraft] = useState(() => versionId || (manual ? '' : uspVersionForDate(new Date())));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const dialogRef = useRef<HTMLDivElement>(null);
  const title = versionId ? '修改版本号' : '新增版本';

  useEffect(() => {
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.querySelector('input')?.focus();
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
    const controls = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled])');
    const first = controls?.[0];
    const last = controls?.[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  };

  const save = async () => {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      const target = draft.trim();
      const response = versionId ? await renameUspVersion(versionId, target, fallbackVersionId) : await createUspVersion(target);
      onSaved(response);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '版本保存失败，请重试');
    } finally {
      setSaving(false);
    }
  };

  return <div className="usp-editor-backdrop">
    <div className="usp-editor" ref={dialogRef} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} onKeyDown={handleKeys}>
      <h2>{title}</h2>
      <p className="usp-hint">{manual ? '版本号由人工输入，允许跳号；第一个版本默认为当前，后续新增版本需手动设为当前开发版本。支持字母、数字、点、下划线和连字符。' : '每周一 09:00（北京时间）切换开发版本，人工编号优先，允许跳号；新增版本作为本周开发版本。'}</p>
      {versionId && <p className="usp-hint">{manual ? `将 v${versionId} 的参与人员、文档、Release、tip、历史记录和当前状态一起保留，不覆盖已有版本。` : `将 v${versionId} 的参与人员、文档、Release 关联和开发周一起保留，原编号不会被自动恢复；只能替换尚未配置的自动计划版本。`}</p>}
      <form onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <label className="usp-document-search">版本号<input aria-label="版本号" value={draft} maxLength={manual ? 96 : 100} disabled={saving} onChange={(event) => { setDraft(event.target.value); setError(''); }} placeholder={manual ? '例如 1.0.0 或 2027-rc1' : '例如 2.11.3'} /></label>
        {error && <p className="usp-error" role="alert">{error}</p>}
        <div className="usp-editor__actions"><button className="usp-button" type="button" disabled={saving} onClick={onClose}>取消</button><button className="usp-button usp-button--primary" type="submit" disabled={saving || !draft.trim()}>{saving ? '正在保存…' : '保存版本'}</button></div>
      </form>
    </div>
  </div>;
}
