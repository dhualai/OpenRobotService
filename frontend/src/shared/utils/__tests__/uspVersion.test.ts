import { describe, expect, it } from 'vitest';
import { listUspVersions, uspVersionForDate, uspVersionSchedule, uspVersionStatus, nextUspVersionRefresh } from '../uspVersion';

describe('USP 日期版本', () => {
  it('版本排期：按北京时间自然周展示跨年日期，不受周一九点切版影响', () => {
    expect(uspVersionSchedule('2026-12-27T16:00:00Z')).toEqual({
      development: '2026.12.28 ～ 2027.01.03',
      testing: '2027.01.04 ～ 2027.01.10',
    });
  });

  it('版本排期：无效的开发起始时间不展示日期', () => {
    expect(uspVersionSchedule('invalid')).toBeNull();
  });

  it('人工维护的版本仅按日期标记计划状态，比较按数字而非字典序', () => {
    const today = new Date('2026-11-08T04:00:00Z');
    expect(uspVersionStatus('2.10.0', today)).toBe('当前');
    expect(uspVersionStatus('2.9.4', today)).toBe('历史');
    expect(uspVersionStatus('2.11.3', today)).toBe('计划中');
    expect(uspVersionStatus('3.0.0', today)).toBe('计划中');
  });
  it('按北京时间每周一九点切换，月内编号从零开始', () => {
    expect(uspVersionForDate(new Date('2023-12-31T16:00:00Z'))).toBe('0.0.0');
    expect(uspVersionForDate(new Date('2026-12-07T15:59:59Z'))).toBe('2.11.0');
    expect(uspVersionForDate(new Date('2026-12-07T16:00:00Z'))).toBe('2.11.0');
    expect(uspVersionForDate(new Date('2026-12-14T00:59:59Z'))).toBe('2.11.0');
    expect(uspVersionForDate(new Date('2026-12-14T01:00:00Z'))).toBe('2.11.1');
    expect(uspVersionForDate(new Date('2026-12-29T04:00:00Z'))).toBe('2.11.3');
  });

  it('包含全部历史版本及未来一个月，当前版本不取决于 Release', () => {
    const versions = listUspVersions(new Date('2026-12-07T04:00:00Z'));
    expect(versions.at(-1)).toEqual({ version: '0.0.0', status: '历史' });
    expect(versions[0]).toEqual({ version: '3.0.0', status: '计划中' });
    expect(versions.filter((version) => version.status === '当前')).toEqual([{ version: '2.11.0', status: '当前' }]);
    expect(new Set(versions.map((version) => version.version)).size).toBe(versions.length);
  });

  it('月底向后一个月截断到目标月末，不溢出到三月', () => {
    const versions = listUspVersions(new Date('2026-01-31T04:00:00Z'));
    expect(versions[0]).toEqual({ version: '2.1.3', status: '计划中' });
    expect(versions.some((version) => version.version.startsWith('2.2.'))).toBe(false);
  });

  it('正确处理闰年的第五周和跨年', () => {
    expect(listUspVersions(new Date('2024-01-31T04:00:00Z'))[0].version).toBe('0.1.3');
    expect(uspVersionForDate(new Date('2026-12-31T16:00:00Z'))).toBe('2.11.3');
    expect(uspVersionForDate(new Date('2027-01-04T01:00:00Z'))).toBe('3.0.0');
  });

  it('下一次更新时间会识别星期几和周一当天九点前后', () => {
    expect(nextUspVersionRefresh(new Date('2026-12-07T00:59:59Z')).toISOString()).toBe('2026-12-07T01:00:00.000Z');
    expect(nextUspVersionRefresh(new Date('2026-12-07T01:00:00Z')).toISOString()).toBe('2026-12-14T01:00:00.000Z');
    expect(nextUspVersionRefresh(new Date('2026-12-09T04:00:00Z')).toISOString()).toBe('2026-12-14T01:00:00.000Z');
  });
});
