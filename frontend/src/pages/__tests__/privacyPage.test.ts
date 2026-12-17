import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

// 测试工作目录为 frontend/，public/privacy.html 由 Vite 原样拷贝到构建产物根目录
const PRIVACY_HTML = path.resolve(process.cwd(), 'public', 'privacy.html');

function loadPrivacyPage(language: string) {
  const html = fs.readFileSync(PRIVACY_HTML, 'utf-8');
  const scripts = Array.from(html.matchAll(/<script>([\s\S]*?)<\/script>/g)).map((m) => m[1]);
  const body = html.match(/<body>([\s\S]*?)<\/body>/)?.[1] ?? '';

  Object.defineProperty(window.navigator, 'languages', { value: [language], configurable: true });
  Object.defineProperty(window.navigator, 'language', { value: language, configurable: true });
  document.documentElement.removeAttribute('data-lang');
  document.documentElement.lang = '';
  document.body.innerHTML = body.replace(/<script>[\s\S]*?<\/script>/g, '');

  scripts.forEach((code) => { new Function(code)(); });
  return document;
}

describe('privacy.html（ORS-1521 隐私政策与服务条款）', () => {
  it('静态文件包含中英文两版内容', () => {
    const html = fs.readFileSync(PRIVACY_HTML, 'utf-8');
    expect(html).toContain('id="lang-zh"');
    expect(html).toContain('id="lang-en"');
    expect(html).toContain('隐私政策与服务条款');
    expect(html).toContain('Privacy Policy &amp; Terms of Service');
  });

  it('浏览器语言为中文时默认显示中文版', () => {
    const doc = loadPrivacyPage('zh-CN');
    expect(doc.documentElement.getAttribute('data-lang')).toBe('zh');
    expect(doc.documentElement.lang).toBe('zh-CN');
    expect(doc.getElementById('langSwitch')?.textContent).toBe('English');
  });

  it('浏览器语言为英文时默认显示英文版', () => {
    const doc = loadPrivacyPage('en-US');
    expect(doc.documentElement.getAttribute('data-lang')).toBe('en');
    expect(doc.documentElement.lang).toBe('en');
    expect(doc.getElementById('langSwitch')?.textContent).toBe('中文');
  });

  it('右上角按钮可手动切换语言', () => {
    const doc = loadPrivacyPage('zh-CN');
    const btn = doc.getElementById('langSwitch') as HTMLButtonElement;
    btn.click();
    expect(doc.documentElement.getAttribute('data-lang')).toBe('en');
    expect(btn.textContent).toBe('中文');
    btn.click();
    expect(doc.documentElement.getAttribute('data-lang')).toBe('zh');
    expect(btn.textContent).toBe('English');
  });
});
