import { describe, expect, it } from 'vitest';
import { buildUspVersionOptions, managedVersionsToUspVersions } from '../uspVersionOptions';

// 回归背景：后台按发布日期维护的实际版本是 2.11.2，而日历公式本周只能算出 2.11.0。
// 版本面板必须以后台 current_version_id 为准，否则会把 2.11.0 当成当前版本。
const managed = managedVersionsToUspVersions({
  items: [
    { version_id: '2.11.2', status: '当前' },
    { version_id: '2.11.1', status: '历史' },
    { version_id: '2.11.0', status: '历史' },
    { version_id: '2.10.3', status: '历史' },
  ],
  current_version_id: '2.11.2',
  can_edit: true,
});

describe('buildUspVersionOptions', () => {
  it('当前版本用后台 current_version_id，历史取紧邻两个', () => {
    const options = buildUspVersionOptions(managed, '2.11.2');
    expect(options.slice(0, 3).map((option) => option.id)).toEqual([
      '2.11.2', '2.11.1', '2.11.0',
    ]);
    expect(options[0].kind).toBe('current');
    expect(options.slice(1, 3).every((option) => option.kind === 'history')).toBe(true);
  });

  it('后台没给当前版本时用日历版本兜底', () => {
    const options = buildUspVersionOptions(managed, null);
    expect(options[0].kind).toBe('current');
    expect(options[0].semver).toMatch(/^\d+\.\d+\.\d+$/);
  });

  it('老版本状态用后台 status，不被日历口径改写', () => {
    const options = buildUspVersionOptions(managed, '2.11.2');
    expect(options.find((option) => option.id === '2.10.3')?.label).toBe('以往版本');
  });

  it('计划中的版本保留下拉标识', () => {
    const withPlanned = managedVersionsToUspVersions({
      items: [
        { version_id: '2.11.2', status: '当前' },
        { version_id: '2.11.3', status: '计划中' },
      ],
      current_version_id: '2.11.2',
      can_edit: true,
    });
    const options = buildUspVersionOptions(withPlanned, '2.11.2');
    expect(options.find((option) => option.id === '2.11.3')?.label).toBe('以往版本（计划中）');
  });
});
