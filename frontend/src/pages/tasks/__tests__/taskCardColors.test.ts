import { describe, expect, it } from 'vitest';
import globalStyles from '@/shared/styles/global.css?raw';
import { getProductTicketTone } from '../taskCardTone';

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

describe('服务号任务卡片的马卡龙蓝', () => {
  function styleFor(selector: string) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const rule = globalStyles.match(new RegExp(`${escaped}\\s*\\{[^}]+\\}`));
    expect(rule).not.toBeNull();
    const sheet = new CSSStyleSheet();
    sheet.insertRule(rule![0]);
    return (sheet.cssRules[0] as CSSStyleRule).style;
  }

  it.each([
    ['release', '--mac-blue-1'],
    ['requirement', '--mac-blue-2'],
    ['bug', '--mac-blue-3'],
  ])('%s 使用现有品牌蓝阶', (tone, token) => {
    const style = styleFor(`.task-card2[data-product-tone="${tone}"]`);
    expect(style.getPropertyValue('--product-ticket-blue')).toBe(`var(${token})`);
  });

  it('产品色同时用于流动边框和工单标签', () => {
    const style = styleFor('.task-card2[data-product-tone]');
    for (const index of [1, 2, 3]) {
      expect(style.getPropertyValue(`--flow-color-${index}`)).toContain('var(--product-ticket-blue)');
    }
    expect(style.getPropertyValue('--product-ticket-soft')).toContain('var(--product-ticket-blue)');
  });

  it.each([
    { ticket_type: 'release', project_name: 'ORS服务号', tone: 'release' },
    { ticket_type: 'release', project_name: 'USP产品', tone: 'release' },
    { ticket_type: 'release', metadata_info: { trigger: 'ors_manual' }, tone: 'release' },
    { ticket_type: 'release', metadata_info: { trigger: 'usp_weekly' }, tone: 'release' },
    { ticket_type: 'requirement', project_name: ' ORS 服务号 ', tone: 'requirement' },
    { ticket_type: 'requirement', project_name: '摇人吧服务号', tone: 'requirement' },
    { ticket_type: 'bug', project_name: 'ORS服务号', tone: 'bug' },
    { ticket_type: 'bug', project_name: '摇人吧服务号', tone: 'bug' },
    { ticket_type: 'fix', project_name: 'ORS服务号', tone: 'bug' },
    { ticket_type: 'question', project_name: 'ORS服务号', tone: undefined },
    { ticket_type: 'release', project_name: '客户项目', tone: undefined },
    { ticket_type: 'requirement', project_name: 'USP产品', tone: undefined },
    { ticket_type: 'bug', project_name: '其他ORS服务号', tone: undefined },
    { ticket_type: 'bug', project_name: '摇人吧服务号提单', tone: undefined },
    { ticket_type: 'fix', project_name: 'USP产品', tone: undefined },
  ])('$project_name $ticket_type 的产品色为 $tone', ({ tone, ...ticket }) => {
    expect(getProductTicketTone(ticket)).toBe(tone);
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
