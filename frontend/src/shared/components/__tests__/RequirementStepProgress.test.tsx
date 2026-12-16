import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import RequirementStepProgress from '../RequirementStepProgress';

const steps = [
  { id: 1, step_name: '计划', sequence: 1 },
  { id: 2, step_name: '开发', sequence: 2 },
  { id: 3, step_name: '发布', sequence: 3 },
];

function stepCircle(stepName: string): HTMLElement {
  return screen.getByText(stepName).previousElementSibling as HTMLElement;
}

describe.each([
  {
    ticketType: 'requirement', name: '需求单',
    soft: 'var(--requirement-soft)', text: 'var(--requirement-text)',
    accent: 'var(--requirement-accent)', glow: 'var(--requirement-glow)',
    connector: 'linear-gradient(90deg, var(--requirement-accent), var(--requirement-line))',
  },
  {
    ticketType: 'release', name: '版本单',
    soft: 'var(--release-soft)', text: 'var(--release-text)',
    accent: 'var(--release-accent)', glow: 'var(--release-glow)',
    connector: 'linear-gradient(90deg, var(--release-accent), var(--release-line))',
  },
  {
    ticketType: 'fix', name: '基线缺陷单',
    soft: 'var(--fix-soft)', text: 'var(--fix-text)',
    accent: 'var(--fix-accent)', glow: 'var(--fix-glow)',
    connector: 'linear-gradient(90deg, var(--fix-accent), var(--fix-line))',
  },
])('$name 阶段进度主题', ({ ticketType, soft, text, accent, glow, connector }) => {
  it('当前阶段的节点、文字和光圈跟随单据主色，保留原有动画', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType={ticketType} />);

    const currentCircle = stepCircle('开发');
    expect(currentCircle.style.background).toBe(accent);
    expect(currentCircle.style.color).toBe(text);
    expect(currentCircle.style.boxShadow).toBe(`0 0 0 4px ${glow}`);
    expect(screen.getByText('开发').style.color).toBe(text);
    expect(screen.getByText('「开发」').style.color).toBe(text);
    expect(currentCircle.querySelector('span')?.style.animation).toBe('progress-pulse 1.8s ease-out infinite');
  });

  it('已完成节点、文字和连线保持相同主色，不混入其他类型的颜色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType={ticketType} />);

    const completedCircle = stepCircle('计划');
    expect(completedCircle.style.background).toBe(soft);
    expect(completedCircle.style.color).toBe(text);
    expect(completedCircle.querySelector('svg')).toBeInTheDocument();
    expect(screen.getByText('计划').style.color).toBe(text);
    const completedConnector = completedCircle.parentElement?.nextElementSibling as HTMLElement;
    expect(completedConnector.style.background).toBe(connector);
  });

  it('待开始阶段保留中性灰色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType={ticketType} />);

    const pendingCircle = stepCircle('发布');
    expect(pendingCircle.style.background).toBe('var(--secondary)');
    expect(pendingCircle.style.color).toBe('var(--muted-foreground)');
    expect(screen.getByText('发布').style.color).toBe('var(--muted-foreground)');
  });

  it('尚未启动时所有节点保持中性灰色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={null} ticketType={ticketType} />);

    for (const step of steps) {
      expect(stepCircle(step.step_name).style.background).toBe('var(--secondary)');
    }
    expect(screen.queryByText(/当前：/)).not.toBeInTheDocument();
  });
});

it('未指定工单类型时默认采用需求单的紫色主题', () => {
  render(<RequirementStepProgress steps={steps} currStepId={2} />);

  expect(stepCircle('开发').style.background).toBe('var(--requirement-accent)');
  expect(screen.getByText('开发').style.color).toBe('var(--requirement-text)');
  expect(stepCircle('计划').style.background).toBe('var(--requirement-soft)');
  expect(screen.getByText('计划').style.color).toBe('var(--requirement-text)');
});
