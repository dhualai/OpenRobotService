// 微信服务号「发布能力」REST 通道
//
// 流程：
//   1. 上传封面图（multipart/form-data）→ 拿到 thumb_media_id
//   2. 创建草稿（JSON）→ 拿到草稿 media_id
//   3. 提交发布（JSON）→ 拿到 publish_id
//   4. 轮询发布状态（GET）→ 直到 publish_status=0
//
// 对应后端接口（app/wechat/api/message.py）：
//   POST /api/wechat/draft/create
//   POST /api/wechat/publish/submit
//   GET  /api/wechat/publish/status/{publish_id}

import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

const request = () => createRequest(API_CONFIG.WECHAT.BASE_URL, '微信发布');

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface DraftArticle {
  title: string;
  content: string;
  thumb_media_id: string;
  author?: string;
  digest?: string;
  content_source_url?: string;
  need_open_comment?: number;
  only_fans_can_comment?: number;
}

export interface CreateDraftInput {
  articles: DraftArticle[];
}

export interface DraftResponse {
  code: number;
  message: string;
  media_id: string;
}

export interface PublishResponse {
  code: number;
  message: string;
  publish_id: string;
}

export interface PublishStatusResult {
  code: number;
  message: string;
  data: {
    publish_id?: string;
    publish_status?: number;
    article_detail?: Array<{
      article_id: string;
      title: string;
      cover?: string;
      content_url?: string;
    }>;
    [key: string]: unknown;
  };
}

/** 发布状态中文标签 */
export const PUBLISH_STATUS_LABELS: Record<number, string> = {
  0: '发布成功',
  1: '发布中',
  2: '原创校验失败',
  3: '发布失败',
};

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

/** 上传封面图为微信永久素材，返回 thumb_media_id。 */
export async function uploadCoverImage(file: File | Blob, filename = 'cover.jpg'): Promise<string> {
  const formData = new FormData();
  formData.append('file', file, filename);

  const res = await request()<DraftResponse>('/upload-cover', {
    method: 'POST',
    body: formData,
    headers: {}, // 让浏览器自动设 multipart boundary
    skipCache: true,
  });
  if (res.code === 200 && res.media_id) {
    return res.media_id;
  }
  throw new Error(res.message || '封面图上传失败');
}

/** 上传正文内嵌图片，返回微信域内 URL。 */
export async function uploadContentImage(file: File | Blob, filename = 'content.jpg'): Promise<string> {
  const formData = new FormData();
  formData.append('file', file, filename);

  const res = await request()<PublishStatusResult>('/upload-content-image', {
    method: 'POST',
    body: formData,
    headers: {},
    skipCache: true,
  });
  if (res.code === 200 && res.data?.url) {
    return res.data.url as string;
  }
  throw new Error(res.message || '正文图片上传失败');
}

/** 创建图文草稿到草稿箱。 */
export async function createDraft(input: CreateDraftInput): Promise<DraftResponse> {
  return await request()<DraftResponse>('/draft/create', {
    method: 'POST',
    body: JSON.stringify(input),
    skipCache: true,
  });
}

/** 提交草稿发布（异步），返回 publish_id。 */
export async function submitPublish(draftMediaId: string): Promise<PublishResponse> {
  return await request()<PublishResponse>('/publish/submit', {
    method: 'POST',
    body: JSON.stringify({ draft_media_id: draftMediaId }),
    skipCache: true,
  });
}

/** 查询发布任务状态。 */
export async function queryPublishStatus(publishId: string): Promise<PublishStatusResult> {
  return await request()<PublishStatusResult>(`/publish/status/${publishId}`, {
    skipCache: true,
  });
}

// ---------------------------------------------------------------------------
// 已发布文章列表
// ---------------------------------------------------------------------------

export interface PublishedArticleItem {
  article_id: string;
  update_time: number;
  content?: {
    news_item?: Array<{
      title: string;
      author?: string;
      digest?: string;
      content?: string;
      content_source_url?: string;
      thumb_media_id?: string;
      thumb_url?: string;
      url?: string;
      need_open_comment?: number;
      only_fans_can_comment?: number;
      is_deleted?: boolean;
    }>;
  };
}

export interface PublishedListResult {
  code: number;
  message: string;
  data: {
    total_count?: number;
    item_count?: number;
    item?: PublishedArticleItem[];
    [key: string]: unknown;
  };
}

/** 获取已成功发布的消息列表。 */
export async function getPublishedArticles(
  offset = 0,
  count = 10,
  noContent = 1,
): Promise<PublishedListResult> {
  return await request()<PublishedListResult>(
    `/published/list?offset=${offset}&count=${count}&no_content=${noContent}`,
    { skipCache: true },
  );
}
