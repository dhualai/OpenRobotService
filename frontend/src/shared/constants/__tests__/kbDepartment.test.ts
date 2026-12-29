import { canViewKbEntry, KB_DEPARTMENT_ID, KB_DEPARTMENT_IDS, KB_SUPERUSERS } from '../kbDepartment';

describe('canViewKbEntry（知识库入口）', () => {
  it('生产：新旧智能规划研究院部门成员均可查看，非部门不可见，admin 直通', () => {
    expect(KB_DEPARTMENT_IDS).toEqual([
      '34555bff-3321-4628-9a21-31d3beb5a0d0',
      '26c24e4f-c44a-4e60-9d9f-1419b1df2da6',
    ]);
    expect(canViewKbEntry(true, false, KB_DEPARTMENT_ID)).toBe(true);
    expect(canViewKbEntry(true, false, '26c24e4f-c44a-4e60-9d9f-1419b1df2da6')).toBe(true);
    expect(canViewKbEntry(true, false, 'other-dept')).toBe(false);
    expect(canViewKbEntry(true, false, null)).toBe(false);
    expect(canViewKbEntry(true, true, 'other-dept')).toBe(true);
  });

  it('生产：超级名单（风味茄子 / 胡健楠）恒可见', () => {
    expect(KB_SUPERUSERS).toEqual(expect.arrayContaining(['风味茄子', '胡健楠']));
    expect(canViewKbEntry(true, false, 'other-dept', '风味茄子')).toBe(true);
    expect(canViewKbEntry(true, false, 'other-dept', '胡健楠')).toBe(true);
  });

  it('测试环境：登录即可见（不按部门限制）', () => {
    expect(canViewKbEntry(false, false, 'other-dept')).toBe(true);
  });
});
