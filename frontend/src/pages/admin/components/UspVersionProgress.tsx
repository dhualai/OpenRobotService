export type UspTicketSummary = { total: number; resolved: number };

export default function UspVersionProgress({ summary }: { summary: UspTicketSummary | null }) {
  if (!summary || !Number.isFinite(summary.total) || !Number.isFinite(summary.resolved) || summary.total <= 0) {
    return <p className="usp-hint usp-version-progress">暂无关联工单，待版本工单接入后计算进度</p>;
  }
  const resolved = Math.max(0, Math.min(summary.total, summary.resolved));
  const percentage = Math.round(resolved / summary.total * 100);
  return (
    <div className="usp-version-progress">
      <div className="usp-version-progress__summary"><span>已解决 {resolved} / {summary.total}</span><strong>{percentage}%</strong></div>
      <div className="usp-version-progress__track" role="progressbar" aria-label="版本工单解决进度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percentage}>
        <div className="usp-version-progress__fill" style={{ width: `${percentage}%` }} />
      </div>
    </div>
  );
}
