// 用户个人资料 API —— GET /api/auth/me、PUT /api/admin/users/{username}、
// POST /api/admin/resource-manager/resources/（头像上传，复用项目文档上传的资源管理中心接口）
import { createRequest } from './client';
import API_CONFIG from '@/config/api';
import { readStored } from '@/stores/authStorage';

/** external_credentials 中的 USP 凭据片段 */
export interface UspCredentials {
  username?: string;
  /** 提交时传新明文密码；从后端取回时为 "-"（表示已设置密码，前端据此判断是否必填）或空 */
  password?: string;
}

export interface ExternalCredentials {
  usp?: UspCredentials;
  [provider: string]: unknown;
}

export interface MyProfile {
  id: string;
  username: string;
  name?: string | null;
  status: string;
  avatar_resource_id?: number | null;
  company_id?: string | null;
  department_id?: string | null;
  company?: string | null;
  department?: string | null;
  external_credentials?: ExternalCredentials | null;
}

/** 个人中心可提交更新的字段（仅发送有变更的字段） */
export interface MyProfileUpdate {
  name?: string;
  avatar_resource_id?: number;
  company_id?: string;
  department_id?: string;
  external_credentials?: ExternalCredentials;
}

const authRequest = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, '用户中心');

export async function getMyProfile(): Promise<MyProfile> {
  return authRequest<MyProfile>('/me', { skipCache: true });
}

/** 公司/部门下拉可选项（来自主数据表，含审核状态） */
export interface OrgOption {
  id: string;
  name: string;
  status: string;
  requires_join_approval?: boolean;
}

export interface ProfileFieldOptions {
  companies: OrgOption[];
  departments_by_company: Record<string, OrgOption[]>;
  my_pending: {
    companies: { id: string; name: string }[];
    departments: { id: string; name: string; company_name: string }[];
  };
}

export async function getProfileOptions(): Promise<ProfileFieldOptions> {
  return adminRequest<ProfileFieldOptions>('/users/options', { skipCache: true });
}

export async function submitDepartmentJoinRequest(departmentId: string): Promise<{ ticket_id: number }> {
  return adminRequest('/users/organization-join-requests', {
    method: 'POST',
    body: JSON.stringify({ department_id: departmentId }),
  });
}

/** 提交新公司（创建 pending 记录 + 审核工单） */
export async function submitNewCompany(name: string): Promise<{ company: { id: string; name: string; status: string }; ticket_id: number | null }> {
  return adminRequest('/users/options/company', {
    method: 'POST',
    body: JSON.stringify({ name }),
  });
}

/** 提交新部门（创建 pending 记录 + 审核工单） */
export async function submitNewDepartment(name: string, companyId: string): Promise<{ department: { id: string; name: string; status: string }; ticket_id: number | null }> {
  return adminRequest('/users/options/department', {
    method: 'POST',
    body: JSON.stringify({ name, company_id: companyId }),
  });
}

/** 根据中文姓名生成去重的 USP 账户名 */
export async function generateUspUsername(name: string): Promise<string> {
  const query = new URLSearchParams({ name }).toString();
  const res = await adminRequest<{ usp_username: string }>(`/users/usp-username?${query}`, {
    skipCache: true,
  });
  return res.usp_username;
}

export async function updateMyProfile(
  username: string,
  data: MyProfileUpdate,
): Promise<MyProfile> {
  if (!username) {
    throw new Error('updateMyProfile: username 为空，无法构建请求 URL');
  }
  return adminRequest<MyProfile>(`/users/${username}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  });
}

export async function uploadAvatar(file: File, ownerId: string): Promise<{ id: number }> {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('owner_id', ownerId);
  formData.append('resource_type', 'image');
  formData.append('category', '用户头像');
  return adminRequest<{ id: number }>('/resource-manager/resources/', {
    method: 'POST',
    body: formData,
  });
}

export function avatarUrl(resourceId: number): string {
  // <img> 标签无法携带 Authorization 头，token 走查询参数，与任务附件下载一致
  const token = encodeURIComponent(readStored('AUTH_TOKEN') || '');
  return `${API_CONFIG.ADMIN.BASE_URL}/resource-manager/resources/${resourceId}/download?token=${token}`;
}

// ── 通知时区 ────────────────────────────────────────────────
// 用于「按接收人工作时间推送」：浏览器直接给出 IANA 时区，比任何服务端推断都准。
// 用户可锁定，锁定后自动上报不再覆盖（外派/长期跨时区场景）。

export interface MyTimezone {
  timezone: string | null;
  locked: boolean;
  source: string | null;
  updated_at: string | null;
  /** 后端系统兜底时区，未上报时生效 */
  system_default: string;
}

export async function getMyTimezone(): Promise<MyTimezone> {
  return authRequest<MyTimezone>('/me/timezone', { skipCache: true });
}

export async function updateMyTimezone(
  timezone: string,
  locked: boolean,
  /** browser=浏览器静默上报；manual=用户在个人中心手工选择。仅用于溯源展示 */
  source: 'browser' | 'manual' = 'manual',
): Promise<{ timezone: string; locked: boolean }> {
  return authRequest('/me/timezone', {
    method: 'PATCH',
    body: JSON.stringify({ timezone, locked, source }),
  });
}

/** 浏览器当前时区（IANA，如 Asia/Shanghai）；不支持时返回 null */
export function detectTimezone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

/**
 * 静默上报：未锁定且浏览器时区与库中不一致时写回一次。
 * 失败一律静默——时区只是提醒时机的优化项，不能影响登录/主流程。
 */
export async function syncTimezone(): Promise<void> {
  try {
    const tz = detectTimezone();
    if (!tz) return;
    const current = await getMyTimezone();
    if (current?.locked) return;
    if (current?.timezone === tz) return;
    await updateMyTimezone(tz, false, 'browser');
  } catch {
    /* 静默 */
  }
}
