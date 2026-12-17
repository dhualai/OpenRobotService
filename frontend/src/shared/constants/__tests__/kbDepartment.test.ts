import { canViewKbEntry, KB_DEPARTMENT_ID, KB_SUPERUSERS } from '../kbDepartment';

describe('canViewKbEntry（知识库入口）', () => {
  it('生产：部门成员可见，非部门不可见，admin 直通', () => {
    expect(canViewKbEntry(true, false, KB_DEPARTMENT_ID)).toBe(true);
    expect(canViewKbEntry(true, false, 'other-dept')).toBe(false);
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
