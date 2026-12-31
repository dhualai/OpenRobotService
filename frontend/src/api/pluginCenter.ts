/**
 * USP 插件中心 demo API —— /api/ai/plugin-center/*
 *
 * 在线插件开发（真实 LLM 生成规格 → 确认开发 → 轮询进度 → 下载插件包）、插件目录、开发任务列表。
 */
import API_CONFIG from '@/config/api';
import { fetchWithAuth, listAiReferenceTickets, type AiReferenceTicket } from '@/api/ai';
import { createRequest } from '@/api/client';
import type { PluginTicketDetail } from '@/shared/utils/pluginTicket';

const BASE = `${API_CONFIG.AI.BASE_URL}/plugin-center`;
const taskRequest = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');

export type PluginTicket = AiReferenceTicket;
export type { PluginTicketDetail };

export const listPluginTickets = (keyword = '', limit = 30): Promise<PluginTicket[]> =>
  listAiReferenceTickets(keyword, limit);

export const fetchPluginTicketDetail = (ticketId: number | string): Promise<PluginTicketDetail> =>
  taskRequest<PluginTicketDetail>(`/${Number(ticketId)}?load_comments=true`, { skipCache: true });

export interface PluginCatalogItem {
  id: string;
  name: string;
  version: string;
  cat: '全部' | '编排' | '适配' | '只读';
  tags: string[];
  color: 'blue' | 'sky' | 'lilac' | 'mint' | 'rose';
  icon: 'log' | 'power' | 'wave' | 'move' | 'lift' | 'transfer';
  desc: string;
  installed: boolean;
  destructive?: boolean;
}

export interface PluginInterfaceDetail {
  id: string;
  name: string;
  method: string;
  path?: string | null;
  summary?: string;
  source_doc?: string;
}

export interface PluginSpec {
  plugin_id: string;
  name: string;
  summary: string;
  interfaces: string[];
  interface_details?: PluginInterfaceDetail[];
  usp_version?: string;
  catalog_version?: string;
  config_items: string[];
  idempotency: string;
  acceptance: string;
  assumptions: string;
  llm_used?: boolean;
}

export interface PluginVersionInfo {
  version: string;
  label: string;
  is_verification_env: boolean;
  is_default: boolean;
  interfaces: number;
  modules: Array<{ name: string; interfaces: number }>;
  note?: string;
}

export interface VerificationEnvInfo {
  base_url: string;
  username?: string;
  usp_version: string;
  configured: boolean;
}

export interface PluginVersionsResponse {
  items: PluginVersionInfo[];
  default_version: string;
  verification_env: VerificationEnvInfo;
}

export interface VerificationEnvResult {
  ok?: boolean;
  configured?: boolean;
  base_url?: string;
  env_version?: string;
  target_version?: string;
  version_match?: boolean | null;
  user?: string;
  checked_at?: string;
  checks?: Array<{ name?: string; ok?: boolean; detail?: string }>;
  error?: string;
}

export interface DevJobEvent {
  ts?: number;
  type: string;
  step?: number;
  name?: string;
  brief?: string;
  content?: string;
  text?: string;
  ok?: boolean;
  steps?: number;
  elapsed?: number;
  summary?: string;
}

export interface DevJobResult {
  plugin_id: string;
  name?: string;
  version?: string;
  summary?: string;
  usp_version?: string;
  verification_env?: VerificationEnvResult;
  interfaces?: Array<{ id: string; method?: string; path?: string; usage?: string }>;
  package?: { filename?: string; bytes?: number; sha256?: string };
  validation?: { ok: boolean; checks?: unknown[]; errors?: string[] };
  smoke?: { ok: boolean; checks?: unknown[]; tasks_created?: unknown[] };
  files?: string[];
  skill_version?: string;
  model?: string;
  steps?: number;
}

export interface DevJob {
  id: string;
  status: 'running' | 'succeeded' | 'failed';
  requirement: string;
  spec?: PluginSpec;
  plugin_id?: string;
  created_at: string;
  updated_at: string;
  events: DevJobEvent[];
  error?: string | null;
  result?: DevJobResult | null;
}

export interface DevJobSummary {
  id: string;
  status: 'running' | 'succeeded' | 'failed' | string;
  requirement: string;
  plugin_id?: string;
  name?: string;
  version?: string;
  usp_version?: string;
  created_at: string;
  updated_at: string;
  error?: string | null;
  package?: { filename?: string; bytes?: number; sha256?: string };
  example?: boolean;
}

async function readJson<T>(res: Response, label: string): Promise<T> {
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      detail = typeof body?.detail === 'string' ? body.detail : '';
    } catch { /* ignore */ }
    throw new Error(detail || `${label}失败（HTTP ${res.status}）`);
  }
  return res.json() as Promise<T>;
}

export const fetchPluginCatalog = async (): Promise<PluginCatalogItem[]> => {
  const res = await fetchWithAuth(`${BASE}/catalog`, { method: 'GET' });
  const data = await readJson<{ items: PluginCatalogItem[] }>(res, '加载插件目录');
  return data.items || [];
};

export const fetchPluginVersions = async (): Promise<PluginVersionsResponse> => {
  const res = await fetchWithAuth(`${BASE}/versions`, { method: 'GET' });
  const data = await readJson<PluginVersionsResponse>(res, '加载 USP 版本目录');
  return {
    items: data.items || [],
    default_version: data.default_version || '',
    verification_env: data.verification_env || { base_url: '', usp_version: '', configured: false },
  };
};

export const analyzeRequirement = async (requirement: string, uspVersion?: string): Promise<PluginSpec> => {
  const res = await fetchWithAuth(`${BASE}/spec`, {
    method: 'POST',
    body: JSON.stringify({ requirement, ...(uspVersion ? { usp_version: uspVersion } : {}) }),
  });
  const data = await readJson<{ ok: boolean; spec: PluginSpec }>(res, '需求分析');
  return data.spec;
};

export const startPluginDevelop = async (
  requirement: string,
  spec: PluginSpec,
  uspVersion?: string,
): Promise<{ job_id: string; plugin_id: string }> => {
  const res = await fetchWithAuth(`${BASE}/develop`, {
    method: 'POST',
    body: JSON.stringify({ requirement, spec, ...(uspVersion ? { usp_version: uspVersion } : {}) }),
  });
  return readJson(res, '启动插件开发');
};

export const fetchPluginJob = async (jobId: string): Promise<DevJob> => {
  const res = await fetchWithAuth(`${BASE}/jobs/${encodeURIComponent(jobId)}`, { method: 'GET' });
  return readJson(res, '查询开发进度');
};

export const fetchPluginJobs = async (): Promise<DevJobSummary[]> => {
  const res = await fetchWithAuth(`${BASE}/jobs`, { method: 'GET' });
  const data = await readJson<{ items: DevJobSummary[] }>(res, '加载开发记录');
  return data.items || [];
};

export const downloadJobPackage = async (jobId: string, fallbackName = 'plugin.zip'): Promise<void> => {
  const res = await fetchWithAuth(`${BASE}/jobs/${encodeURIComponent(jobId)}/package`, { method: 'GET' });
  if (!res.ok) throw new Error(`下载插件包失败（HTTP ${res.status}）`);
  const blob = await res.blob();
  const disposition = res.headers.get('Content-Disposition') || '';
  const match = /filename\*?=(?:UTF-8''|")?([^";]+)/i.exec(disposition);
  const filename = match ? decodeURIComponent(match[1].replace(/"/g, '')) : fallbackName;
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
};

export const downloadExamplePackage = async (pluginId: string): Promise<void> => {
  const res = await fetchWithAuth(`${BASE}/examples/${encodeURIComponent(pluginId)}/package`, { method: 'GET' });
  if (!res.ok) throw new Error(`下载示例插件包失败（HTTP ${res.status}）`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${pluginId}.zip`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
};

export const downloadJobReport = async (jobId: string, fallbackName = 'delivery_report.json'): Promise<void> => {
  const res = await fetchWithAuth(`${BASE}/jobs/${encodeURIComponent(jobId)}/report`, { method: 'GET' });
  if (!res.ok) throw new Error(`下载交付报告失败（HTTP ${res.status}）`);
  const data = await res.json();
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
};
