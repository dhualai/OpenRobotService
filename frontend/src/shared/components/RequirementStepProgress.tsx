// 需求单 / 版本单 / 基线缺陷：通用横向阶段进度条
// - requirement（需求单）：紫色主题
// - release（版本单）：绿色主题
// - fix（基线缺陷）：橙色主题
// 纯进度展示组件，不含外层卡片/标题，由调用方包裹。
import { Check } from 'lucide-react';

interface RequirementStep {
  id: number;
  step_name: string;
  sequence: number;
}

interface Props {
  steps: RequirementStep[];      // 正常步骤模板（sequence >= 0 已在外部过滤）
  currStepId?: number | null;   // 当前阶段 ID
  ticketType?: string;          // 'requirement' | 'release' | 'fix'，默认 'requirement'
}

export default function RequirementStepProgress({ steps, currStepId, ticketType = 'requirement' }: Props) {
  const isRelease = ticketType === 'release';
  const isFix = ticketType === 'fix';
  // 主题变量
  const accentSoft = isFix ? '#fff7ed' : isRelease ? 'var(--release-soft)' : 'var(--purple-soft)';
  const accent = isFix ? '#c2410c' : isRelease ? 'var(--release-text)' : 'var(--purple-2)';
  const accent3 = isFix ? '#f97316' : isRelease ? 'var(--release-accent)' : 'var(--purple-3)';
  const accentText = isFix ? '#9a3412' : accent;
  const completedBackground = isRelease ? accentSoft : 'var(--sky-soft)';
  const completedColor = isRelease ? accent : 'var(--sky)';
  const currentColor = isRelease ? accentText : '#fff';
  const accentGlow = isFix ? 'rgba(249, 115, 22, 0.15)' : isRelease ? 'var(--release-glow)' : 'rgba(139, 92, 246, 0.12)';
  const accentEnd = isFix ? '#fb923c' : isRelease ? 'var(--release-line)' : 'var(--purple-3)';

  const normalSteps = steps.filter((s) => s.sequence >= 0).sort((a, b) => a.sequence - b.sequence);
  if (normalSteps.length === 0) return null;

  const currIdx = normalSteps.findIndex((s) => s.id === currStepId);
  const currentSeq = currIdx >= 0 ? normalSteps[currIdx].sequence : 0;
  const completedSeqs = new Set(
    normalSteps.filter((s) => currIdx >= 0 && s.sequence < currentSeq).map((s) => s.sequence),
  );

  return (
    <div>
      <div style={{ overflowX: 'auto', paddingBottom: 2 }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 0,
            minWidth: `${normalSteps.length * 96}px`,
            padding: '4px 0 8px',
          }}
        >
          {normalSteps.map((step, idx) => {
            const isCompleted = completedSeqs.has(step.sequence);
            const isCurrent = idx === currIdx;
            const isPending = !isCompleted && !isCurrent;
            return (
              <div key={step.id} style={{ display: 'flex', alignItems: 'center', flexShrink: 0 }}>
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 80 }}>
                  <div
                    style={{
                      width: 32,
                      height: 32,
                      borderRadius: '50%',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: 13,
                      fontWeight: 700,
                      transition: 'all 0.3s ease',
                      background: isCompleted
                        ? completedBackground
                        : isCurrent
                          ? accent3
                          : 'var(--secondary)',
                      color: isCompleted
                        ? completedColor
                        : isCurrent
                          ? currentColor
                          : 'var(--muted-foreground)',
                      border: isCurrent ? `2px solid ${accent}` : isCompleted ? 'none' : '1.5px solid var(--border)',
                      boxShadow: isCurrent ? `0 0 0 4px ${accentGlow}` : 'none',
                      position: 'relative',
                    }}
                  >
                    {isCompleted ? <Check size={15} strokeWidth={3} /> : step.sequence}
                    {isCurrent && (
                      <span
                        style={{
                          position: 'absolute',
                          inset: -4,
                          borderRadius: '50%',
                          border: `2px solid ${accent3}`,
                          opacity: 0.4,
                          animation: 'progress-pulse 1.8s ease-out infinite',
                        }}
                      />
                    )}
                  </div>
                  <div
                    style={{
                      fontSize: 12,
                      marginTop: 6,
                      lineHeight: 1.25,
                      textAlign: 'center',
                      maxWidth: 80,
                      color: isCompleted
                        ? completedColor
                        : isCurrent
                          ? accentText
                          : 'var(--muted-foreground)',
                      fontWeight: isCurrent ? 600 : isCompleted ? 500 : 400,
                    }}
                  >
                    {step.step_name}
                  </div>
                </div>
                {idx < normalSteps.length - 1 && (
                  <div
                    style={{
                      width: 48,
                      height: 3,
                      margin: '0 2px',
                      borderRadius: 2,
                      background: completedSeqs.has(step.sequence)
                        ? `linear-gradient(90deg, ${accent3}, ${accentEnd})`
                        : 'var(--border)',
                      flexShrink: 0,
                      transition: 'background 0.3s ease',
                    }}
                  />
                )}
              </div>
            );
          })}
        </div>
      </div>
      {currIdx >= 0 && (
        <div style={{ fontSize: 12, color: 'var(--muted-foreground)', marginTop: 6, textAlign: 'right' }}>
          当前：<span style={{ color: accentText, fontWeight: 600 }}>「{normalSteps[currIdx].step_name}」</span>
          &nbsp;·&nbsp;第 {currIdx + 1} / {normalSteps.length} 阶段
        </div>
      )}
      <style>{`
        @keyframes progress-pulse {
          0% { transform: scale(1); opacity: 0.5; }
          100% { transform: scale(1.35); opacity: 0; }
        }
      `}</style>
    </div>
  );
}
