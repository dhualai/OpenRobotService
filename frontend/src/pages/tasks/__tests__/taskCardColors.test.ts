import { describe, expect, it } from 'vitest';
import globalStyles from '@/shared/styles/global.css?raw';

describe('系统任务卡片低饱和度边框', () => {
  it.each([
    { ticketType: 'requirement', minLightness: 0.82, minHue: 250, maxHue: 330 },
    { ticketType: 'release', minLightness: 0.86, minHue: 140, maxHue: 165 },
    { ticketType: 'fix', minLightness: 0.84, minHue: 0, maxHue: 30 },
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
      expect(lightness).toBeLessThanOrEqual(0.92);
      expect(chroma).toBeGreaterThanOrEqual(0.025);
      expect(chroma).toBeLessThanOrEqual(0.045);
      expect(hue).toBeGreaterThanOrEqual(minHue);
      expect(hue).toBeLessThanOrEqual(maxHue);
    }
  });
});

describe.each([
  { ticketType: 'requirement', name: '需求单', hue: 286 },
  { ticketType: 'release', name: '版本单', hue: 150 },
  { ticketType: 'fix', name: '基线缺陷单', hue: 15 },
])('$name 统一主色主题', ({ ticketType, hue }) => {
  it.each([
    { role: 'text', minLightness: 0.4, maxLightness: 0.6, minChroma: 0.04, maxChroma: 0.065 },
    { role: 'soft', minLightness: 0.94, maxLightness: 0.99, minChroma: 0.015, maxChroma: 0.025 },
    { role: 'accent', minLightness: 0.7, maxLightness: 0.86, minChroma: 0.035, maxChroma: 0.055 },
    { role: 'line', minLightness: 0.65, maxLightness: 0.8, minChroma: 0.04, maxChroma: 0.06 },
    { role: 'glow', minLightness: 0.7, maxLightness: 0.86, minChroma: 0.035, maxChroma: 0.055 },
  ])('$role 与主色保持同色相，柔和但不过灰', ({ role, minLightness, maxLightness, minChroma, maxChroma }) => {
    const rootRule = globalStyles.match(/:root\s*\{[\s\S]*?\n\}/);
    expect(rootRule).not.toBeNull();
    const sheet = new CSSStyleSheet();
    sheet.insertRule(rootRule![0]);
    const style = (sheet.cssRules[0] as CSSStyleRule).style;
    const color = style.getPropertyValue(`--${ticketType}-${role}`);
    const components = color.match(/^oklch\(([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)$/);
    expect(components).not.toBeNull();
    const [, lightness, chroma, actualHue] = components!.map(Number);

    expect(lightness).toBeGreaterThanOrEqual(minLightness);
    expect(lightness).toBeLessThanOrEqual(maxLightness);
    expect(chroma).toBeGreaterThanOrEqual(minChroma);
    expect(chroma).toBeLessThanOrEqual(maxChroma);
    expect(actualHue).toBe(hue);
  });
});
