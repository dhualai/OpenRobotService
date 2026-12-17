/**
 * 真实组件级验证：在 ArchiveReportRichEditor 里模拟「粘贴剪贴板事件」，
 * 断言 Markdown 源码被解析成富文本节点（而不是原样贴成符号）。
 */
import { act, render, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ArchiveReportRichEditor from '../ArchiveReportRichEditor';

function pasteEvent(data: { text?: string; html?: string }): Event {
  const evt = new Event('paste', { bubbles: true, cancelable: true });
  Object.defineProperty(evt, 'clipboardData', {
    value: {
      files: [] as File[],
      getData: (type: string) => {
        if (type === 'text/html') return data.html ?? '';
        if (type === 'text/plain') return data.text ?? '';
        return '';
      },
    },
  });
  return evt;
}

async function mountEditor(): Promise<{ container: HTMLElement; onChange: ReturnType<typeof vi.fn> }> {
  const onChange = vi.fn();
  const { container } = render(<ArchiveReportRichEditor value="" onChange={onChange} />);
  await waitFor(() => expect(container.querySelector('.archive-report-rich-editor')).toBeTruthy());
  return { container, onChange };
}

afterEach(() => {
  document.body.innerHTML = '';
});

describe('编辑器粘贴事件', () => {
  it('粘贴 Markdown 源码 → 解析成标题/加粗，而不是原样文字', async () => {
    const { container, onChange } = await mountEditor();
    const dom = container.querySelector('.archive-report-rich-editor') as HTMLElement;

    act(() => {
      dom.dispatchEvent(pasteEvent({ text: '## 它是什么\n\n登录页的系统 ID 是 **License 机器码**。' }));
    });

    await waitFor(() => {
      expect(container.querySelector('h2')?.textContent).toBe('它是什么');
      expect(container.querySelector('strong')?.textContent).toBe('License 机器码');
    });

    const last = onChange.mock.calls.at(-1)?.[0] as string;
    expect(last).toContain('## 它是什么');
    expect(last).toContain('**License 机器码**');
    expect(last).not.toContain('\\*\\*');
  });

  it('粘贴普通文字 → 保持原文，不误转格式', async () => {
    const { container } = await mountEditor();
    const dom = container.querySelector('.archive-report-rich-editor') as HTMLElement;

    act(() => {
      dom.dispatchEvent(pasteEvent({ text: '今天和现场确认了路线，下午再跑一遍。' }));
    });

    await waitFor(() => {
      expect(dom.textContent).toContain('今天和现场确认了路线，下午再跑一遍。');
    });
    expect(container.querySelector('h2')).toBeNull();
    expect(container.querySelector('strong')).toBeNull();
  });
});
