// AGV 闯关题库管理端 API — 挂在 /api/admin/agv-quiz/* 下（复用学习中心管理权限）
import { createRequest, type RequestOptions } from '@/api/client';
import API_CONFIG from '@/config/api';

const request = <Result>(path: string, options: RequestOptions = {}) =>
  createRequest(API_CONFIG.ADMIN.BASE_URL, 'AGV题库管理')<Result>(`/agv-quiz${path}`, { skipCache: true, ...options });

export interface AdminQuizQuestion {
  id: string;
  level: number;
  seq: number;
  payload: {
    stem: string;
    options: { key: string; text: string }[];
    correct_keys: string[];
    explanation: string;
    question_type: string;
  };
  enabled: boolean;
  updated_at: string;
}

export interface AdminQuizQuestionList {
  total: number;
  items: AdminQuizQuestion[];
}

/** 题目列表（管理视角，含答案） */
export const listQuizQuestions = (level?: number) =>
  request<AdminQuizQuestionList>(`/questions${level ? `?level=${level}` : ''}`);

/** 上传 Excel 全量替换题库 */
export async function importQuizQuestions(file: File) {
  const body = new FormData();
  body.append('file', file);
  return request<{ imported: number; levels: number }>('/import', { method: 'POST', body, timeout: 120000 });
}

/** 启停 / 编辑单题 */
export const updateQuizQuestion = (id: string, body: { enabled?: boolean; payload?: AdminQuizQuestion['payload'] }) =>
  request<{ id: string; enabled: boolean; payload: AdminQuizQuestion['payload'] }>(`/questions/${id}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  });

/** 下载模板文件（后端生成） */
export async function downloadQuizTemplate() {
  const bytes = await createRequest(API_CONFIG.ADMIN.BASE_URL, 'AGV题库管理')<ArrayBuffer>(
    '/agv-quiz/template',
    { skipCache: true, responseType: 'arrayBuffer' },
  );
  const url = URL.createObjectURL(
    new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
  );
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = 'agv_quiz_template.xlsx';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
