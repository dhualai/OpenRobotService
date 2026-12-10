import type { ReactNode } from 'react';

export function UspCard({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="mac-card usp-card" aria-label={title}>
      <div className="usp-card__header"><h2>{title}</h2>{action}</div>
      <div className="usp-card__body">{children}</div>
    </section>
  );
}

export function UspResourceState({ loading, error, reload, label }: {
  loading: boolean; error: string; reload: () => void; label: string;
}) {
  if (loading) return <p className="usp-empty" role="status">正在加载{label}…</p>;
  if (!error) return null;
  return (
    <div className="usp-error" role="alert">
      <span>{error}</span>
      <button className="usp-button" type="button" onClick={reload}>重试{label}</button>
    </div>
  );
}
