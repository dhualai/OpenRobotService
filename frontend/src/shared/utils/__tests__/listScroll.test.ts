// listScroll 工厂单测：列表 ↔ 详情往返滚动记忆的存取与 DOM 写回（ORS-1447 泛化）。
// 行为契约沿用系统任务页 tasksListScroll 的原语义（0 防覆盖 / force / 高度不足不清档）。
import { beforeEach, describe, expect, it } from 'vitest';
import { createListScrollStore } from '../listScroll';

const KEY = 'ors:test-list-scroll';
const SELECTOR = '.test-list-viewport';
const store = createListScrollStore({ storageKey: KEY, scrollSelector: SELECTOR });

const mountViewport = (opts: { scrollTop?: number; scrollHeight?: number; clientHeight?: number } = {}) => {
  const el = document.createElement('div');
  el.className = 'test-list-viewport';
  let top = opts.scrollTop ?? 0;
  Object.defineProperty(el, 'scrollTop', {
    get: () => top,
    set: (v: number) => { top = v; },
    configurable: true,
  });
  Object.defineProperty(el, 'scrollHeight', { value: opts.scrollHeight ?? 2000, configurable: true });
  Object.defineProperty(el, 'clientHeight', { value: opts.clientHeight ?? 600, configurable: true });
  document.body.appendChild(el);
  return el;
};

beforeEach(() => {
  sessionStorage.clear();
  document.body.innerHTML = '';
});

describe('listScroll factory · 存取', () => {
  it('save/read 往返（含 extra），JSON 存储', () => {
    store.save({ scrollTop: 320.6, extra: { loadedCount: 60 } });
    expect(JSON.parse(sessionStorage.getItem(KEY) || '{}')).toEqual({ top: 321, extra: { loadedCount: 60 } });
    expect(store.read()).toEqual({ scrollTop: 321, extra: { loadedCount: 60 } });
  });

  it('scrollTop=0 默认不覆盖已有正值（防卸载钳零覆盖），force 可写入 0', () => {
    store.save({ scrollTop: 480 });
    store.save({ scrollTop: 0 });
    expect(store.read()?.scrollTop).toBe(480);
    store.save({ scrollTop: 0 }, { force: true });
    expect(store.read()?.scrollTop).toBe(0);
  });

  it('兼容读回旧版纯数字格式（泛化前的会话）', () => {
    sessionStorage.setItem(KEY, '256');
    expect(store.read()).toEqual({ scrollTop: 256 });
  });

  it('损坏 JSON / 负数视为 null', () => {
    sessionStorage.setItem(KEY, 'nope');
    expect(store.read()).toBeNull();
    sessionStorage.setItem(KEY, '{"top":-5}');
    expect(store.read()).toBeNull();
    sessionStorage.setItem(KEY, '{"top":"abc"}');
    expect(store.read()).toBeNull();
  });

  it('clear 后 read 为 null；extra 只保留 number/string（防御 JS 调用方传入他类型）', () => {
    store.save({ scrollTop: 10, extra: { loadedCount: 3 } });
    expect(store.read()).toEqual({ scrollTop: 10, extra: { loadedCount: 3 } });
    store.clear();
    expect(store.read()).toBeNull();
  });
});

describe('listScroll factory · DOM capture/restore', () => {
  it('captureFromDom 抓 scrollTop 与 extra（force，滚在顶部 0 也写入）', () => {
    const el = mountViewport({ scrollTop: 420 });
    store.captureFromDom({ loadedCount: 80 });
    expect(store.read()).toEqual({ scrollTop: 420, extra: { loadedCount: 80 } });

    el.scrollTop = 0;
    store.captureFromDom({ loadedCount: 20 });
    expect(store.read()).toEqual({ scrollTop: 0, extra: { loadedCount: 20 } });
  });

  it('restoreIntoDom 高度足够：写回 scrollTop 并一次性消费存档', () => {
    mountViewport({ scrollTop: 0 });
    store.save({ scrollTop: 700 });
    expect(store.restoreIntoDom()).toBe(true);
    expect(store.getEl()?.scrollTop).toBe(700);
    expect(store.read()).toBeNull(); // 已消费
  });

  it('restoreIntoDom 高度不足：不动 scrollTop、不清存档（留给下次重试）', () => {
    mountViewport({ scrollTop: 0, scrollHeight: 500, clientHeight: 600 });
    store.save({ scrollTop: 700 });
    expect(store.restoreIntoDom()).toBe(false);
    expect(store.getEl()?.scrollTop).toBe(700); // 写了但被钳在内容底
    expect(store.read()?.scrollTop).toBe(700); // 存档保留
  });

  it('无存档 / 存档为 0：清掉残留并返回 false（本就无需恢复）', () => {
    mountViewport();
    expect(store.restoreIntoDom()).toBe(false);
    store.save({ scrollTop: 0 }, { force: true });
    expect(store.restoreIntoDom()).toBe(false);
    expect(store.read()).toBeNull();
  });
});
