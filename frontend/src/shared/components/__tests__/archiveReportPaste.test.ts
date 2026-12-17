/**
 * 编辑器「粘贴 Markdown」能力测试：
 * - looksLikeMarkdown 只认明确的 Markdown 语法，普通文字不误判
 * - insertContent(md, {contentType:'markdown'}) 能把源码解析成真正的富文本节点（含表格）
 */
import { afterEach, describe, expect, it } from 'vitest';
import { Editor } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { TableKit } from '@tiptap/extension-table';
import { Markdown } from '@tiptap/markdown';
import { looksLikeMarkdown } from '../ArchiveReportRichEditor';

let editors: Editor[] = [];

function makeEditor(): Editor {
  const el = document.createElement('div');
  document.body.appendChild(el);
  const editor = new Editor({
    element: el,
    extensions: [
      StarterKit.configure({
        heading: { levels: [2, 3] },
        underline: false,
        link: { openOnClick: false },
      }),
      TableKit,
      Markdown.configure({ markedOptions: { gfm: true, breaks: true } }),
    ],
    content: '',
    contentType: 'markdown',
    enableInputRules: false,
    enablePasteRules: false,
  });
  editors.push(editor);
  return editor;
}

afterEach(() => {
  editors.forEach((e) => e.destroy());
  editors = [];
  document.body.innerHTML = '';
});

describe('looksLikeMarkdown', () => {
  it('普通文字不误判', () => {
    expect(looksLikeMarkdown('今天和现场确认了路线，下午再跑一遍。')).toBe(false);
    expect(looksLikeMarkdown('第一行\n第二行\n第三行')).toBe(false);
    expect(looksLikeMarkdown('文件路径 C:\\Users\\usp\\config.ini')).toBe(false);
    expect(looksLikeMarkdown('变量叫 file_name_here，不要改。')).toBe(false);
    expect(looksLikeMarkdown('')).toBe(false);
  });

  it('块级语法识别', () => {
    expect(looksLikeMarkdown('## 排查步骤\n\n先看日志。')).toBe(true);
    expect(looksLikeMarkdown('1. 打开地图编辑\n2. 选中线路')).toBe(true);
    expect(looksLikeMarkdown('- 情况一\n- 情况二')).toBe(true);
    expect(looksLikeMarkdown('```\ncode\n```')).toBe(true);
    expect(looksLikeMarkdown('> 注意：先备份')).toBe(true);
    expect(looksLikeMarkdown('| 项目 | 说明 |\n| --- | --- |\n| A | B |')).toBe(true);
  });

  it('行内语法识别', () => {
    expect(looksLikeMarkdown('这里的 **结论** 要记住')).toBe(true);
    expect(looksLikeMarkdown('执行 `systemctl restart usp`')).toBe(true);
    expect(looksLikeMarkdown('参考 [官方文档](https://example.com/doc)')).toBe(true);
    expect(looksLikeMarkdown('旧写法 ~~已废弃~~')).toBe(true);
  });
});

describe('Markdown 粘贴转富文本', () => {
  it('标题/列表/加粗解析成真正的节点', () => {
    const editor = makeEditor();
    const md = '## 它是什么\n\n登录页的系统 ID 是 **License 机器码**。\n\n1. 打开页面\n2. 查看底部';
    editor.commands.insertContent(md, { contentType: 'markdown' });

    const json = editor.getJSON();
    const types = (json.content || []).map((n) => n.type);
    expect(types).toContain('heading');
    expect(types).toContain('paragraph');
    expect(types).toContain('orderedList');

    const bold = JSON.stringify(json);
    expect(bold).toContain('"type":"bold"');

    const out = editor.getMarkdown();
    expect(out).toContain('## 它是什么');
    expect(out).toContain('**License 机器码**');
    expect(out).toMatch(/1\.\s*打开页面/);
  });

  it('Markdown 表格解析成真表格并能序列化回 Markdown', () => {
    const editor = makeEditor();
    const md = '| 项目 | 说明 |\n| --- | --- |\n| A | 第一项 |\n| B | 第二项 |';
    editor.commands.insertContent(md, { contentType: 'markdown' });

    const json = editor.getJSON();
    expect((json.content || []).some((n) => n.type === 'table')).toBe(true);

    const out = editor.getMarkdown();
    expect(out).toMatch(/\|\s*项目\s*\|\s*说明\s*\|/);
    expect(out).toMatch(/\|\s*A\s*\|\s*第一项\s*\|/);
  });
});
