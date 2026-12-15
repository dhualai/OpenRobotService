import { describe, expect, it } from 'vitest';
import globalStyles from '@/shared/styles/global.css?raw';

describe('系统任务卡片低饱和度边框', () => {
  it.each([
    { ticketType: 'requirement', minLightness: 0.7, minHue: 250, maxHue: 330 },
    { ticketType: 'release', minLightness: 0.78, minHue: 140, maxHue: 165 },
    { ticketType: 'fix', minLightness: 0.72, minHue: 0, maxHue: 30 },
  ])('$ticketType 使用柔和且可区分的三色渐变', ({ ticketType, minLightness, minHue, maxHue }) => {
    const selector = `.task-card2[data-ticket-type="${ticketType}"]`;
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const rule = globalStyles.match(new RegExp(`${escaped}\\s*\\{\\s*--flow-color-1:[^}]+\\}`));
    expect(rule).not.toBeNull();

    const sheet = new CSSStyleSheet();
    sheet.insertRule(rule![0]);
    const style = (sheet.cssRules[0] as CSSStyleRule).style;

    for (const colorIndex of [1, 2, 3]) {
      const color = style.getPropertyValue(`--flow-color-${colorIndex}`);
      const components = color.match(/^oklch\(([\d.]+)\s+([\d.]+)\s+([\d.]+)\)$/);
      expect(components).not.toBeNull();
      const [, lightness, chroma, hue] = components!.map(Number);

      expect(lightness).toBeGreaterThanOrEqual(minLightness);
      expect(lightness).toBeLessThanOrEqual(0.88);
      expect(chroma).toBeGreaterThanOrEqual(0.03);
      expect(chroma).toBeLessThanOrEqual(0.08);
      expect(hue).toBeGreaterThanOrEqual(minHue);
      expect(hue).toBeLessThanOrEqual(maxHue);
    }
  });
});
