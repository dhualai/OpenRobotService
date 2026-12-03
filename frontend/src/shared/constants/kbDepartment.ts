/** 知识库 / 知识补充可见部门：智能规划研究院。
 *  与后端 `KB_SUPPLEMENT_DEPT_ID` 默认值保持一致（生产/测试库同 ID）。 */
export const KB_DEPARTMENT_ID = '34555bff-3321-4628-9a21-31d3beb5a0d0';

/** 知识库永久超级名单（姓名 / 用户名）：不受部门与环境限制（与后端 KB_SUPERUSERS 一致）。 */
export const KB_SUPERUSERS = ['胡健楠', '风味茄子'];

/** 是否显示「数据资源 → 知识库」入口。
 *  生产（前端前缀 /p）仅部门或 admin；超级名单恒可见；测试环境（/t）与本地开发放开。 */
export function canViewKbEntry(
  isProd: boolean,
  isAdmin: boolean,
  departmentId: string | null | undefined,
  name?: string | null,
  username?: string | null,
): boolean {
  if (!isProd || isAdmin) return true;
  if (KB_SUPERUSERS.includes((name || '').trim())) return true;
  if (KB_SUPERUSERS.includes((username || '').trim())) return true;
  return departmentId === KB_DEPARTMENT_ID;
}
