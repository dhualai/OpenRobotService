import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { WsEvent } from '@/api/ws';
import type { DiscussionComment } from '@/shared/components/DiscussionPanel';
import { useTaskCommentsWS } from './useTaskCommentsWS';

const room = vi.hoisted(() => ({ emit: (_event: WsEvent) => {} }));
vi.mock('@/api/ws', () => ({
  TaskRoomSocket: class {
    on(handler: (event: WsEvent) => void) {
      room.emit = handler;
      return () => { room.emit = () => {}; };
    }
    connect() {}
    close() {}
  },
}));

const original = { id: 1, content: '旧内容', created_by: 'a', created_at: '2026-01-01' };
const reply = { ...original, id: 2, reply_to: 1, quoted: { id: '1', content: original.content } };
const restored = { ...original, content: '重新公开的内容', is_public: true };

function mount() {
  return renderHook((rows: DiscussionComment[]) => useTaskCommentsWS(7, rows), {
    initialProps: [original, reply] as DiscussionComment[],
  });
}

describe('评论公开性变化', () => {
  it('恢复公开后引用使用新内容，重新合并列表仍保留且不重复', () => {
    const { result, rerender } = mount();
    act(() => room.emit({ type: 'comment.deleted', id: 1 }));
    expect(result.current.deletedIds.has('1')).toBe(true);
    rerender([original, reply]);
    expect(result.current.displayComments.map(c => c.id)).toEqual([2]);
    act(() => {
      room.emit({ type: 'comment.created', comment: restored });
      room.emit({ type: 'comment.created', comment: restored });
    });
    expect(result.current.deletedIds.has('1')).toBe(false);
    expect(result.current.displayComments[1].quoted?.content).toBe(restored.content);
    rerender([restored, reply]);
    expect(result.current.displayComments.map(c => c.id)).toEqual([1, 2]);
    expect(result.current.displayComments[1].quoted?.content).toBe(restored.content);
  });

  it('已删除的其他评论不被恢复，迟到的编辑事件不能复活已删除评论', () => {
    const { result, rerender } = mount();
    act(() => {
      room.emit({ type: 'comment.deleted', id: 1 });
      room.emit({ type: 'comment.deleted', id: 2 });
      room.emit({ type: 'comment.updated', comment: original });
    });
    expect(result.current.displayComments).toEqual([]);
    act(() => room.emit({ type: 'comment.created', comment: restored }));
    rerender([restored, reply]);
    expect([...result.current.deletedIds]).toEqual(['2']);
    expect(result.current.displayComments.map(c => c.id)).toEqual([1]);
  });

  it('正常编辑、快速隐藏和再次公开按事件顺序生效', () => {
    const { result } = mount();
    act(() => room.emit({ type: 'comment.updated', comment: restored }));
    expect(result.current.displayComments[0].content).toBe(restored.content);
    act(() => {
      room.emit({ type: 'comment.deleted', id: 1 });
      room.emit({ type: 'comment.created', comment: restored });
      room.emit({ type: 'comment.deleted', id: 1 });
    });
    expect(result.current.deletedIds.has('1')).toBe(true);
    expect(result.current.displayComments.map(c => c.id)).toEqual([2]);
  });
});
