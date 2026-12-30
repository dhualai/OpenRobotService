// AGV 阳光保卫战（植物大战僵尸玩法）API — 挂在 /api/tasks/agv-quiz/pvz/* 下，登录即可访问
import { createRequest, type RequestOptions } from '@/api/client';
import API_CONFIG from '@/config/api';

const request = <Result>(path: string, options: RequestOptions = {}) =>
  createRequest(API_CONFIG.TASKS.BASE_URL, 'AGV阳光保卫战')<Result>(`/agv-quiz/pvz${path}`, { skipCache: true, ...options });
const write = <Result>(path: string, body: unknown, method = 'POST') =>
  request<Result>(path, { method, body: JSON.stringify(body) });

// ============ 类型定义 ============

export interface PvzOption {
  key: string;
  text: string;
}

export interface PvzQuestion {
  id: string;
  question_type: 'single_choice' | 'multiple_choice' | string;
  stem: string;
  options: PvzOption[];
}

export interface PvzStartGame {
  play_id: string;
  initial_sun: number;
}

export interface PvzAnswerResult {
  is_correct: boolean;
  correct_keys: string[];
  explanation: string;
  combo: number;
  gained: number;
  sun_total: number;
  correct_count: number;
  total_count: number;
}

export interface PvzFinishResult {
  play_id: string;
  score: number;
  sun_total: number;
  zombies_killed: number;
  correct_count: number;
  total_count: number;
  combo_max: number;
}

export interface PvzLeaderboardItem {
  rank: number;
  name: string;
  best_score: number;
}

export interface PvzLeaderboard {
  items: PvzLeaderboardItem[];
  my_rank: number | null;
}

// ============ 接口函数 ============

/** 开局：创建对局记录，返回开局阳光 */
export const startPvzGame = () => write<PvzStartGame>('/games', {});

/** 随机抽 1 题（脱敏，不含正确答案） */
export const getPvzQuestion = () => request<PvzQuestion>('/question');

/** 提交一题答案，返回对错/解析/连击/入账阳光 */
export const submitPvzAnswer = (playId: string, questionId: string, keys: string[]) =>
  write<PvzAnswerResult>(`/games/${playId}/answer`, { question_id: questionId, keys });

/** 结算本局（幂等）——植物全灭时提交击杀数 */
export const finishPvzGame = (playId: string, zombiesKilled: number) =>
  write<PvzFinishResult>(`/games/${playId}/finish`, { zombies_killed: zombiesKilled });

/** 历史最佳单局得分排行榜 + 我的名次 */
export const getPvzLeaderboard = (limit = 50) =>
  request<PvzLeaderboard>(`/leaderboard?limit=${limit}`);
