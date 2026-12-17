// 项目列表 API —— 对接 admin 模块 GET /api/admin/projects/
// 该接口仅需登录 token 即可访问（security 验证，不查角色）；
// 传 include_analysis=false 跳过风险计算，只返回项目基础字段，供工单绑定项目下拉使用。
import { createRequest } from './client';
import API_CONFIG from '@/config/api';

export interface ProjectItem {
  id: string;
  project_code: string; // 项目业务编码（作为工单 project_id 绑定）
  name: string;
  status?: string;
  /** 项目对接人姓名（后端 ProjectResponse 自带，`include_analysis=false` 也会返回） */
  contact_person?: string | null;
  /** 项目对接人 ID（users.username），用于发工单给对接人 */
  contact_person_id?: string | null;
}

// 模糊搜索项目（keyword 为空时返回全量，默认 9999 条）。
// limit 缺省曾为 200：新建工单弹窗的绑定项目下拉取全量列表，项目数超过 200 后
// 目标项目不在前 200 条里就搜不到/选不到，故放宽到 9999（后端 le=999999999 兜底）。
// includePending=true 时把台账里「待定」（未承接）的项目一并返回：后端默认只给已承接项目，
// 录入信息页的选择器要能选到全部台账项目（2026-09-30）。
export async function getProjects(keyword = '', skip = 0, limit = 9999, includePending = false): Promise<ProjectItem[]> {
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '项目服务');
  const params = new URLSearchParams({
    skip: String(skip),
    limit: String(limit),
    include_analysis: 'false',
  });
  if (keyword.trim()) params.set('keyword', keyword.trim());
  if (includePending) params.set('include_pending', 'true');
  const data = await request<ProjectItem[]>(`/projects/?${params.toString()}`);
  return Array.isArray(data) ? data : [];
}

// 当前登录用户名下项目（GET /api/admin/projects/me）；接口从 token 解码 username →
// 查 user_project_roles 得到关联项目。include_analysis=false 跳过风险计算，仅基础字段。
// 供「历史工单详情-编辑」绑定所属项目下拉使用。
export async function getMyProjects(includeAnalysis = false): Promise<ProjectItem[]> {
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '项目服务');
  const data = await request<ProjectItem[]>(`/projects/me?include_analysis=${includeAnalysis}`);
  return Array.isArray(data) ? data : [];
}

// 用户相关项目编码集（GET /api/admin/projects/me/relevance）：
// ticketed=提过单的项目（含提单数，后端已按提单数降序），owned=名下项目编码（已剔除提过单的）。
// 工单弹窗项目选择器的相关性排序信号（0907：提过单 > 名下 > 其他；0908：提单组内按提单数降序）。
export interface TicketedProject {
  code: string;
  count: number;
}
export interface ProjectRelevance {
  ticketed: TicketedProject[];
  owned: string[];
}
export async function getMyProjectRelevance(): Promise<ProjectRelevance> {
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, '项目服务');
  const data = await request<ProjectRelevance>('/projects/me/relevance');
  return { ticketed: data?.ticketed || [], owned: data?.owned || [] };
}

// ── 项目成员（用于讨论区 @ 提及）──────────────────────────────

export interface ProjectMember {
  id: string;
  username: string;
  name?: string | null;
  role_name?: string | null;
}

/** 获取任务关联项目的成员列表；all=true 时额外追加全部在职用户（供 @ 过滤到项目外） */
export async function getProjectMembers(taskId: string | number, all = false): Promise<ProjectMember[]> {
  const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
  const data = await request<ProjectMember[]>(`/${taskId}/project-members${all ? '?all=true' : ''}`);
  return Array.isArray(data) ? data : [];
}
