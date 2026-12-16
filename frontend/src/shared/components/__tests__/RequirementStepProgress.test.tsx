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

describe('工单阶段进度主题', () => {
  it('版本单当前阶段使用浅绿节点、深绿文字与绿色光圈', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType="release" />);

    const currentCircle = stepCircle('开发');
    expect(currentCircle.style.background).toBe('var(--release-accent)');
    expect(currentCircle.style.color).toBe('var(--release-text)');
    expect(currentCircle.style.boxShadow).toBe('0 0 0 4px var(--release-glow)');
    expect(screen.getByText('开发').style.color).toBe('var(--release-text)');
    expect(screen.getByText('「开发」').style.color).toBe('var(--release-text)');
    expect(currentCircle.querySelector('span')?.style.animation).toBe('progress-pulse 1.8s ease-out infinite');
  });

  it('版本单已完成节点、文字和连线统一使用绿色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType="release" />);

    const completedCircle = stepCircle('计划');
    expect(completedCircle.style.background).toBe('var(--release-soft)');
    expect(completedCircle.style.color).toBe('var(--release-text)');
    expect(completedCircle.querySelector('svg')).toBeInTheDocument();
    expect(screen.getByText('计划').style.color).toBe('var(--release-text)');
    const connector = completedCircle.parentElement?.nextElementSibling as HTMLElement;
    expect(connector.style.background).toBe('linear-gradient(90deg, var(--release-accent), var(--release-line))');
  });

  it('版本单待开始阶段保留中性灰色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType="release" />);

    const pendingCircle = stepCircle('发布');
    expect(pendingCircle.style.background).toBe('var(--secondary)');
    expect(pendingCircle.style.color).toBe('var(--muted-foreground)');
    expect(screen.getByText('发布').style.color).toBe('var(--muted-foreground)');
  });

  it('需求单保留紫色当前节点与蓝色已完成节点', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} />);

    expect(stepCircle('开发').style.background).toBe('var(--purple-3)');
    expect(screen.getByText('开发').style.color).toBe('var(--purple-2)');
    expect(stepCircle('计划').style.background).toBe('var(--sky-soft)');
    expect(screen.getByText('计划').style.color).toBe('var(--sky)');
  });

  it('基线缺陷单保留橙色当前节点与蓝色已完成节点', () => {
    render(<RequirementStepProgress steps={steps} currStepId={2} ticketType="fix" />);

    expect(stepCircle('开发')).toHaveStyle({ background: '#f97316', color: '#fff' });
    expect(screen.getByText('开发')).toHaveStyle({ color: '#9a3412' });
    expect(stepCircle('计划').style.background).toBe('var(--sky-soft)');
    expect(screen.getByText('计划').style.color).toBe('var(--sky)');
  });

  it('版本单尚未启动时所有节点保持中性灰色', () => {
    render(<RequirementStepProgress steps={steps} currStepId={null} ticketType="release" />);

    for (const step of steps) {
      expect(stepCircle(step.step_name).style.background).toBe('var(--secondary)');
    }
    expect(screen.queryByText(/当前：/)).not.toBeInTheDocument();
  });
});
