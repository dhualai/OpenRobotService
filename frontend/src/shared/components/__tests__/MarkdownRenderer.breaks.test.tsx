import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import MarkdownRenderer from '../MarkdownRenderer';

// 「回车即换行」口径回归（问题文档编辑器预览 / 展示态、聊天的用户气泡）：
// 标准 CommonMark 把单个换行当软换行渲染成空格，普通用户写的多行文字会被并成一段；
// breaks=true 时启用 remark-breaks，单个换行输出硬换行 <br>。

describe('MarkdownRenderer breaks（回车即换行）', () => {
  const TEXT = '①.人车协作取放货，可能导致终点不可达\n②.取放货-需要支持按行列取放货';

  it('breaks 开启：单个换行渲染为硬换行，行与行不再合并', () => {
    const { container } = render(<MarkdownRenderer content={TEXT} breaks />);
    const p = container.querySelector('p');
    expect(p).toBeTruthy();
    expect(p!.querySelectorAll('br').length).toBeGreaterThanOrEqual(1);
    expect(p!.textContent).toContain('①.人车协作取放货，可能导致终点不可达');
    expect(p!.textContent).toContain('②.取放货-需要支持按行列取放货');
  });

  it('默认（AI 回复口径）：单个换行仍是标准软换行，不产生 <br>', () => {
    const { container } = render(<MarkdownRenderer content={TEXT} />);
    expect(container.querySelector('br')).toBeNull();
    expect(container.textContent).toContain('①.人车协作取放货，可能导致终点不可达');
    expect(container.textContent).toContain('②.取放货-需要支持按行列取放货');
  });

  it('breaks 开启时空行仍正常分段，不把多段并成一段', () => {
    const { container } = render(<MarkdownRenderer content={'第一段\n\n第二段'} breaks />);
    expect(container.querySelectorAll('p').length).toBe(2);
  });
});
