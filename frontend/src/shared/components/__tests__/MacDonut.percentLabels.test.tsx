// MacDonut 百分比标签：全部排在圆环外侧标签带（不压扇区色块），带引线；
// 相邻小扇区标签不叠在一起、不出 viewBox（percentLabels 模式 viewBox 为 0..180）
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { MacDonut } from '../macaronBits';

function percentTexts(container: HTMLElement) {
  return Array.from(container.querySelectorAll<SVGTextElement>('.mac-donut__svg text')).map((t) => ({
    text: t.textContent,
    x: Number(t.getAttribute('x')),
    y: Number(t.getAttribute('y')),
  }));
}

describe('MacDonut percentLabels', () => {
  it('相邻小扇区标签彼此散开且不超出 viewBox', () => {
    // 模拟工单类型分布：三个 2% 小扇区相邻（其他/缺陷/问题）+ 11% + 83%
    const { container } = render(
      <MacDonut
        percentLabels
        segments={[
          { value: 2, tone: 'gray' },
          { value: 2, tone: 'blue-3' },
          { value: 2, tone: 'blue-4' },
          { value: 11, tone: 'blue-2' },
          { value: 83, tone: 'blue-1' },
        ]}
        centerValue={100}
        centerLabel="工单数"
      />,
    );
    const labels = percentTexts(container);
    expect(labels.map((l) => l.text)).toEqual(['2%', '2%', '2%', '11%', '83%']);

    // 三个 2% 的外侧标签两两距离 >= 14px，不叠在一起
    const twos = labels.slice(0, 3);
    for (let i = 0; i < twos.length; i += 1) {
      for (let j = i + 1; j < twos.length; j += 1) {
        const dist = Math.hypot(twos[i].x - twos[j].x, twos[i].y - twos[j].y);
        expect(dist).toBeGreaterThanOrEqual(14);
      }
    }
    // 所有标签都在 viewBox（0..180）内且离边缘留有余量，不会被裁剪
    // （标签点最远 = 圆心 90 + 标签带半径 80 = 170）
    for (const l of labels) {
      expect(l.x).toBeGreaterThanOrEqual(11);
      expect(l.x).toBeLessThanOrEqual(170);
      expect(l.y).toBeGreaterThanOrEqual(11);
      expect(l.y).toBeLessThanOrEqual(170);
      // 标签落在环外标签带上：距圆心（90,90）约 80，远大于环外缘 64，不压扇区色块
      const radial = Math.hypot(l.x - 90, l.y - 90);
      expect(radial).toBeGreaterThanOrEqual(76);
      expect(radial).toBeLessThanOrEqual(84);
    }

    // 每个标签都有从环外缘引出的引线
    const lines = container.querySelectorAll('.mac-donut__svg polyline');
    expect(lines).toHaveLength(labels.length);
  });

  it('仅一个大扇区时标签也在环外标签带上', () => {
    const { container } = render(
      <MacDonut percentLabels segments={[{ value: 100, tone: 'blue-1' }]} centerValue={100} />,
    );
    const labels = percentTexts(container);
    expect(labels).toHaveLength(1);
    expect(labels[0].text).toBe('100%');
    // 标签带半径 80：距圆心（90,90）约 80，不在环内
    const dist = Math.hypot(labels[0].x - 90, labels[0].y - 90);
    expect(dist).toBeGreaterThanOrEqual(76);
    expect(dist).toBeLessThanOrEqual(84);
    expect(container.querySelectorAll('.mac-donut__svg polyline')).toHaveLength(1);
  });
});