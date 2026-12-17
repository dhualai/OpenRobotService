// 知识库浏览（ORS-716）—— 后台「数据资源 → 知识库」。
// 读的是服务器上的 kb 目录，接口见 backend/app/modules/admin/api/kb_browse.py。

import { createRequest } from '@/api/client';
import API_CONFIG, { ENV_PREFIX } from '@/config/api';

const adminRequest = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');

export interface KbDir {
  name: string;
  /** 中文名（目录是英文的，后端映射；车型/品牌名保持原样） */
  label: string;
  path: string;
  md_count: number;
}

export interface KbFile {
  name: string;
  label: string;
  path: string;
  size: number;
}

export interface KbTree {
  path: string;
  /** 中文面包屑（后端映射），首项是「知识库」根 */
  crumbs: { label: string; path: string }[];
  dirs: KbDir[];
  files: KbFile[];
}

export interface KbDoc {
  path: string;
  name: string;
  label: string;
  size: number;
  content: string;
  /** 库内图片的短时签名（后端签发：`exp=...&sig=...`，按图片路径索引） */
  media_sigs?: Record<string, string>;
}

export async function fetchKbTree(path = ''): Promise<KbTree | null> {
  try {
    const res = await adminRequest<{ code: number; data: KbTree }>(
      `/kb/tree?path=${encodeURIComponent(path)}`,
    );
    return res.code === 0 ? res.data : null;
  } catch {
    return null;
  }
}

export async function fetchKbFile(path: string): Promise<KbDoc | null> {
  try {
    const res = await adminRequest<{ code: number; data: KbDoc }>(
      `/kb/file?path=${encodeURIComponent(path)}`,
    );
    return res.code === 0 ? res.data : null;
  } catch {
    return null;
  }
}

/** md 里的相对图片路径 → kb 内绝对相对路径（./media/x.png 基于 md 所在目录解析）。 */
export function resolveKbMedia(mdPath: string, src: string): string {
  if (!src) return src;
  if (/^(https?:)?\/\//i.test(src) || src.startsWith('data:')) return src;
  // 服务端绝对路径（/api/...、/t/api/...）不是库内相对路径，原样保留，别拼到 md 目录上
  if (src.startsWith('/') || src.startsWith('#')) return src;
  const dir = mdPath.includes('/') ? mdPath.slice(0, mdPath.lastIndexOf('/')) : '';
  const parts = (dir ? dir.split('/') : []).concat(src.split('/'));
  const out: string[] = [];
  for (const p of parts) {
    if (!p || p === '.') continue;
    if (p === '..') out.pop();
    else out.push(p);
  }
  return out.join('/');
}

/** 图片走后台同域接口，手机端预览时才带得上登录态。
 *  `<img>` 带不了 Authorization 头；不能把 JWT 拼进 URL（会进日志/Referer/历史），
 *  这里只拼后端签发的短时签名 query（exp+sig，仅对路径生效）。 */
export function kbMediaUrl(path: string, sigQuery?: string): string {
  const base = `${API_CONFIG.ADMIN.BASE_URL}/kb/media?path=${encodeURIComponent(path)}`;
  return sigQuery ? `${base}&${sigQuery}` : base;
}

/** 知识库 md 里的图片 → 浏览器可直接加载的 URL。
 *  外链（腾讯文档 CDN 等）与 data: 原样直显——走库内代理会被当成相对路径 → 404 裂图；
 *  库内相对路径 → 后台同域媒体代理（带后端签发的短时签名）。 */
export function kbImgSrc(
  mdPath: string,
  src: string,
  mediaSigs?: Record<string, string>,
): string {
  const resolved = resolveKbMedia(mdPath, src);
  if (/^(https?:)?\/\//i.test(resolved) || resolved.startsWith('data:')) return resolved;
  // 服务端绝对路径：补部署前缀后原样交给 <img>（通常带签名或本身免鉴权）
  if (resolved.startsWith('/')) return `${ENV_PREFIX}${resolved}`;
  return kbMediaUrl(resolved, mediaSigs?.[resolved]);
}

/** 知识库 md 里的普通链接 → 可点击 URL。
 *  知识补充上传的「原件」审核时落到 media/，正文里是相对链接；这里转成带短时签名的
 *  媒体代理地址（浏览器新开页签不会带 Authorization，只能靠签名）。 */
export function kbHref(
  mdPath: string,
  href: string,
  mediaSigs?: Record<string, string>,
): string {
  if (!href) return href;
  if (/^(https?:)?\/\//i.test(href) || href.startsWith('data:')
      || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('clipboard:')) {
    return href;
  }
  if (href.startsWith('/')) return `${ENV_PREFIX}${href}`;
  const resolved = resolveKbMedia(mdPath, href);
  return kbMediaUrl(resolved, mediaSigs?.[resolved]);
}
