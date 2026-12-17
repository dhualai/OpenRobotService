/**
 * 系统任务列表 ↔ 详情往返时的滚动位置。
 *
 * 真正滚动的是 `.tasks-list-section`（filters 固定，卡片区 overflow:auto），
 * 不是外层 `.tabbar-shell__content`（tasks-view 自身 overflow:hidden）。
 * 列表与详情同级路由会卸掉 TasksView；PC 微信还是整页跳转。
 * 用 sessionStorage 记住列表滚动，返回时再写回去。
 *
 * ORS-1447 起存储与读写细节下沉到通用工厂 listScroll.ts（createListScrollStore），
 * 本文件只保留系统任务页的 key/选择器/路径判断，对外导出签名不变（存储格式
 * 升级为 JSON，读回兼容旧的纯数字格式）。
 */
import { createListScrollStore } from './listScroll';

export const TASKS_LIST_SCROLL_KEY = 'ors:tasks-list-scroll';
/** 系统任务页唯一纵向滚动容器（见 global.css .tasks-list-section） */
export const TASKS_LIST_SCROLL_SELECTOR = '.tasks-list-section';

const store = createListScrollStore({
  storageKey: TASKS_LIST_SCROLL_KEY,
  scrollSelector: TASKS_LIST_SCROLL_SELECTOR,
});

export function isTasksListPath(pathname: string): boolean {
  return pathname === '/tasks' || pathname === '/tasks/';
}

/** /tasks/:id（不含 /operations 等更深子页） */
export function isTaskDetailPath(pathname: string): boolean {
  return /^\/tasks\/[^/]+$/.test(pathname);
}

/** 某张工单下的任意页：详情或 operations 等 */
export function isTaskTicketPath(pathname: string): boolean {
  return /^\/tasks\/[^/]+/.test(pathname) && !isTasksListPath(pathname);
}

export type TasksScrollAction = 'save' | 'restore' | 'keep' | 'reset';

/**
 * 根据路由前后决定动作。
 * - save：列表 → 详情（记下滚动）
 * - restore：详情（或子页）→ 列表
 * - keep：同路径首屏 / 详情↔operations —— 不动、更不能清掉已存滚动
 * - reset：离开任务详情流（切 Tab 等）—— 清零并忘掉
 */
export function tasksScrollAction(from: string, to: string): TasksScrollAction {
  if (from === to) return 'keep';
  if (isTasksListPath(from) && isTaskDetailPath(to)) return 'save';
  if (isTaskTicketPath(from) && isTasksListPath(to)) return 'restore';
  if (isTaskTicketPath(from) && isTaskTicketPath(to)) return 'keep';
  return 'reset';
}

export function saveTasksListScroll(scrollTop: number, opts?: { force?: boolean }): void {
  store.save({ scrollTop }, opts);
}

export function readTasksListScroll(): number | null {
  return store.read()?.scrollTop ?? null;
}

export function clearTasksListScroll(): void {
  store.clear();
}

export function getTasksListScrollEl(): HTMLElement | null {
  return store.getEl();
}

/** 从列表滚动容器读取并保存（点进详情前调用；覆盖 PC 微信整页跳转） */
export function captureTasksListScrollFromDom(): void {
  store.captureFromDom();
}

/**
 * 列表数据渲染后再写回滚动（列表高度够了才撑得住 scrollTop）。
 * 成功则清掉存储，避免下次误跳。
 */
export function restoreTasksListScrollFromDom(): boolean {
  return store.restoreIntoDom();
}
