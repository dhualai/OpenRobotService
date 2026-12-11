/**
 * 列表 ↔ 详情往返的滚动位置记忆（sessionStorage）。
 *
 * 泛化自 tasksListScroll.ts（系统任务页先例）；历史工单列表（/call/history）
 * 自 ORS-1447 起复用本工厂。每个列表页用 createListScrollStore 创建自己的
 * 存储（key 隔离、互不干扰）。存储格式为 JSON：{"top":<scrollTop>,"extra":{...}}；
 * 读回时兼容旧版纯数字格式（部署后旧会话平滑升级，不会恢复失败）。
 */

export interface ListScrollEntry {
  /** 滚动容器 scrollTop（存储时四舍五入为非负整数） */
  scrollTop: number;
  /** 附加信息（如进详情时已加载条数 loadedCount），随 scrollTop 一起存取 */
  extra?: Record<string, number | string>;
}

export interface ListScrollStore {
  readonly storageKey: string;
  readonly scrollSelector: string;
  /** 取滚动容器 DOM（按 scrollSelector 全局唯一命中） */
  getEl(): HTMLElement | null;
  /**
   * 写入滚动位置。scrollTop=0 默认不覆盖已有正值——列表卸掉后内容变矮，
   * scrollTop 会被钳成 0，勿让钳零覆盖点进前抓到的真实位置；
   * force=true 强制写入（点进详情当下必须 force，含顶部的 0）。
   */
  save(entry: ListScrollEntry, opts?: { force?: boolean }): void;
  /** 读回存档；空/损坏值返回 null（兼容旧版纯数字格式） */
  read(): ListScrollEntry | null;
  clear(): void;
  /** 从 DOM 滚动容器抓当前位置写入（extra 顺带写入；点进详情前调用，覆盖 PC 微信整页跳转） */
  captureFromDom(extra?: Record<string, number | string>): void;
  /**
   * 把 scrollTop 写回 DOM 容器。
   * - 高度还撑不起旧 scrollTop 时返回 false 且不清缓存（留给下次数据到位后重试）；
   * - 无存档/存档为 0（本就无需恢复）时清掉残留并返回 false；
   * - 成功时清掉存储（一次性消费，避免下次误跳）并返回 true。
   */
  restoreIntoDom(): boolean;
}

export function createListScrollStore(options: {
  storageKey: string;
  scrollSelector: string;
}): ListScrollStore {
  const { storageKey, scrollSelector } = options;

  const readRaw = (): ListScrollEntry | null => {
    try {
      const raw = sessionStorage.getItem(storageKey);
      if (raw == null || raw === '') return null;
      if (raw.startsWith('{')) {
        // 新版 JSON 格式：{"top":123,"extra":{...}}
        const parsed = JSON.parse(raw) as { top?: unknown; extra?: unknown };
        const top = Number(parsed.top);
        if (!Number.isFinite(top) || top < 0) return null;
        let extra: Record<string, number | string> | undefined;
        if (parsed.extra && typeof parsed.extra === 'object' && !Array.isArray(parsed.extra)) {
          for (const [k, v] of Object.entries(parsed.extra as Record<string, unknown>)) {
            if (typeof v === 'number' || typeof v === 'string') {
              (extra ??= {})[k] = v;
            }
          }
        }
        return extra ? { scrollTop: top, extra } : { scrollTop: top };
      }
      // 旧版纯数字格式（泛化前 tasksListScroll 存的会话）
      const n = Number(raw);
      return Number.isFinite(n) && n >= 0 ? { scrollTop: n } : null;
    } catch {
      return null;
    }
  };

  const write = (entry: ListScrollEntry): void => {
    try {
      const payload: Record<string, unknown> = { top: entry.scrollTop };
      if (entry.extra && Object.keys(entry.extra).length) payload.extra = entry.extra;
      sessionStorage.setItem(storageKey, JSON.stringify(payload));
    } catch {
      /* 隐私模式等写失败时忽略 */
    }
  };

  const getEl = (): HTMLElement | null => {
    if (typeof document === 'undefined') return null;
    const el = document.querySelector(scrollSelector);
    return el instanceof HTMLElement ? el : null;
  };

  const clear = (): void => {
    try {
      sessionStorage.removeItem(storageKey);
    } catch {
      /* ignore */
    }
  };

  const save = (entry: ListScrollEntry, opts?: { force?: boolean }): void => {
    const next = Math.max(0, Math.round(entry.scrollTop));
    if (next === 0 && !opts?.force) {
      const prev = readRaw();
      if (prev && prev.scrollTop > 0) return;
    }
    write({ scrollTop: next, extra: entry.extra });
  };

  return {
    storageKey,
    scrollSelector,
    getEl,
    save,
    read: readRaw,
    clear,
    captureFromDom(extra) {
      const el = getEl();
      if (el) save({ scrollTop: el.scrollTop, extra }, { force: true });
    },
    restoreIntoDom() {
      const saved = readRaw();
      if (!saved || saved.scrollTop <= 0) {
        // 没有可恢复的正值：无需恢复，顺手清掉残留存档
        clear();
        return false;
      }
      const el = getEl();
      if (!el) return false;
      el.scrollTop = saved.scrollTop;
      // 高度仍不够时先别清，留给下一次数据更新后再试
      if (el.scrollHeight <= el.clientHeight + 8) return false;
      clear();
      return true;
    },
  };
}
