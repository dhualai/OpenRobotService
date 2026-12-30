import type { RelGroup, RelSection, StaticVersion } from './types';

export const FIX_SECTIONS = ['问题修复', '修复的问题'];
export const SECTION_ORDER = ['新增功能', '功能优化', '功能变更', '问题修复', '升级说明', '已知问题'];

export function normalizeVersionKey(id: string): string {
  return id.trim().toLowerCase().replace(/^v/, '');
}

function platformRank(name: string, platformOrder: string[]): number {
  const i = platformOrder.indexOf(name);
  return i === -1 ? 999 : i;
}

function sortSections(sections: RelSection[], platformOrder: string[]): RelSection[] {
  const out = sections
    .map((sec) => {
      const groups = sec.groups
        .filter((g) => g.items.length > 0)
        .slice()
        .sort((a, b) => platformRank(a.name, platformOrder) - platformRank(b.name, platformOrder));
      return { name: sec.name, groups };
    })
    .filter((sec) => sec.groups.length > 0);
  out.sort((a, b) => {
    const ia = SECTION_ORDER.indexOf(a.name);
    const ib = SECTION_ORDER.indexOf(b.name);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });
  return out;
}

/** 解析 Release 工作台文档 markdown：## 章节 -> ### 子平台模块 -> - 条目 */
export function parseReleaseMarkdown(content: string, platformOrder: string[]): RelSection[] {
  const sections: { name: string; groups: RelGroup[] }[] = [];
  let curSec: { name: string; groups: RelGroup[] } | null = null;
  let curGrp: RelGroup | null = null;
  for (const raw of (content || '').replace(/\r\n/g, '\n').split('\n')) {
    const line = raw.trim();
    if (raw.startsWith('## ')) {
      const name = raw.slice(3).trim();
      curSec = SECTION_ORDER.includes(name) ? { name, groups: [] } : null;
      curGrp = null;
      if (curSec) sections.push(curSec);
    } else if (raw.startsWith('### ')) {
      const name = raw.slice(4).trim();
      curGrp = curSec ? { name, items: [] } : null;
      if (curSec && curGrp) curSec.groups.push(curGrp);
    } else if (raw.startsWith('# ')) {
      continue;
    } else if (line.startsWith('- ')) {
      if (curSec && !curGrp) {
        curGrp = { name: '未分组', items: [] };
        curSec.groups.push(curGrp);
      }
      if (curGrp) curGrp.items.push(line.slice(2).trim());
    } else if (line && curGrp && curGrp.items.length > 0) {
      curGrp.items[curGrp.items.length - 1] += ' ' + line;
    }
  }
  return sortSections(sections, platformOrder);
}

type RawReleaseItem = { section?: string; platform_name?: string; title?: string; summary?: string };

/** 文档缺失时的兜底：把结构化 items 按章节 -> 子平台分组 */
export function sectionsFromItems(items: RawReleaseItem[], platformOrder: string[]): RelSection[] {
  const bySection = new Map<string, Map<string, string[]>>();
  for (const item of items) {
    const section = (item.section || '').trim();
    if (!SECTION_ORDER.includes(section)) continue;
    const plat = (item.platform_name || '未分组').trim();
    const text = (item.summary || item.title || '').trim();
    if (!text) continue;
    if (!bySection.has(section)) bySection.set(section, new Map());
    const groups = bySection.get(section)!;
    if (!groups.has(plat)) groups.set(plat, []);
    groups.get(plat)!.push(text);
  }
  const sections: RelSection[] = [];
  bySection.forEach((groups, name) => {
    sections.push({
      name,
      groups: [...groups.entries()].map(([gname, list]) => ({ name: gname, items: list })),
    });
  });
  return sortSections(sections, platformOrder);
}

export function deriveReleaseSections(
  detail: { document?: { content?: string | null } | null; items?: RawReleaseItem[] } | null | undefined,
  platformOrder: string[],
): RelSection[] {
  if (!detail) return [];
  const parsed = parseReleaseMarkdown(detail.document?.content || '', platformOrder);
  if (parsed.length > 0) return parsed;
  return sectionsFromItems(detail.items || [], platformOrder);
}

export function sectionCount(sec: RelSection): number {
  return sec.groups.reduce((n, g) => n + g.items.length, 0);
}

export function releaseCounts(sections: RelSection[]): { add: number; fix: number } {
  let add = 0;
  let fix = 0;
  for (const sec of sections) {
    const n = sectionCount(sec);
    if (FIX_SECTIONS.includes(sec.name)) fix += n;
    else add += n;
  }
  return { add, fix };
}

export function resolveFirstIndex(raw: string | null | undefined, idxByKey: Map<string, number>): number | null {
  if (!raw) return null;
  const text = raw.trim();
  if (!text) return null;
  // 早期前端 tag V1.1.1（2025-06-10）按日期归入 v1.0.1
  if (text.toUpperCase() === 'V1.1.1') return idxByKey.get('1.0.1') ?? null;
  const key = normalizeVersionKey(text);
  const i = idxByKey.get(key);
  return i === undefined ? null : i;
}

export function seriesOf(v: StaticVersion): string {
  if (v.early) return '早期构建';
  const m = v.id.match(/^(v\d+\.\d+)/);
  return m ? m[1] : v.id;
}
